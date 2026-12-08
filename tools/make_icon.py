#!/usr/bin/env python3
"""make_icon.py - render the app icon with blackhole.py's own renderer: the lensed disk, photon ring
and jets in a round dark badge. Writes assets/icon.png (512 px) and assets/icon.ico (16-256 px).

    python tools/make_icon.py
"""
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import blackhole as bh  # noqa: E402

N = 768                                       # render size; downsampled for every icon size
SIZES = [16, 24, 32, 48, 64, 128, 256]


def render():
    bh.CW = bh.CH = 1                         # one light sample per pixel: smooth, no glyphs at icon size
    bh.JET_GAIN = 0.4                         # dimmer jets, so the shadow still reads at 16-32 px
    s = bh.Scene(N, N)
    s.sky_lookup = lambda th, ph, t: np.zeros((len(th), 3), np.float32)   # no stars: crisp when small
    s.set_view(0.0, math.radians(11), math.radians(32))
    hdr = np.zeros((s.n, 3), np.float32)
    s._main(hdr, 40.0, 40.0)
    ld = 1 - np.exp(-hdr * bh.EXPOSURE * 1.3)
    im = Image.fromarray((ld.reshape(N, N, 3) * 255).astype(np.uint8)).convert("RGBA")
    mask = Image.new("L", (N, N))
    ImageDraw.Draw(mask).ellipse([6, 6, N - 6, N - 6], fill=255)
    badge = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    badge.paste(Image.new("RGBA", (N, N), (6, 3, 14, 255)), mask=mask)
    badge.paste(im, mask=mask)
    return badge


if __name__ == "__main__":
    icon = render()
    os.makedirs(os.path.join(ROOT, "assets"), exist_ok=True)
    icon.resize((512, 512), Image.LANCZOS).save(os.path.join(ROOT, "assets", "icon.png"))
    icon.save(os.path.join(ROOT, "assets", "icon.ico"), sizes=[(n, n) for n in SIZES])
    check = Image.open(os.path.join(ROOT, "assets", "icon.ico"))
    assert sorted(check.info["sizes"]) == [(n, n) for n in SIZES], check.info["sizes"]
    print("wrote assets/icon.png and assets/icon.ico", sorted(check.info["sizes"]))
