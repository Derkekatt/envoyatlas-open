r"""Draw the app icons (8 December 2026): a gold diamond on dark blue, like the
"◆" in the site's top bar. Run from the repository root to redraw them:
    .venv\Scripts\python.exe scripts\make_app_icons.py
"""
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).resolve().parents[1] / "home" / "static" / "home"
NAVY_TOP, NAVY_BOTTOM = (0x2a, 0x1c, 0x01), (0x6a, 0x48, 0x05)  # BGR: #011c2a → #05486a
GOLD = (0x03, 0xb7, 0xff)  # BGR for #ffb703


def icon(size, *, diamond=0.62, background=True):
    scale = 4
    big = size * scale
    image = np.zeros((big, big, 4), np.uint8)
    if background:
        rows = np.linspace(0, 1, big)[:, None]
        for channel in range(3):
            image[:, :, channel] = (NAVY_TOP[channel] * (1 - rows) + NAVY_BOTTOM[channel] * rows).astype(np.uint8)
        image[:, :, 3] = 255
    centre, half = big / 2, big * diamond / 2
    points = np.array([[centre, centre - half], [centre + half, centre], [centre, centre + half], [centre - half, centre]], np.int32)
    if background:
        glow = np.zeros((big, big), np.uint8)
        cv2.fillPoly(glow, [points], 255)
        glow = cv2.GaussianBlur(glow, (0, 0), big * 0.06)
        for channel in range(3):
            image[:, :, channel] = np.clip(image[:, :, channel] + glow / 255 * GOLD[channel] * 0.45, 0, 255).astype(np.uint8)
        colour = (*GOLD, 255)
    else:
        colour = (255, 255, 255, 255)  # monochrome badge: only the shape counts
    cv2.fillPoly(image, [points], colour, lineType=cv2.LINE_AA)
    return cv2.resize(image, (size, size), interpolation=cv2.INTER_AREA)


def main():
    for name, size, options in (("app-icon-180.png", 180, {}), ("app-icon-192.png", 192, {}),
                                ("app-icon-512.png", 512, {}),
                                # Maskable: the shape inside the 80 % safe circle.
                                ("app-icon-maskable-512.png", 512, {"diamond": 0.46}),
                                ("app-badge-96.png", 96, {"diamond": 0.8, "background": False})):
        cv2.imwrite(str(OUT / name), icon(size, **options))
        print("wrote", name)


if __name__ == "__main__":
    main()
