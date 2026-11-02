"""Draws the Eye Guard icon and saves it as a multi-size .ico (used by the Windows build)."""
import sys

from PIL import Image, ImageDraw


def draw(size):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 24.0
    d.ellipse([1 * s, 1 * s, 23 * s, 23 * s], fill=(15, 118, 110, 255))
    d.ellipse([4.5 * s, 7.5 * s, 19.5 * s, 16.5 * s], fill=(255, 255, 255, 255))
    d.ellipse([9.2 * s, 9.2 * s, 14.8 * s, 14.8 * s], fill=(15, 118, 110, 255))
    d.ellipse([12.0 * s, 10.3 * s, 13.8 * s, 12.1 * s], fill=(255, 255, 255, 255))
    return img


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "icon.ico"
    draw(256).save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("saved", out)
