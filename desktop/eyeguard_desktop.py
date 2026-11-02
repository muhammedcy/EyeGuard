"""
Eye Guard for Windows
Blue light filter on every monitor, extra dimming, Pomodoro breaks with a dark screen,
a daily screen-time limit, a bedtime screen and a usage counter.

Single file. Built into EyeGuard.exe with PyInstaller (see .github/workflows/desktop-build.yml).
"""

import datetime as dt
import json
import math
import os
import sys
import threading
import time

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:  # lets the pure logic be tested without a display
    tk = None
    ttk = None

IS_WIN = sys.platform == "win32"
APP_NAME = "Eye Guard"
VERSION = "1.1"

if IS_WIN:
    import ctypes
    from ctypes import wintypes
    import winreg

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FOCUS_S = 25 * 60          # Pomodoro focus block
SHORT_BREAK_S = 5 * 60
LONG_BREAK_S = 15 * 60
ACTIVE_IDLE_S = 60         # no input for longer than this = not using the computer
EMERGENCY_S = 10 * 60      # bedtime emergency use
EMERGENCY_PER_NIGHT = 2

DEFAULT_LAT, DEFAULT_LON = 9.5624, 44.0770   # Hargeisa

# Eye exercises shown during breaks, a new one every 20 seconds
SHORT_TIPS = [
    "Look at something at least 6 metres away.",
    "Blink slowly 10 times.",
    "Close your eyes and relax them.",
    "Look up, then down, slowly. Repeat 5 times.",
    "Look left, then right, slowly. Repeat 5 times.",
    "Roll your eyes in a slow circle, both ways.",
    "Focus on your thumb up close, then on something far away. Repeat 5 times.",
]
LONG_TIPS = [
    "Stand up and stretch your neck and shoulders.",
    "Drink a glass of water.",
    "Walk around for a few minutes.",
    "Look out of a window, as far as you can see.",
    "Close your eyes and breathe slowly.",
    "Blink slowly 10 times, then look far away.",
]

# Filter colours as gamma white points (r, g, b multipliers at full strength)
COLORS = {
    "Amber": (1.00, 0.72, 0.42),
    "Candle": (1.00, 0.56, 0.24),
    "Red": (1.00, 0.32, 0.10),
    "Sepia": (0.92, 0.74, 0.50),
}
# Same colours for the overlay engine and the swatches
COLOR_HEX = {"Amber": "#ff8c00", "Candle": "#ff5a00", "Red": "#ff2200", "Sepia": "#8a5a2b"}

DEFAULTS = {
    "filter_mode": "sun",       # off / always / sun
    "color": "Candle",
    "strength": 60,             # 0-100
    "dim": 0,                   # 0-80
    "dim_night_only": True,
    "lat": DEFAULT_LAT,
    "lon": DEFAULT_LON,
    "limit_min": 180,           # 0 = off
    "bedtime_on": False,
    "bed_start": 21 * 60,
    "bed_end": 3 * 60 + 45,
    "autostart": True,
    "engine": "auto",           # auto / overlay
}

PALETTE = dict(
    bg="#0b1120", surface="#131c2e", stroke="#1e2a40", field="#0b1324", text="#e8eef6",
    muted="#94a3b8", faint="#64748b", teal="#2dd4bf", teal_dark="#0d9488", amber="#f59e0b",
    indigo="#818cf8", indigo_dark="#4f46e5", rose="#fb7185", sky="#38bdf8",
)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

def data_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    d = os.path.join(base, "EyeGuard")
    os.makedirs(d, exist_ok=True)
    return d


def load_json(name, default):
    try:
        with open(os.path.join(data_dir(), name), "r", encoding="utf-8") as f:
            data = json.load(f)
        merged = dict(default)
        merged.update(data)
        return merged
    except (OSError, ValueError):
        return dict(default)


def save_json(name, data):
    path = os.path.join(data_dir(), name)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Pure logic (tested without a display)
# ---------------------------------------------------------------------------

def sun_times(day, lat, lon, utc_offset_min):
    """Local (sunrise, sunset) in minutes of the day, or None (polar day/night). NOAA approximation."""
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365.0 * (n - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    lat_r = math.radians(lat)
    x = math.cos(math.radians(90.833)) / (math.cos(lat_r) * math.cos(decl)) - math.tan(lat_r) * math.tan(decl)
    if x < -1 or x > 1:
        return None
    ha = math.degrees(math.acos(x))
    rise = (720 - 4 * (lon + ha) - eqtime + utc_offset_min) % 1440
    sset = (720 - 4 * (lon - ha) - eqtime + utc_offset_min) % 1440
    return rise, sset


def night_factor(now_min, rise, sset, fade=30.0):
    """0 by day, 1 at night, fading over 30 minutes after sunset and before sunrise."""
    fwd = lambda a, b: (b - a) % 1440
    since_sunset = fwd(sset, now_min)
    until_sunrise = fwd(now_min, rise)
    night_len = fwd(sset, rise)
    if since_sunset > night_len:
        return 0.0
    if since_sunset < fade:
        return since_sunset / fade
    if until_sunrise < fade:
        return until_sunrise / fade
    return 1.0


def in_window(start, end, now):
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def fmt_duration(seconds):
    m = int(seconds // 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def hhmm(minutes):
    minutes = int(minutes) % 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


class Pomodoro:
    """25 focus -> 5 break -> 25 focus -> 15 break -> repeat. Idle time counts as rest."""

    def __init__(self):
        self.focus = 0.0
        self.phase = 0              # 0: next break short, 1: next break long
        self.break_ends = 0.0       # epoch seconds, 0 = no break
        self.long_break = False
        self.warned = False
        self._rested_short = False
        self._rested_long = False

    def on_break(self, now):
        return self.break_ends > now

    def tick(self, now, dt_s, active, idle_s, blocked):
        """Returns an event: None, 'warn', 'start', 'end'."""
        if self.break_ends:
            if now >= self.break_ends:
                self.break_ends = 0.0
                return "end"
            return None
        # idle periods count as rest
        if idle_s >= LONG_BREAK_S and not self._rested_long:
            self._rested_long = self._rested_short = True
            self.focus, self.phase, self.warned = 0.0, 0, False
        elif idle_s >= SHORT_BREAK_S and not self._rested_short:
            self._rested_short = True
            self.focus, self.warned = 0.0, False
            if self.phase == 0:
                self.phase = 1
        if idle_s < ACTIVE_IDLE_S:
            self._rested_short = self._rested_long = False
        if blocked or not active:
            return None
        self.focus += dt_s
        if not self.warned and self.focus >= FOCUS_S - 60:
            self.warned = True
            return "warn"
        if self.focus >= FOCUS_S:
            self.long_break = self.phase == 1
            self.break_ends = now + (LONG_BREAK_S if self.long_break else SHORT_BREAK_S)
            self.phase = 0 if self.long_break else 1
            self.focus, self.warned = 0.0, False
            return "start"
        return None

    def cancel(self):
        self.break_ends = 0.0


# ---------------------------------------------------------------------------
# Windows plumbing: monitors, gamma, idle time, click-through windows, autostart
# ---------------------------------------------------------------------------

class Win:
    @staticmethod
    def dpi_aware():
        if not IS_WIN:
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

    @staticmethod
    def single_instance():
        if not IS_WIN:
            return True
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = wintypes.HANDLE
        Win._mutex = k32.CreateMutexW(None, False, "EyeGuardDesktopSingleInstance")
        return k32.GetLastError() != 183   # ERROR_ALREADY_EXISTS

    @staticmethod
    def monitors(root=None):
        """List of dicts: x, y, w, h, device, primary."""
        if not IS_WIN:
            w = root.winfo_screenwidth() if root else 1280
            h = root.winfo_screenheight() if root else 800
            return [dict(x=0, y=0, w=w, h=h, device=None, primary=True)]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                        ("szDevice", wintypes.WCHAR * 32)]

        result = []
        user32 = ctypes.windll.user32
        proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                    ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def cb(hmon, hdc, rect, lparam):
            mi = MONITORINFOEXW()
            mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcMonitor
                result.append(dict(x=r.left, y=r.top, w=r.right - r.left, h=r.bottom - r.top,
                                   device=mi.szDevice, primary=bool(mi.dwFlags & 1)))
            return True

        user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, proc_t, wintypes.LPARAM]
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        user32.EnumDisplayMonitors(None, None, proc_t(cb), 0)
        if not result:
            result = [dict(x=0, y=0, w=user32.GetSystemMetrics(0), h=user32.GetSystemMetrics(1),
                           device=None, primary=True)]
        result.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
        return result

    @staticmethod
    def set_gamma(device, rgb):
        """rgb: three multipliers 0..1. Returns True if Windows accepted the ramp."""
        if not IS_WIN or device is None:
            return False

        class RAMP(ctypes.Structure):
            _fields_ = [("r", wintypes.WORD * 256), ("g", wintypes.WORD * 256), ("b", wintypes.WORD * 256)]

        gdi32 = ctypes.windll.gdi32
        gdi32.CreateDCW.restype = wintypes.HDC
        gdi32.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SetDeviceGammaRamp.argtypes = [wintypes.HDC, ctypes.c_void_p]
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        ramp = RAMP()
        for i in range(256):
            base = i * 257
            ramp.r[i] = min(65535, int(base * rgb[0]))
            ramp.g[i] = min(65535, int(base * rgb[1]))
            ramp.b[i] = min(65535, int(base * rgb[2]))
        hdc = gdi32.CreateDCW("DISPLAY", device, None, None)
        if not hdc:
            return False
        try:
            return bool(gdi32.SetDeviceGammaRamp(hdc, ctypes.byref(ramp)))
        finally:
            gdi32.DeleteDC(hdc)

    @staticmethod
    def idle_seconds():
        if not IS_WIN:
            return 0.0

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        return ((tick - lii.dwTime) & 0xFFFFFFFF) / 1000.0

    @staticmethod
    def watching():
        """True while a video plays or a window is full screen, even without keyboard or mouse input."""
        if not IS_WIN:
            return False
        try:
            state = wintypes.ULONG()
            r = ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(state),
                                                              ctypes.sizeof(state))
            if r == 0 and state.value & 0x2:      # ES_DISPLAY_REQUIRED: a video player keeps the screen on
                return True
        except Exception:
            pass
        try:
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = wintypes.HWND
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return False
            buf = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, buf, 64)
            if buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                return False
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            user32.MonitorFromWindow.restype = wintypes.HANDLE

            class MI(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                            ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

            mi = MI()
            mi.cbSize = ctypes.sizeof(MI)
            hmon = user32.MonitorFromWindow(hwnd, 2)
            if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                return False
            m = mi.rcMonitor
            return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
        except Exception:
            return False

    @staticmethod
    def click_through(win):
        """Makes a Tk toplevel ignore the mouse and stay out of Alt+Tab."""
        if not IS_WIN:
            return
        user32 = ctypes.windll.user32
        user32.GetParent.restype = wintypes.HWND
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        GWL_EXSTYLE = -20
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        style |= 0x80000 | 0x20 | 0x80 | 0x08000000   # LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    @staticmethod
    def exe_command():
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}" --tray'
        return f'"{sys.executable}" "{os.path.abspath(__file__)}" --tray'

    @staticmethod
    def set_autostart(on):
        if not IS_WIN:
            return
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, Win.RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                if on:
                    winreg.SetValueEx(k, "EyeGuard", 0, winreg.REG_SZ, Win.exe_command())
                else:
                    try:
                        winreg.DeleteValue(k, "EyeGuard")
                    except FileNotFoundError:
                        pass
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Colour engine: gamma ramps per monitor, with a click-through overlay as fallback
# ---------------------------------------------------------------------------

