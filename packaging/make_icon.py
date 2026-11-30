"""Draw the app icon and write baresnap.ico, baresnap.icns and baresnap.png.

    pip install pillow && python packaging/make_icon.py
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
ORANGE, DARK, WHITE = (194, 65, 12, 255), (124, 38, 6, 255), (255, 255, 255, 255)


def draw(size: int = 1024) -> Image.Image:
    s = size / 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([64 * s, 64 * s, 960 * s, 960 * s], radius=220 * s, fill=ORANGE)
    # camera body and viewfinder bump
    d.rounded_rectangle([170 * s, 330 * s, 854 * s, 780 * s], radius=80 * s, fill=WHITE)
    d.rounded_rectangle([380 * s, 250 * s, 644 * s, 360 * s], radius=36 * s, fill=WHITE)
    # lens
    d.ellipse([352 * s, 395 * s, 672 * s, 715 * s], fill=ORANGE)
    d.ellipse([410 * s, 453 * s, 614 * s, 657 * s], fill=WHITE)
    # location pin, struck through: "no location"
    cx, cy = 512 * s, 540 * s
    d.ellipse([cx - 62 * s, cy - 92 * s, cx + 62 * s, cy + 32 * s], fill=DARK)
    d.polygon([(cx - 54 * s, cy - 2 * s), (cx + 54 * s, cy - 2 * s), (cx, cy + 92 * s)], fill=DARK)
    d.ellipse([cx - 24 * s, cy - 54 * s, cx + 24 * s, cy - 6 * s], fill=WHITE)
    d.line([(cx - 120 * s, cy + 110 * s), (cx + 120 * s, cy - 150 * s)], fill=WHITE, width=int(56 * s))
    d.line([(cx - 120 * s, cy + 110 * s), (cx + 120 * s, cy - 150 * s)], fill=DARK, width=int(26 * s))
    return img


if __name__ == "__main__":
    big = draw(1024)
    big.save(os.path.join(HERE, "baresnap.png"))
    big.save(os.path.join(HERE, "baresnap.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    big.save(os.path.join(HERE, "baresnap.icns"))
    print("icons written")