class ColorEngine:
    def __init__(self, root):
        self.root = root
        self.overlays = {}       # monitor key -> Toplevel
        self.last = None
        self.last_apply = 0.0
        self.status = "starting"

    @staticmethod
    def _key(m):
        return f'{m["x"]},{m["y"]},{m["w"]},{m["h"]}'

    def apply(self, tint, dim, color_name, engine, force=False):
        """tint 0..1 (colour strength), dim 0..0.8."""
        state = (round(tint, 3), round(dim, 3), color_name, engine)
        now = time.time()
        # Re-apply every 10 s: drivers and sleep/resume can reset gamma.
        if not force and state == self.last and now - self.last_apply < 10:
            return
        self.last, self.last_apply = state, now
        wp = COLORS.get(color_name, COLORS["Candle"])
        rgb = [(1 - tint * (1 - c)) * (1 - dim) for c in wp]
        mons = Win.monitors(self.root)
        gamma_ok, overlay_used = 0, 0
        seen = set()
        for m in mons:
            key = self._key(m)
            seen.add(key)
            ok = engine != "overlay" and Win.set_gamma(m["device"], rgb)
            if ok:
                gamma_ok += 1
                self._remove_overlay(key)
            else:
                if m["device"]:
                    Win.set_gamma(m["device"], (1, 1, 1))
                if tint < 0.005 and dim < 0.005:
                    self._remove_overlay(key)
                else:
                    self._overlay(key, m, tint, dim, color_name)
                    overlay_used += 1
        for key in list(self.overlays):
            if key not in seen:
                self._remove_overlay(key)
        n = len(mons)
        if tint < 0.005 and dim < 0.005:
            self.status = f"Off · {n} monitor{'s' if n > 1 else ''}"
        elif overlay_used == 0:
            self.status = f"Colour engine: gamma on {gamma_ok} monitor{'s' if gamma_ok > 1 else ''}"
        else:
            self.status = (f"Colour engine: overlay on {overlay_used}"
                           + (f", gamma on {gamma_ok}" if gamma_ok else "")
                           + f" of {n} monitor{'s' if n > 1 else ''}")

    def _overlay(self, key, m, tint, dim, color_name):
        t = tint * 0.75
        raw = 1 - (1 - t) * (1 - dim)
        k = t * (1 - dim) / raw if raw > 0 else 0
        base = COLOR_HEX.get(color_name, "#ff5a00")
        r, g, b = (int(base[i:i + 2], 16) for i in (1, 3, 5))
        color = f"#{int(r * k):02x}{int(g * k):02x}{int(b * k):02x}"
        alpha = min(raw, 0.85)
        win = self.overlays.get(key)
        if win is None:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.geometry(f'{m["w"]}x{m["h"]}+{m["x"]}+{m["y"]}')
            win.configure(bg=color)
            win.attributes("-topmost", True)
            win.attributes("-alpha", alpha)
            win.update_idletasks()
            Win.click_through(win)
            self.overlays[key] = win
        else:
            win.configure(bg=color)
            win.attributes("-alpha", alpha)
            win.attributes("-topmost", True)

    def _remove_overlay(self, key):
        win = self.overlays.pop(key, None)
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def restore(self):
        for m in Win.monitors(self.root):
            Win.set_gamma(m["device"], (1, 1, 1))
        for key in list(self.overlays):
            self._remove_overlay(key)
        self.last = None


# ---------------------------------------------------------------------------
# Full-screen dark cover on every monitor (breaks, daily limit, bedtime)
# ---------------------------------------------------------------------------

class Cover:
    def __init__(self, app):
        self.app = app
        self.wins = []
        self.kind = None
        self.labels = {}

    def show(self, kind, title, body, button=None):
        if self.kind == kind and self.wins:
            return
        self.hide()
        self.kind = kind
        p = PALETTE
        mons = Win.monitors(self.app.root)
        for idx, m in enumerate(mons):
            w = tk.Toplevel(self.app.root)
            w.overrideredirect(True)
            w.geometry(f'{m["w"]}x{m["h"]}+{m["x"]}+{m["y"]}')
            w.configure(bg="#000000", cursor="arrow")
            w.attributes("-topmost", True)
            w.attributes("-alpha", 0.0)
            w.protocol("WM_DELETE_WINDOW", lambda: None)
            w.bind("<Alt-F4>", lambda e: "break")
            if m["primary"] or idx == 0:
                box = tk.Frame(w, bg="#000000")
                box.place(relx=0.5, rely=0.5, anchor="center")
                big = tk.Label(box, text="", bg="#000000", fg="#334155", font=(self.app.font, 64, "bold"))
                big.pack()
                tk.Label(box, text=title, bg="#000000", fg=p["muted"],
                         font=(self.app.font, 26, "bold")).pack(pady=(14, 0))
                body_lab = tk.Label(box, text=body, bg="#000000", fg="#64748b", font=(self.app.font, 15),
                                    wraplength=min(720, int(m["w"] * 0.7)), justify="center")
                body_lab.pack(pady=(10, 0))
                self.labels["body"] = body_lab
                if button:
                    text, cmd = button
                    b = tk.Label(box, text=text, bg="#1e293b", fg=p["muted"], font=(self.app.font, 12),
                                 padx=22, pady=10, cursor="hand2")
                    b.pack(pady=(34, 0))
                    b.bind("<Button-1>", lambda e: cmd())
                self.labels["big"] = big
            self.wins.append(w)
        self._fade(0)

    def _fade(self, step):
        if not self.wins:
            return
        a = min(0.97, 0.97 * step / 15)
        for w in self.wins:
            try:
                w.attributes("-alpha", a)
            except tk.TclError:
                pass
        if step < 15:
            self.app.root.after(200, lambda: self._fade(step + 1))   # 3-second fade to dark

    def set_body(self, text):
        lab = self.labels.get("body")
        if lab is not None and lab.cget("text") != text:
            try:
                lab.configure(text=text)
            except tk.TclError:
                pass

    def set_big(self, text):
        lab = self.labels.get("big")
        if lab is not None:
            try:
                lab.configure(text=text)
            except tk.TclError:
                pass

    def keep_on_top(self):
        for w in self.wins:
            try:
                w.attributes("-topmost", True)
                w.lift()
            except tk.TclError:
                pass

    def hide(self):
        for w in self.wins:
            try:
                w.destroy()
            except tk.TclError:
                pass
        self.wins, self.kind, self.labels = [], None, {}


# ---------------------------------------------------------------------------
# Small custom widgets
# ---------------------------------------------------------------------------

class Toggle(tk.Canvas):
    def __init__(self, parent, value, command, bg):
        super().__init__(parent, width=46, height=26, bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.command = value, command
        self.bind("<Button-1>", lambda e: self.set(not self.value, notify=True))
        self.draw()

    def set(self, value, notify=False):
        self.value = value
        self.draw()
        if notify:
            self.command(value)

    def draw(self):
        self.delete("all")
        p = PALETTE
        track = p["teal"] if self.value else "#475569"
        self.create_oval(2, 4, 20, 22, fill=track, outline=track)
        self.create_oval(26, 4, 44, 22, fill=track, outline=track)
        self.create_rectangle(11, 4, 35, 22, fill=track, outline=track)
        x = 33 if self.value else 13
        self.create_oval(x - 10, 3, x + 10, 23, fill="#ffffff" if self.value else "#cbd5e1", outline="")


class Segmented(tk.Frame):
    def __init__(self, parent, options, value, command, font, compact=False):
        p = PALETTE
        super().__init__(parent, bg=p["field"], padx=4, pady=4)
        self.items, self.command = {}, command
        for key, label in options:
            lab = tk.Label(self, text=label, bg=p["field"], fg=p["muted"], font=(font, 10 if compact else 11, "bold"),
                           padx=12 if compact else 8, pady=6 if compact else 8, cursor="hand2")
            lab.pack(side="left", fill="x", expand=not compact, padx=1)
            lab.bind("<Button-1>", lambda e, k=key: self.command(k))
            self.items[key] = lab
        self.set(value)

    def set(self, value, enabled=True):
        p = PALETTE
        for key, lab in self.items.items():
            sel = key == value
            lab.configure(bg=p["teal_dark"] if sel else p["field"],
                          fg="#ffffff" if sel else (p["muted"] if enabled else "#3b4658"))


class Slider(tk.Canvas):
    """Flat slider: thin track, coloured fill, round knob."""

    def __init__(self, parent, lo, hi, value, color, command, bg):
        super().__init__(parent, height=26, bg=bg, highlightthickness=0, cursor="hand2")
        self.lo, self.hi, self.value, self.color, self.command = lo, hi, value, color, command
        self.bind("<Configure>", lambda e: self.draw())
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)

    def _drag(self, e):
        w = max(self.winfo_width() - 20, 1)
        frac = min(1.0, max(0.0, (e.x - 10) / w))
        v = int(round(self.lo + frac * (self.hi - self.lo)))
        if v != self.value:
            self.value = v
            self.draw()
            self.command(v)

    def draw(self):
        self.delete("all")
        w = self.winfo_width()
        if w < 24:
            return
        frac = (self.value - self.lo) / float(self.hi - self.lo)
        x = 10 + frac * (w - 20)
        self.create_line(10, 13, w - 10, 13, fill="#334155", width=4, capstyle="round")
        self.create_line(10, 13, x, 13, fill=self.color, width=4, capstyle="round")
        self.create_oval(x - 9, 4, x + 9, 22, fill=self.color, outline="")


class Bar(tk.Canvas):
    def __init__(self, parent, bg):
        super().__init__(parent, height=10, bg=bg, highlightthickness=0)
        self.frac, self.color = 0.0, PALETTE["teal"]
        self.bind("<Configure>", lambda e: self.draw())

    def set(self, frac, color):
        self.frac, self.color = max(0.0, min(1.0, frac)), color
        self.draw()

    def draw(self):
        self.delete("all")
        w = self.winfo_width()
        if w < 4:
            return
        self.create_rectangle(0, 1, w, 9, fill="#334155", outline="")
        if self.frac > 0:
            self.create_rectangle(0, 1, max(6, int(w * self.frac)), 9, fill=self.color, outline="")


class WeekChart(tk.Canvas):
    """Seven bars: screen time per day, today on the right."""

    def __init__(self, parent, bg, font):
        super().__init__(parent, height=96, bg=bg, highlightthickness=0)
        self.values, self.labels, self.limit, self.font = [0] * 7, [""] * 7, 0, font
        self.bind("<Configure>", lambda e: self.draw())

    def set(self, values, labels, limit):
        if (values, labels, limit) != (self.values, self.labels, self.limit):
            self.values, self.labels, self.limit = values, labels, limit
            self.draw()

    def draw(self):
        p = PALETTE
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 50:
            return
        chart_h = h - 22
        mx = max([self.limit, 3600] + list(self.values))
        slot = w / 7.0
        bw = min(slot * 0.45, 34)
        if self.limit:
            y = chart_h - chart_h * self.limit / mx
            self.create_line(0, y, w, y, fill="#6b3a46", dash=(4, 3))
        for i, v in enumerate(self.values):
            x = slot * i + slot / 2
            bh = max(3, chart_h * v / mx)
            over = self.limit and v >= self.limit
            color = p["rose"] if over else p["teal"] if i == 6 else "#2b6f6a"
            self.create_rectangle(x - bw / 2, chart_h - bh, x + bw / 2, chart_h, fill=color, outline="")
            self.create_text(x, h - 9, text=self.labels[i], fill=p["text"] if i == 6 else p["faint"],
                             font=(self.font, 9))


class ScrollPage(tk.Frame):
    """A page that scrolls only when the window is too small for its content."""

    def __init__(self, parent):
        p = PALETTE
        super().__init__(parent, bg=p["bg"])
        self.canvas = tk.Canvas(self, bg=p["bg"], highlightthickness=0, bd=0)
        self.body = tk.Frame(self.canvas, bg=p["bg"])
        self.win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.canvas.pack(fill="both", expand=True)
        self.body.bind("<Configure>", lambda e: self._sync())
        self.canvas.bind("<Configure>", lambda e: self._sync())
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _sync(self):
        self.canvas.itemconfigure(self.win, width=self.canvas.winfo_width())
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _wheel(self, e):
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-e.delta / 120), "units")


# ---------------------------------------------------------------------------
# The application
# ---------------------------------------------------------------------------

class App:
    NAV = [("home", "⌂", "Home"), ("filter", "☀", "Filter"), ("breaks", "◔", "Breaks"),
           ("bedtime", "☾", "Bedtime"), ("settings", "⚙", "Settings")]

    def __init__(self, start_hidden=False, selftest=False):
        self.selftest = selftest
        self.settings = load_json("settings.json", DEFAULTS)
        self.state = load_json("state.json", {"day": "", "usage": 0.0, "em_night": "", "em_count": 0,
                                              "em_until": 0.0, "warned_limit": "", "history": {},
                                              "pomo_focus": 0.0, "pomo_phase": 0, "pomo_break_ends": 0.0,
                                              "pomo_long": False})
        self.root = tk.Tk()
        self.root.withdraw()
        self.font = "Segoe UI" if IS_WIN else "DejaVu Sans"
        self.root.title(APP_NAME)
        self.root.configure(bg=PALETTE["bg"])
        self._set_icon()
        self.engine = ColorEngine(self.root)
        self.cover = Cover(self)
        self.pomo = Pomodoro()
        # Resume where it was: restarting the app must not skip a break
        self.pomo.focus = float(self.state.get("pomo_focus", 0.0))
        self.pomo.phase = int(self.state.get("pomo_phase", 0))
        if float(self.state.get("pomo_break_ends", 0.0)) > time.time():
            self.pomo.break_ends = float(self.state["pomo_break_ends"])
            self.pomo.long_break = bool(self.state.get("pomo_long", False))
        self.last_tick = time.time()
        self.last_save = 0.0
        self.call_pause_until = 0.0
        self.tray = None
        self.quitting = False
        self.page = "home"
        self.narrow = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        Win.set_autostart(self.settings["autostart"])
        self._start_tray()

        w, h = 1040, 700
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = min(w, int(sw * 0.9)), min(h, int(sh * 0.88))
        self.root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 3}")
        self.root.minsize(min(760, sw), min(520, sh))
        if not start_hidden:
            self.root.deiconify()
        self.tick()

    # ---------------- settings helpers ----------------

    def set(self, key, value):
        self.settings[key] = value
        save_json("settings.json", self.settings)
        if key == "autostart":
            Win.set_autostart(value)
        self.tick(schedule=False)

    def today(self):
        return dt.date.today().isoformat()

    def now_min(self):
        n = dt.datetime.now()
        return n.hour * 60 + n.minute + n.second / 60.0

    def utc_offset_min(self):
        off = dt.datetime.now().astimezone().utcoffset()
        return off.total_seconds() / 60.0 if off else 0.0

    def sun(self):
        return sun_times(dt.date.today(), self.settings["lat"], self.settings["lon"], self.utc_offset_min())

    def filter_factor(self):
        mode = self.settings["filter_mode"]
        if mode == "always":
            return 1.0
        if mode == "sun":
            s = self.sun()
            return night_factor(self.now_min(), s[0], s[1]) if s else 0.0
        return 0.0

    def night_key(self):
        n = dt.datetime.now()
        if n.hour * 60 + n.minute < self.settings["bed_start"]:
            n -= dt.timedelta(days=1)
        return n.date().isoformat()

    def bedtime_now(self):
        return self.settings["bedtime_on"] and in_window(self.settings["bed_start"], self.settings["bed_end"],
                                                         int(self.now_min()))

    def emergencies_left(self):
        used = self.state["em_count"] if self.state["em_night"] == self.night_key() else 0
        return EMERGENCY_PER_NIGHT - used

    def limit_reached(self):
        lim = self.settings["limit_min"]
        return lim > 0 and self.state["usage"] >= lim * 60

    # ---------------- main loop ----------------

    def tick(self, schedule=True):
        try:
            self._tick()
        except Exception as e:  # never let the loop die
            print("tick error:", e, file=sys.stderr)
        if schedule and not self.quitting:
            self.root.after(1000, self.tick)

    def _tick(self):
        now = time.time()
        dt_s = min(max(now - self.last_tick, 0), 5)
        self.last_tick = now
        if self.state["day"] != self.today():
            if self.state["day"] and self.state["usage"] > 0:
                hist = self.state.setdefault("history", {})
                hist[self.state["day"]] = self.state["usage"]
                for k in sorted(hist)[:-30]:
                    del hist[k]
            self.state.update(day=self.today(), usage=0.0)
            self._save_state()

        idle = Win.idle_seconds()
        if Win.watching():
            idle = 0.0          # watching a video or a full-screen app counts as using the computer
        active = idle < ACTIVE_IDLE_S
        bedtime = self.bedtime_now() and now >= self.state["em_until"]
        limit = self.limit_reached()
        calling = now < self.call_pause_until

        # usage counter
        if active and not bedtime and not limit and not self.pomo.on_break(now):
            self.state["usage"] += dt_s
            if now - self.last_save > 15:
                self._save_state()

        # Pomodoro
        ev = self.pomo.tick(now, dt_s, active, idle, blocked=bedtime or limit)
        if ev == "warn":
            self.notify("Break in 1 minute", "A 15-minute break is next." if self.pomo.phase == 1
                        else "A 5-minute break is next.")
        elif ev == "start":
            self._save_state()
            self.notify("Break time", "The screen goes dark for "
                        + ("15 minutes." if self.pomo.long_break else "5 minutes."))
        elif ev == "end":
            self._save_state()

        # ten-minute warning before the daily limit
        lim = self.settings["limit_min"]
        if lim and not limit and lim * 60 - self.state["usage"] <= 600 and self.state["warned_limit"] != self.today():
            self.state["warned_limit"] = self.today()
            self._save_state()
            self.notify("10 minutes of screen time left", "The computer screen closes for today at your limit.")

        # covers: bedtime > daily limit > break
        if bedtime:
            left = self.emergencies_left()
            btn = (f"Emergency: use {EMERGENCY_S // 60} min ({left} left)", self.use_emergency) if left > 0 else None
            self.cover.show("bedtime", "Bedtime",
                            f"Your computer is resting until {hhmm(self.settings['bed_end'])}. Sleep well.", btn)
            self.cover.set_big(hhmm(self.now_min()))
        elif limit:
            self.cover.show("limit", "Daily limit reached",
                            f"You have used your computer for {fmt_duration(lim * 60)} today. "
                            "It opens again tomorrow. Rest your eyes.")
            self.cover.set_big(fmt_duration(self.state["usage"]))
        elif self.pomo.on_break(now) and not calling:
            left = int(self.pomo.break_ends - now + 0.999)
            total = LONG_BREAK_S if self.pomo.long_break else SHORT_BREAK_S
            tips = LONG_TIPS if self.pomo.long_break else SHORT_TIPS
            tip = tips[int(max(0, total - left) // 20) % len(tips)]
            self.cover.show("break", "Long break" if self.pomo.long_break else "Short break", tip)
            self.cover.set_big(f"{left // 60}:{left % 60:02d}")
            self.cover.set_body(tip)
        else:
            self.cover.hide()
        if self.cover.wins:
            self.cover.keep_on_top()

        # colour filter + dim
        tint = self.filter_factor() * self.settings["strength"] / 100.0
        dim = self.settings["dim"] / 100.0
        if self.settings["dim_night_only"] and self.settings["filter_mode"] == "sun":
            dim *= self.filter_factor()
        self.engine.apply(tint, min(dim, 0.8), self.settings["color"], self.settings["engine"])

        if self.root.state() != "withdrawn":
            self.refresh()

    def use_emergency(self):
        if self.emergencies_left() <= 0:
            return
        nk = self.night_key()
        used = self.state["em_count"] if self.state["em_night"] == nk else 0
        self.state.update(em_night=nk, em_count=used + 1, em_until=time.time() + EMERGENCY_S)
        self._save_state()
        self.cover.hide()
        self.notify("Emergency use", f"You can use the computer for {EMERGENCY_S // 60} minutes.")

    def _save_state(self):
        self.state.update(pomo_focus=self.pomo.focus, pomo_phase=self.pomo.phase,
                          pomo_break_ends=self.pomo.break_ends, pomo_long=self.pomo.long_break)
        save_json("state.json", self.state)
        self.last_save = time.time()

    # ---------------- tray, notifications, window ----------------

    def _icon_image(self, size=64):
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            return None
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        s = size / 24.0
        d.ellipse([1 * s, 1 * s, 23 * s, 23 * s], fill=(15, 118, 110, 255))
        d.ellipse([4.5 * s, 7.5 * s, 19.5 * s, 16.5 * s], fill=(255, 255, 255, 255))
        d.ellipse([9.2 * s, 9.2 * s, 14.8 * s, 14.8 * s], fill=(15, 118, 110, 255))
        d.ellipse([12.0 * s, 10.3 * s, 13.8 * s, 12.1 * s], fill=(255, 255, 255, 255))
        return img

    def _set_icon(self):
        img = self._icon_image(64)
        if img is None:
            return
        try:
            from PIL import ImageTk
            self._tk_icon = ImageTk.PhotoImage(img)
            self.root.iconphoto(True, self._tk_icon)
        except Exception:
            pass

    def _start_tray(self):
        if self.selftest:
            return
        try:
            import pystray
        except ImportError:
            return
        img = self._icon_image(64)
        if img is None:
            return
        menu = pystray.Menu(
            pystray.MenuItem("Open Eye Guard", lambda: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem("Quit", lambda: self.root.after(0, self.quit),
                             enabled=lambda item: not self.cover.wins),
        )
        self.tray = pystray.Icon("EyeGuard", img, APP_NAME, menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def notify(self, title, msg):
        if self.tray is not None:
            try:
                self.tray.notify(msg, title)
                return
            except Exception:
                pass
        self._toast(title, msg)

    def _toast(self, title, msg):
        p = PALETTE
        t = tk.Toplevel(self.root)
        t.overrideredirect(True)
        t.attributes("-topmost", True)
        t.configure(bg=p["surface"], highlightthickness=1, highlightbackground=p["stroke"])
        tk.Label(t, text=title, bg=p["surface"], fg=p["text"], font=(self.font, 11, "bold"),
                 anchor="w").pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(t, text=msg, bg=p["surface"], fg=p["muted"], font=(self.font, 10), anchor="w",
                 justify="left", wraplength=300).pack(fill="x", padx=16, pady=(2, 12))
        t.update_idletasks()
        m = Win.monitors(self.root)[0]
        t.geometry(f"+{m['x'] + m['w'] - t.winfo_width() - 24}+{m['y'] + m['h'] - t.winfo_height() - 72}")
        self.root.after(7000, lambda: t.destroy() if t.winfo_exists() else None)

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.refresh()

    def hide_window(self):
        if self.tray is None:
            self.root.iconify()     # no tray available: keep running minimised
        else:
            self.root.withdraw()

    def quit(self):
        if self.cover.wins:
            return                  # no quitting during a break, limit or bedtime
        self.quitting = True
        self._save_state()
        self.engine.restore()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.destroy()

    # ---------------- UI ----------------

    def _build_ui(self):
        p, f = PALETTE, self.font
        style = ttk.Style(self.root)
        style.theme_use("clam")
        for name, color in (("Amber", p["amber"]), ("Indigo", p["indigo"])):
            style.configure(f"{name}.Horizontal.TScale", background=color, troughcolor="#334155",
                            bordercolor=p["surface"], lightcolor=color, darkcolor=color, sliderthickness=16)
        style.configure("Dark.TCombobox", fieldbackground=p["field"], background=p["field"], foreground=p["text"],
                        arrowcolor=p["muted"], bordercolor=p["stroke"], lightcolor=p["field"], darkcolor=p["field"])
        style.map("Dark.TCombobox", fieldbackground=[("readonly", p["field"])], foreground=[("readonly", p["text"])])
        self.root.option_add("*TCombobox*Listbox.background", p["field"])
        self.root.option_add("*TCombobox*Listbox.foreground", p["text"])

        self.side = tk.Frame(self.root, bg=p["surface"], width=210)
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        tk.Frame(self.root, bg=p["stroke"], width=1).pack(side="left", fill="y")
        self.main = tk.Frame(self.root, bg=p["bg"])
        self.main.pack(side="left", fill="both", expand=True)

        brand = tk.Frame(self.side, bg=p["surface"])
        brand.pack(fill="x", padx=18, pady=(22, 18))
        self.logo = tk.Canvas(brand, width=34, height=34, bg=p["surface"], highlightthickness=0)
        self.logo.pack(side="left")
        self.logo.create_oval(1, 1, 33, 33, fill="#0f766e", outline="")
        self.logo.create_oval(6, 11, 28, 23, fill="#ffffff", outline="")
        self.logo.create_oval(13, 13, 21, 21, fill="#0f766e", outline="")
        self.brand_text = tk.Frame(brand, bg=p["surface"])
        self.brand_text.pack(side="left", padx=(10, 0))
        tk.Label(self.brand_text, text=APP_NAME, bg=p["surface"], fg=p["text"], font=(f, 14, "bold")).pack(anchor="w")
        tk.Label(self.brand_text, text=f"v{VERSION} for Windows", bg=p["surface"], fg=p["faint"],
                 font=(f, 9)).pack(anchor="w")

        self.nav_items = {}
        for key, glyph, label in self.NAV:
            row = tk.Frame(self.side, bg=p["surface"], cursor="hand2")
            row.pack(fill="x", padx=10, pady=2)
            g = tk.Label(row, text=glyph, bg=p["surface"], fg=p["faint"], font=(f, 15), width=2)
            g.pack(side="left", padx=(8, 6), pady=8)
            t = tk.Label(row, text=label, bg=p["surface"], fg=p["muted"], font=(f, 11, "bold"), anchor="w")
            t.pack(side="left", fill="x")
            for wdg in (row, g, t):
                wdg.bind("<Button-1>", lambda e, k=key: self.show_page(k))
            self.nav_items[key] = (row, g, t)

        self.pages = {}
        for key, _, _ in self.NAV:
            pg = ScrollPage(self.main)
            self.pages[key] = pg
        self._page_home(self.pages["home"].body)
        self._page_filter(self.pages["filter"].body)
        self._page_breaks(self.pages["breaks"].body)
        self._page_bedtime(self.pages["bedtime"].body)
        self._page_settings(self.pages["settings"].body)
        self.show_page("home")
        self.root.bind("<Configure>", self._on_resize)

    def _on_resize(self, e):
        if e.widget is not self.root:
            return
        narrow = self.root.winfo_width() < 900
        if narrow != self.narrow:
            self.narrow = narrow
            self.side.configure(width=70 if narrow else 210)
            for row, g, t in self.nav_items.values():
                if narrow:
                    t.pack_forget()
                elif not t.winfo_ismapped():
                    t.pack(side="left", fill="x")
            if narrow:
                self.brand_text.pack_forget()
            elif not self.brand_text.winfo_ismapped():
                self.brand_text.pack(side="left", padx=(10, 0))
        wide = self.root.winfo_width() >= 1180
        if getattr(self, "_tiles_wide", None) != wide:
            self._tiles_wide = wide
            self._layout_tiles(wide)

    def show_page(self, key):
        p = PALETTE
        self.page = key
        for k, pg in self.pages.items():
            if k == key:
                pg.pack(fill="both", expand=True)
            else:
                pg.pack_forget()
        for k, (row, g, t) in self.nav_items.items():
            sel = k == key
            bg = "#16353b" if sel else p["surface"]
            for wdg in (row, g, t):
                wdg.configure(bg=bg)
            g.configure(fg=p["teal"] if sel else p["faint"])
            t.configure(fg=p["text"] if sel else p["muted"])
        self.refresh()

    # ---- building blocks ----

    def title(self, parent, text, sub):
        p, f = PALETTE, self.font
        box = tk.Frame(parent, bg=p["bg"])
        box.pack(fill="x", padx=28, pady=(24, 4))
        tk.Label(box, text=text, bg=p["bg"], fg=p["text"], font=(f, 20, "bold")).pack(anchor="w")
        if sub:
            tk.Label(box, text=sub, bg=p["bg"], fg=p["muted"], font=(f, 11)).pack(anchor="w", pady=(2, 0))

    def card(self, parent, title=None, sub=None, accent=None, trailing=None):
        p, f = PALETTE, self.font
        c = tk.Frame(parent, bg=p["surface"], highlightthickness=1, highlightbackground=p["stroke"])
        c.pack(fill="x", padx=28, pady=(14, 0))
        inner = tk.Frame(c, bg=p["surface"])
        inner.pack(fill="both", expand=True, padx=20, pady=18)
        if title:
            head = tk.Frame(inner, bg=p["surface"])
            head.pack(fill="x")
            if accent:
                dot = tk.Canvas(head, width=12, height=12, bg=p["surface"], highlightthickness=0)
                dot.create_oval(1, 1, 11, 11, fill=accent, outline="")
                dot.pack(side="left", padx=(0, 10))
            texts = tk.Frame(head, bg=p["surface"])
            texts.pack(side="left", fill="x", expand=True)
            tk.Label(texts, text=title, bg=p["surface"], fg=p["text"], font=(f, 14, "bold"),
                     anchor="w").pack(fill="x")
            if sub:
                lab = tk.Label(texts, text=sub, bg=p["surface"], fg=p["muted"], font=(f, 10), anchor="w",
                               justify="left")
                lab.pack(fill="x")
                lab.bind("<Configure>", lambda e, l=lab: l.configure(wraplength=max(200, e.width)))
            if trailing:
                trailing(head).pack(side="right")
        return inner

    def label(self, parent, text="", size=10, color=None, bold=False, bg=None, wrap=False):
        p = PALETTE
        lab = tk.Label(parent, text=text, bg=bg or p["surface"], fg=color or p["muted"],
                       font=(self.font, size, "bold" if bold else "normal"), anchor="w", justify="left")
        if wrap:   # only for labels packed with fill="x", whose width comes from the parent
            lab.bind("<Configure>", lambda e: lab.configure(wraplength=max(160, e.width)))
        return lab

    def slider(self, parent, text, key, lo, hi, style, color):
        p = PALETTE
        box = tk.Frame(parent, bg=p["surface"])
        box.pack(fill="x", pady=(16, 0))
        top = tk.Frame(box, bg=p["surface"])
        top.pack(fill="x")
        self.label(top, text, 11, p["text"]).pack(side="left")
        val = self.label(top, "", 11, color, bold=True)
        val.pack(side="right")
        val.configure(text=f"{self.settings[key]}%")

        def changed(v):
            val.configure(text=f"{v}%")
            self.set(key, v)

        Slider(box, lo, hi, self.settings[key], color, changed, p["surface"]).pack(fill="x", pady=(6, 0))
        return box

    # ---- pages ----

    def _page_home(self, body):
        p, f = PALETTE, self.font
        self.greet = self.label(body, "", 11, p["muted"], bg=p["bg"])
        self.greet.pack(anchor="w", padx=28, pady=(24, 0))
        tk.Label(body, text=APP_NAME, bg=p["bg"], fg=p["text"], font=(f, 20, "bold")).pack(anchor="w", padx=28)

        hero = tk.Frame(body, bg="#134e4a", highlightthickness=0)
        hero.pack(fill="x", padx=28, pady=(16, 0))
        hin = tk.Frame(hero, bg="#134e4a")
        hin.pack(fill="x", padx=22, pady=20)
        tk.Label(hin, text="RIGHT NOW", bg="#134e4a", fg="#99f6e4", font=(f, 9, "bold")).pack(anchor="w")
        self.hero_title = tk.Label(hin, text="", bg="#134e4a", fg="#ffffff", font=(f, 24, "bold"), anchor="w")
        self.hero_title.pack(anchor="w", pady=(4, 0))
        self.hero_sub = tk.Label(hin, text="", bg="#134e4a", fg="#ccfbf1", font=(f, 11), anchor="w", justify="left")
        self.hero_sub.pack(fill="x")
        self.hero_sub.bind("<Configure>", lambda e: self.hero_sub.configure(wraplength=max(160, e.width)))

        u = self.card(body, "Screen time today", None, p["teal"])
        row = tk.Frame(u, bg=p["surface"])
        row.pack(fill="x", pady=(8, 0))
        self.usage_val = self.label(row, "", 24, p["text"], bold=True)
        self.usage_val.pack(side="left")
        self.usage_of = self.label(row, "", 11, p["muted"])
        self.usage_of.pack(side="left", padx=(8, 0), pady=(10, 0))
        self.usage_left = self.label(row, "", 11, p["teal"], bold=True)
        self.usage_left.pack(side="right", pady=(10, 0))
        self.usage_bar = Bar(u, p["surface"])
        self.usage_bar.pack(fill="x", pady=(10, 0))
        lr = tk.Frame(u, bg=p["surface"])
        lr.pack(fill="x", pady=(14, 0))
        self.label(lr, "Daily limit", 11, p["text"]).pack(side="left")
        self.limit_seg = Segmented(lr, [(0, "Off"), (120, "2 h"), (180, "3 h"), (240, "4 h")],
                                   self.settings["limit_min"], self._set_limit, f, compact=True)
        self.limit_seg.pack(side="right")
        wk = tk.Frame(u, bg=p["surface"])
        wk.pack(fill="x", pady=(18, 0))
        self.label(wk, "Last 7 days", 10, p["muted"]).pack(side="left")
        self.week_avg = self.label(wk, "", 10, p["text"])
        self.week_avg.pack(side="right")
        self.week = WeekChart(u, p["surface"], f)
        self.week.pack(fill="x", pady=(6, 0))

        self.tiles_box = tk.Frame(body, bg=p["bg"])
        self.tiles_box.pack(fill="x", padx=28, pady=(14, 24))
        self.tiles = {}
        for key, color, label, page in (("filter", p["amber"], "Blue filter", "filter"),
                                        ("dim", p["indigo"], "Extra dim", "filter"),
                                        ("break", p["teal"], "Next break", "breaks"),
                                        ("bed", p["indigo"], "Bedtime", "bedtime")):
            t = tk.Frame(self.tiles_box, bg=p["surface"], highlightthickness=1, highlightbackground=p["stroke"],
                         cursor="hand2")
            inner = tk.Frame(t, bg=p["surface"])
            inner.pack(fill="both", expand=True, padx=18, pady=16)
            dot = tk.Canvas(inner, width=12, height=12, bg=p["surface"], highlightthickness=0)
            dot.create_oval(1, 1, 11, 11, fill=color, outline="")
            dot.pack(anchor="w")
            v = self.label(inner, "", 20, p["text"], bold=True)
            v.pack(anchor="w", pady=(14, 0))
            self.label(inner, label, 10, p["muted"]).pack(anchor="w")
            for wdg in (t, inner, dot, v):
                wdg.bind("<Button-1>", lambda e, pg=page: self.show_page(pg))
            self.tiles[key] = (t, v)
        self._layout_tiles(False)

    def _layout_tiles(self, wide):
        cols = 4 if wide else 2
        for i in range(4):
            self.tiles_box.columnconfigure(i, weight=1 if i < cols else 0, uniform="tile" if i < cols else "")
        for idx, key in enumerate(("filter", "dim", "break", "bed")):
            frame = self.tiles[key][0]
            frame.grid(row=idx // cols, column=idx % cols, sticky="nsew",
                       padx=(0 if idx % cols == 0 else 6, 0 if idx % cols == cols - 1 else 6), pady=6)

    def _set_limit(self, minutes):
        if self.limit_reached():
            self.notify("Daily limit", "The limit cannot be changed until tomorrow.")
            return
        self.set("limit_min", minutes)

    def _page_filter(self, body):
        p, f = PALETTE, self.font
        self.title(body, "Blue light filter", "A warm tint on every monitor that eases eye strain at night.")
        c = self.card(body)
        self.mode_seg = Segmented(c, [("off", "Off"), ("always", "Always"), ("sun", "Follow sun")],
                                  self.settings["filter_mode"], lambda v: self.set("filter_mode", v), f)
        self.mode_seg.pack(fill="x")
        sw_row = tk.Frame(c, bg=p["surface"])
        sw_row.pack(fill="x", pady=(14, 0))
        self.swatches = {}
        for i, name in enumerate(COLORS):
            sw_row.columnconfigure(i, weight=1, uniform="sw")
            box = tk.Frame(sw_row, bg=p["field"], highlightthickness=2, highlightbackground=p["field"], cursor="hand2")
            box.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 5, 0 if i == 3 else 5))
            dot = tk.Canvas(box, width=28, height=28, bg=p["field"], highlightthickness=0)
            dot.create_oval(2, 2, 26, 26, fill=COLOR_HEX[name], outline="")
            dot.pack(pady=(10, 2))
            lab = tk.Label(box, text=name, bg=p["field"], fg=p["muted"], font=(f, 10, "bold"))
            lab.pack(pady=(0, 10))
            for wdg in (box, dot, lab):
                wdg.bind("<Button-1>", lambda e, n=name: self.set("color", n))
            self.swatches[name] = (box, dot, lab)
        self.slider(c, "Strength", "strength", 0, 100, "Amber.Horizontal.TScale", p["amber"])
        self.slider(c, "Extra dim", "dim", 0, 80, "Indigo.Horizontal.TScale", p["indigo"])
        dn = tk.Frame(c, bg=p["surface"])
        dn.pack(fill="x", pady=(14, 0))
        self.label(dn, "Dim only at night (with Follow sun)", 11, p["text"]).pack(side="left")
        self.dim_toggle = Toggle(dn, self.settings["dim_night_only"], lambda v: self.set("dim_night_only", v),
                                 p["surface"])
        self.dim_toggle.pack(side="right")
        self.label(c, "Flicker-free dimming: keep your monitor's own brightness high and darken with Extra dim. "
                      "The backlight then never drops into the low range where many screens flicker.",
                   9, p["faint"], wrap=True).pack(fill="x", pady=(12, 0))

        loc = self.card(body, "Location", "Used to find sunset and sunrise.", p["teal"])
        self.sun_label = self.label(loc, "", 11, p["text"])
        self.sun_label.pack(fill="x", pady=(10, 0))
        row = tk.Frame(loc, bg=p["surface"])
        row.pack(fill="x", pady=(10, 0))
        self.lat_var = tk.StringVar(value=str(self.settings["lat"]))
        self.lon_var = tk.StringVar(value=str(self.settings["lon"]))
        for var, hint in ((self.lat_var, "Latitude"), (self.lon_var, "Longitude")):
            self.label(row, hint, 10, p["muted"]).pack(side="left", padx=(0, 6))
            e = tk.Entry(row, textvariable=var, width=10, bg=p["field"], fg=p["text"], insertbackground=p["text"],
                         relief="flat", font=(f, 11))
            e.pack(side="left", ipady=6, padx=(0, 14))
        save = tk.Label(row, text="Save", bg=p["teal_dark"], fg="#ffffff", font=(f, 10, "bold"), padx=16, pady=6,
                        cursor="hand2")
        save.pack(side="left")
        save.bind("<Button-1>", lambda e: self._save_location())
        self.engine_label = self.label(body, "", 9, p["faint"], bg=p["bg"])
        self.engine_label.pack(anchor="w", padx=28, pady=(10, 24))

    def _save_location(self):
        try:
            lat = float(self.lat_var.get().replace(",", "."))
            lon = float(self.lon_var.get().replace(",", "."))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except ValueError:
            self.notify("Location", "Latitude must be -90 to 90 and longitude -180 to 180.")
            return
        self.settings.update(lat=lat, lon=lon)
        self.set("lat", lat)

    def _page_breaks(self, body):
        p, f = PALETTE, self.font
        self.title(body, "Pomodoro breaks",
                   "25 minutes of use, then a break. The screen goes dark and breaks cannot be skipped.")
        c = self.card(body)
        steps = tk.Frame(c, bg=p["surface"])
        steps.pack(fill="x")
        self.steps = []
        for i, (num, word) in enumerate((("25", "focus"), ("5", "break"), ("25", "focus"), ("15", "break"))):
            steps.columnconfigure(i, weight=1, uniform="st")
            box = tk.Frame(steps, bg=p["field"], highlightthickness=2, highlightbackground=p["field"])
            box.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 5, 0 if i == 3 else 5))
            tk.Label(box, text=num, bg=p["field"], fg=p["text"], font=(f, 20, "bold")).pack(pady=(10, 0))
            tk.Label(box, text=word, bg=p["field"], fg=p["muted"], font=(f, 10)).pack(pady=(0, 10))
            self.steps.append(box)
        now = tk.Frame(c, bg=p["field"])
        now.pack(fill="x", pady=(14, 0))
        self.pomo_status = tk.Label(now, text="", bg=p["field"], fg=p["text"], font=(f, 20, "bold"), anchor="w")
        self.pomo_status.pack(fill="x", padx=18, pady=(14, 0))
        self.pomo_sub = tk.Label(now, text="", bg=p["field"], fg=p["muted"], font=(f, 10), anchor="w")
        self.pomo_sub.pack(fill="x", padx=18, pady=(0, 14))
        self.pomo_bar = Bar(c, p["surface"])
        self.pomo_bar.pack(fill="x", pady=(12, 0))

        info = self.card(body, "How it works", None, p["muted"])
        for line in ("Only time you are actively using the computer counts as focus time.",
                     "A notification comes one minute before each break.",
                     "The dark screen covers every monitor and fades in over three seconds.",
                     "Being away for 5 minutes counts as the short break, for 15 minutes as the long break."):
            self.label(info, "•  " + line, 10, p["muted"], wrap=True).pack(fill="x", pady=(6, 0))

    def _page_bedtime(self, body):
        p, f = PALETTE, self.font
        self.title(body, "Bedtime", "A dark screen covers your computer at night.")
        c = self.card(body)
        row = tk.Frame(c, bg=p["surface"])
        row.pack(fill="x")
        times = [hhmm(m) for m in range(0, 1440, 15)]
        self.bed_vars = {}
        for i, (key, lab) in enumerate((("bed_start", "Starts"), ("bed_end", "Ends"))):
            row.columnconfigure(i, weight=1, uniform="bt")
            box = tk.Frame(row, bg=p["field"])
            box.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 6 if i == 0 else 0))
            tk.Label(box, text=lab, bg=p["field"], fg=p["muted"], font=(f, 10)).pack(anchor="w", padx=16, pady=(12, 2))
            var = tk.StringVar(value=hhmm(self.settings[key]))
            cb = ttk.Combobox(box, textvariable=var, values=times, state="readonly", style="Dark.TCombobox",
                              font=(f, 18, "bold"), width=6)
            cb.pack(anchor="w", padx=16, pady=(0, 12))
            cb.bind("<<ComboboxSelected>>", lambda e, k=key, v=var: self._set_bed_time(k, v))
            self.bed_vars[key] = (var, cb)
        tr = tk.Frame(c, bg=p["surface"])
        tr.pack(fill="x", pady=(16, 0))
        self.label(tr, "Bedtime screen", 12, p["text"], bold=True).pack(side="left")
        self.bed_toggle = Toggle(tr, self.settings["bedtime_on"], self._set_bedtime_on, p["surface"])
        self.bed_toggle.pack(side="right")
        self.bed_note = self.label(c, "", 10, p["faint"], wrap=True)
        self.bed_note.pack(fill="x", pady=(10, 0))

    def _set_bed_time(self, key, var):
        if self.bedtime_now():
            var.set(hhmm(self.settings[key]))
            return
        h, m = var.get().split(":")
        val = int(h) * 60 + int(m)
        other = "bed_end" if key == "bed_start" else "bed_start"
        if val == self.settings[other]:
            var.set(hhmm(self.settings[key]))
            return
        self.set(key, val)

    def _set_bedtime_on(self, value):
        if not value and self.bedtime_now():
            self.bed_toggle.set(True)
            return
        self.set("bedtime_on", value)

    def _page_settings(self, body):
        p, f = PALETTE, self.font
        self.title(body, "Settings", None)
        c = self.card(body)
        r = tk.Frame(c, bg=p["surface"])
        r.pack(fill="x")
        texts = tk.Frame(r, bg=p["surface"])
        texts.pack(side="left", fill="x", expand=True)
        self.label(texts, "Start with Windows", 12, p["text"], bold=True).pack(anchor="w")
        self.label(texts, "Eye Guard starts in the tray when you sign in, so breaks and limits always run.",
                   10, p["muted"], wrap=True).pack(fill="x")
        Toggle(r, self.settings["autostart"], lambda v: self.set("autostart", v), p["surface"]).pack(side="right")

        e = self.card(body, "Colour engine", "Auto uses the graphics card's gamma for a true colour change. "
                                             "If Windows refuses it, a see-through overlay is used instead.", p["sky"])
        self.engine_seg = Segmented(e, [("auto", "Auto (gamma)"), ("overlay", "Overlay")], self.settings["engine"],
                                    lambda v: self.set("engine", v), f)
        self.engine_seg.pack(fill="x", pady=(12, 0))
        self.engine_label2 = self.label(e, "", 10, p["faint"], wrap=True)
        self.engine_label2.pack(fill="x", pady=(10, 0))

        a = self.card(body, "About", None, p["muted"])
        self.label(a, f"{APP_NAME} {VERSION} for Windows. Closing the window keeps it running in the tray "
                      "(bottom-right, next to the clock). Quit from the tray icon; quitting is not possible "
                      "during a break, the daily limit or bedtime.", 10, p["muted"], wrap=True).pack(fill="x", pady=(8, 0))

    # ---- refresh ----

    def refresh(self):
        if not hasattr(self, "hero_title"):
            return
        p = PALETTE
        now = time.time()
        h = dt.datetime.now().hour
        self.greet.configure(text="Good night" if h < 5 else "Good morning" if h < 12 else
                             "Good afternoon" if h < 17 else "Good evening" if h < 21 else "Good night")
        s = self.sun()
        mode = self.settings["filter_mode"]
        pct = int(round(self.filter_factor() * self.settings["strength"]))

        # hero
        if self.limit_reached():
            self.hero_title.configure(text="Daily limit reached")
            self.hero_sub.configure(text="The computer opens again tomorrow.")
        elif self.bedtime_now():
            self.hero_title.configure(text="Bedtime")
            self.hero_sub.configure(text=f"Rest well. The screen opens at {hhmm(self.settings['bed_end'])}.")
        elif pct > 0:
            self.hero_title.configure(text=f"Filter {pct}%")
            self.hero_sub.configure(text="Night mode is on. It fades out before sunrise." if mode == "sun"
                                    else "The warm filter is on.")
        else:
            self.hero_title.configure(text="Daytime" if mode == "sun" else "Filter off")
            self.hero_sub.configure(text=f"The filter turns on after sunset at {hhmm(s[1])}." if mode == "sun" and s
                                    else "Open the Filter page to turn it on.")

        # usage
        used, lim = self.state["usage"], self.settings["limit_min"]
        self.usage_val.configure(text=fmt_duration(used))
        self.usage_of.configure(text=f"of {fmt_duration(lim * 60)}" if lim else "")
        frac = used / (lim * 60) if lim else 0
        reached = lim and used >= lim * 60
        self.usage_bar.set(frac, p["rose"] if frac >= 1 else p["amber"] if frac >= 0.75 else p["teal"])
        self.usage_left.configure(text="No limit" if not lim else "Limit reached" if reached
                                  else f"{fmt_duration(lim * 60 - used)} left",
                                  fg=p["rose"] if reached else p["teal"])
        self.limit_seg.set(lim, enabled=not reached)
        hist = self.state.get("history", {})
        vals, labs, have = [], [], []
        for i in range(6, -1, -1):
            d = dt.date.today() - dt.timedelta(days=i)
            v = used if i == 0 else hist.get(d.isoformat())
            vals.append(v or 0)
            labs.append(d.strftime("%a")[:2])
            if v is not None:
                have.append(v)
        self.week.set(vals, labs, lim * 60)
        self.week_avg.configure(text="Average " + fmt_duration(sum(have) / len(have) if have else 0))

        # tiles
        self.tiles["filter"][1].configure(text="Off" if mode == "off" else f"{pct}%")
        self.tiles["dim"][1].configure(text=f"{self.settings['dim']}%" if self.settings["dim"] else "Off")
        on_break = self.pomo.on_break(now)
        focus_left = max(0, FOCUS_S - self.pomo.focus)
        self.tiles["break"][1].configure(text="Now" if on_break else f"{math.ceil(focus_left / 60)} min")
        self.tiles["bed"][1].configure(text=hhmm(self.settings["bed_start"]) if self.settings["bedtime_on"] else "Off")

        # filter page
        self.mode_seg.set(mode)
        for name, (box, dot, lab) in self.swatches.items():
            sel = name == self.settings["color"]
            box.configure(highlightbackground=p["teal"] if sel else p["field"])
            lab.configure(fg=p["text"] if sel else p["muted"])
        loc = ("Hargeisa" if (abs(self.settings["lat"] - DEFAULT_LAT) < 1e-4 and
                              abs(self.settings["lon"] - DEFAULT_LON) < 1e-4)
               else f"{self.settings['lat']:.3f}, {self.settings['lon']:.3f}")
        self.sun_label.configure(text=f"{loc}  ·  Sunrise {hhmm(s[0])}  ·  Sunset {hhmm(s[1])}" if s
                                 else f"{loc}  ·  Sun times unavailable here")
        self.engine_label.configure(text=self.engine.status)
        self.engine_label2.configure(text=self.engine.status)
        self.engine_seg.set(self.settings["engine"])

        # breaks page
        step = (3 if self.pomo.long_break else 1) if on_break else (0 if self.pomo.phase == 0 else 2)
        for i, box in enumerate(self.steps):
            box.configure(highlightbackground=p["teal"] if i == step else p["field"])
        if on_break:
            left = int(self.pomo.break_ends - now)
            self.pomo_status.configure(text=f"Break · {left // 60}:{left % 60:02d} left")
            self.pomo_sub.configure(text="Long break (15 min)" if self.pomo.long_break else "Short break (5 min)")
            total = LONG_BREAK_S if self.pomo.long_break else SHORT_BREAK_S
            self.pomo_bar.set(1 - left / total, p["indigo"])
        else:
            self.pomo_status.configure(text=f"Next break in {math.ceil(focus_left / 60)} min")
            self.pomo_sub.configure(text="Then a long break (15 min)" if self.pomo.phase == 1
                                    else "Then a short break (5 min)")
            self.pomo_bar.set(self.pomo.focus / FOCUS_S, p["teal"])

        # bedtime page
        locked = self.bedtime_now()
        for key, (var, cb) in self.bed_vars.items():
            if not cb.focus_get() == cb:
                var.set(hhmm(self.settings[key]))
            cb.configure(state="disabled" if locked else "readonly")
        self.bed_toggle.set(self.settings["bedtime_on"])
        self.bed_note.configure(text=f"\"Emergency\" gives {EMERGENCY_S // 60} minutes of use, "
                                     f"{EMERGENCY_PER_NIGHT} times a night. Times cannot be changed during bedtime.")

    # ---------------- self-test (runs on the GitHub Windows build machine) ----------------

    def run_selftest(self, out_dir):
        """Opens every page at two window sizes, saves screenshots, checks the colour engine."""
        os.makedirs(out_dir, exist_ok=True)
        log = []
        self.root.deiconify()
        try:
            from PIL import ImageGrab
        except ImportError:
            ImageGrab = None

        def shot(name):
            self.root.update()
            time.sleep(0.4)
            self.root.update()
            if ImageGrab is None:
                return
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            w, h = self.root.winfo_width(), self.root.winfo_height()
            ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).save(os.path.join(out_dir, name))

        today = dt.date.today()
        self.state["history"] = {(today - dt.timedelta(days=i)).isoformat(): s
                                 for i, s in zip(range(1, 7), (7200, 11500, 9000, 12600, 5400, 10200))}
        self.state["usage"] = 4300
        for size in ("1040x700", "800x560"):
            self.root.geometry(size + "+20+20")
            self.root.update()
            for key, _, _ in self.NAV:
                self.show_page(key)
                shot(f"{size}_{key}.png")
        mons = Win.monitors(self.root)
        log.append(f"monitors: {mons}")
        self.engine.apply(0.6, 0.0, "Candle", "auto", force=True)
        log.append("auto engine: " + self.engine.status)
        # Overlay engine, driven through the normal loop (settings changed in memory only)
        saved = dict(self.settings)
        self.settings.update(filter_mode="always", engine="overlay", strength=60, dim=20, dim_night_only=False)
        self.show_page("filter")
        for _ in range(15):
            self.root.update()
            time.sleep(0.2)
        log.append("overlay engine: " + self.engine.status)
        if ImageGrab is not None:
            ImageGrab.grab(all_screens=True).save(os.path.join(out_dir, "overlay.png"))
        self.settings.clear()
        self.settings.update(saved)
        # A real short break: the loop shows the dark cover on every monitor
        self.pomo.break_ends = time.time() + SHORT_BREAK_S
        self.pomo.long_break = False
        for _ in range(25):
            self.root.update()
            time.sleep(0.2)
        log.append(f"cover windows: {len(self.cover.wins)} (kind={self.cover.kind})")
        if ImageGrab is not None:
            ImageGrab.grab(all_screens=True).save(os.path.join(out_dir, "cover.png"))
        self.pomo.cancel()
        self.cover.hide()
        self.engine.restore()
        log.append("idle seconds: %.1f" % Win.idle_seconds())
        log.append("watching (video/full screen): %s" % Win.watching())
        with open(os.path.join(out_dir, "selftest.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(log) + "\nOK\n")
        self.quitting = True
        self.root.destroy()


def main():
    args = sys.argv[1:]
    Win.dpi_aware()
    if "--selftest" in args:
        out = args[args.index("--selftest") + 1] if len(args) > args.index("--selftest") + 1 else "selftest"
        app = App(start_hidden=False, selftest=True)
        app.root.after(1500, lambda: app.run_selftest(out))
        app.root.mainloop()
        return
    if not Win.single_instance():
        return
    app = App(start_hidden="--tray" in args)
    try:
        app.root.mainloop()
    finally:
        try:
            app.engine.restore()
        except Exception:
            pass


if __name__ == "__main__":
    main()
