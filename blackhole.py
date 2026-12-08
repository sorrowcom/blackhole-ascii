#!/usr/bin/env python3
"""blackhole.py - a live ASCII-art black hole, drawn every frame out of tiny glyphs.

Needs only numpy, Pillow and tkinter. Runs at 120 fps: frames render in parallel worker processes
(shared memory, round-robin) and the window shows them in order, evenly paced.
Mouse: drag to turn the camera around the hole (it keeps spinning if you flick), wheel to zoom,
       double-click to re-centre.
Keys:  arrows turn, +/- zoom, C re-centre, F / F11 fullscreen, R replay intro, Space skip intro,
       Esc leave fullscreen (or close: plays the outro; close again to quit at once).
`python blackhole.py --bench [outdir]` renders intro, turning and outro headless, prints timings, saves frames.
"""
import math
import multiprocessing as mp
import os
import queue
import sys
import time
from multiprocessing import shared_memory

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

PHRASE = "event horizon"
NCH = len(PHRASE)
CYC = PHRASE + " "                # what the grid cycles through, so it wraps as "...horizon event..."
NG = len(CYC)
CW, CH = 5, 7                      # glyph cell in pixels -> 256x102 grid at 1280x720
WIN_W, WIN_H = 1280, 720
FPS = 120                          # target; locked to a whole fraction of the monitor's refresh rate
# one frame takes ~25-40 ms on one core (more while the camera turns), so whole frames render in
# parallel worker processes; 8 give each one a 66 ms budget at 120 fps
WORKERS = max(2, min(8, (os.cpu_count() or 4) - 2))
VFOV0 = math.radians(30)
YAW0, PITCH0 = 0.0, math.radians(4.5)
FOV_MIN, FOV_MAX, PITCH_MAX = math.radians(12), math.radians(60), math.radians(86)
CAM_DIST = 30.0                    # units of Schwarzschild radius
R_IN, R_OUT = 3.0, 14.0
B_CRIT = 1.5 * math.sqrt(3)       # critical impact parameter (shadow edge) for rs = 1
OMEGA_K = 5.4                      # disk angular speed = OMEGA_K * r^-1.5 rad/s
SKY_W, SKY_H = 1440, 720
SKY_SPIN = 8.0                     # sky rotation, texels per second
NR, NP = 128, 1024                 # disk texture (radius, azimuth)
TRAIL, EXPOSURE, BLOOM = 0.72, 1.0, 0.8
JET_GAIN, DISK_GAIN, RING_GAIN = 1.4, 3.6, 1.0
NQ, PHI_STEP = 1536, 0.01          # lensing table: impact-parameter rows x orbit-angle columns
PHI_TAB, PHI_ESC = 3 * math.pi + 0.05, 7 * math.pi
VORTEX_EL, VORTEX_D = 0.5, 3.0      # intro collapse whirlpool: tilt and camera distance

# intro timeline (seconds)
T_TYPE0, T_CHAR = 0.3, 0.06
T_SWARM, T_STAR = 1.5, 2.7
SW_SPREAD, SW_FLY = 0.6, 1.0       # swarm: launch spread, flight time
T_COL, T_COL_END, T_SN = 4.4, 5.6, 5.85
T_OPEN, OPEN_DUR = 6.85, 1.6
T_RING, RING_DUR = 7.2, 1.2
T_INFALL = 7.0
T_IGN, IGN_DUR = 8.2, 2.0
T_JET, T_MAIN = 9.4, 10.5
# outro timeline (seconds after close)
O_IMPLODE, O_CARD = 2.4, 3.0
# end card (seconds after O_CARD): scan in, lens grows, swallow, singularity flash, last cursor
C_REVEAL, C_LENS, C_SWALLOW, C_FLASH, C_CURSOR = 0.45, 2.3, 3.0, 3.25, 4.3
O_END = O_CARD + C_CURSOR + 0.4
WHITE_GOLD = np.array([2.0, 1.45, 0.7], np.float32)

TEXT_COL = np.array([0.85, 1.0, 0.92], np.float32) * 1.5
GOLD = np.array([1.6, 1.05, 0.45], np.float32)
VIOLET = np.array([0.8, 0.45, 1.7], np.float32)
JET_COL = np.array([0.45, 0.7, 1.5], np.float32)
JET_CORE = np.array([1.1, 1.3, 1.8], np.float32)
BLUE_RING = np.array([0.5, 0.85, 2.2], np.float32)
GOLD_RING = np.array([2.2, 1.4, 0.35], np.float32)
HAZE = np.array([0.5, 0.22, 0.08], np.float32)

REG_FONTS = ["consola.ttf", "DejaVuSansMono.ttf", "Menlo.ttc", "cour.ttf"]
BOLD_FONTS = ["consolab.ttf", "DejaVuSansMono-Bold.ttf", "Menlo.ttc", "courbd.ttf"]


def sstep(e0, e1, x):
    x = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return x * x * (3 - 2 * x)


def load_font(names, size):
    for n in names:
        for d in ("", "C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/", "/System/Library/Fonts/"):
            try:
                return ImageFont.truetype(d + n, size)
            except OSError:
                pass
    return ImageFont.load_default(size)


def build_atlas():
    """(2 scanline parities x 3 weights x NG chars, CH, CW) uint8 glyph masks."""
    m = np.zeros((2, NG, CH, CW), np.float32)
    for wi, names in enumerate((REG_FONTS, BOLD_FONTS)):
        font = load_font(names, 9)
        for ci, ch in enumerate(CYC):
            im = Image.new("L", (CW, CH))
            ImageDraw.Draw(im).text((CW / 2, CH - 1.5), ch, font=font, fill=255, anchor="ms")
            m[wi, ci] = np.asarray(im, np.float32) / 255
    bold = m[1]
    fat = bold.copy()
    fat[..., 1:] = np.maximum(fat[..., 1:], bold[..., :-1])
    weights = np.stack([m[0] * 0.85, bold, np.clip(0.28 + 0.8 * fat, 0, 1)])  # bright cells get a solid core
    atlas = np.zeros((2, 3, NG, CH, CW), np.float32)
    for par in range(2):
        scan = np.where((np.arange(CH) + par) % 2 == 1, 0.68, 1.0)[:, None]  # CH is odd: phase flips per row
        atlas[par] = weights * scan
    return np.round(atlas * 255).astype(np.uint8).reshape(-1, CH, CW)


# inside the packaged exe, bundled files live in sys._MEIPASS
ICON_PNG = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets", "icon.png")


def make_icon(size=256):
    """App icon: assets/icon.png (rendered by tools/make_icon.py); if it's missing, a drawn stand-in:
    black shadow, violet photon ring, a tilted golden disk crossing in front."""
    if os.path.exists(ICON_PNG):
        return Image.open(ICON_PNG).convert("RGBA").resize((size, size), Image.LANCZOS)
    s = size * 4  # draw big, downsample for smooth edges
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    c = s / 2
    d.ellipse([c - s * 0.48, c - s * 0.48, c + s * 0.48, c + s * 0.48], fill=(8, 4, 18, 255))
    d.ellipse([c - s * 0.36, c - s * 0.36, c + s * 0.36, c + s * 0.36], outline=(255, 170, 60, 255), width=int(s * 0.07))
    d.ellipse([c - s * 0.27, c - s * 0.27, c + s * 0.27, c + s * 0.27], outline=(170, 110, 255, 255), width=int(s * 0.025))
    d.ellipse([c - s * 0.25, c - s * 0.25, c + s * 0.25, c + s * 0.25], fill=(0, 0, 0, 255))
    d.ellipse([c - s * 0.47, c - s * 0.07, c + s * 0.47, c + s * 0.07], outline=(255, 215, 130, 255), width=int(s * 0.045))
    return im.resize((size, size), Image.LANCZOS)


def heat_lut():
    st = [0, .15, .35, .55, .72, .86, 1.0]
    c = np.array([[.05, 0, 0], [.4, .02, 0], [.9, .16, .02], [1, .42, .06],
                  [1, .68, .22], [1, .88, .6], [1, 1, .96]])
    x = np.linspace(0, 1, 256)
    return np.stack([np.interp(x, st, c[:, k]) for k in range(3)], 1).astype(np.float32)


def periodic_noise(rng, h, w, TH, TW):
    n = rng.random((h, w)).astype(np.float32)
    im = Image.fromarray(np.concatenate([n, n, n], 1)).resize((TW * 3, TH), Image.BICUBIC)
    return np.asarray(im)[:, TW:2 * TW]


def build_sky(rng):
    TH, TW = SKY_H, SKY_W
    th = (np.arange(TH) + 0.5) / TH * np.pi
    ph = (np.arange(TW) + 0.5) / TW * 2 * np.pi
    dx = np.sin(th)[:, None] * np.cos(ph)
    dy = np.cos(th)[:, None] * np.ones_like(ph)
    dz = np.sin(th)[:, None] * np.sin(ph)

    def fbm(octaves=6):
        f = sum(periodic_noise(rng, 4 * 2 ** o, 8 * 2 ** o, TH, TW) * 0.55 ** o for o in range(octaves))
        return (f - f.min()) / (f.max() - f.min())

    f1, f2, f3, dust = fbm(), fbm(), fbm(), fbm(5)
    nrm = np.array([0.35, 0.9, 0.25]) / np.linalg.norm([0.35, 0.9, 0.25])
    band = np.exp(-((dx * nrm[0] + dy * nrm[1] + dz * nrm[2]) / 0.4) ** 2)
    neb = (band * 0.9 + 0.1) * np.clip(f1 - 0.3, 0, None) ** 1.5 * 2.2
    neb *= 1 - 0.75 * sstep(0.45, 0.7, dust) * band          # dark dust lanes along the band
    tint = (np.array([0.5, 0.14, 0.9]) * (1 - f2[..., None]) + np.array([0.3, 0.22, 1.0]) * f2[..., None])
    tint = tint * (1 - f3[..., None] * 0.5) + np.array([0.85, 0.2, 0.55]) * f3[..., None] * 0.5  # magenta wisps
    sky = (neb[..., None] * tint * 0.5).astype(np.float32)

    # stars: thousands of faint ones crowding the galactic band, a few bright ones with halos and spikes
    m = 60000
    cz, pa = 1 - 2 * rng.random(m), rng.random(m) * 2 * np.pi   # uniform on the sphere
    sz = np.sqrt(1 - cz * cz)
    bd = np.exp(-((sz * np.cos(pa) * nrm[0] + cz * nrm[1] + sz * np.sin(pa) * nrm[2]) / 0.3) ** 2)
    keep = np.nonzero(rng.random(m) < 0.1 + 0.9 * bd)[0][:11000]
    n = len(keep)
    y = np.clip((np.arccos(cz[keep]) / np.pi * TH).astype(int), 0, TH - 1)
    x = (pa[keep] / (2 * np.pi) * TW).astype(int) % TW
    mag = 0.1 + 3.6 * rng.random(n) ** 11
    tints = np.array([[0.62, 0.78, 1.4], [0.82, 0.9, 1.2], [1, 1, 1], [1.12, 1.04, 0.82],
                      [1.25, 0.92, 0.58], [1.35, 0.68, 0.45]], np.float32)  # O/B blue ... M red
    c = tints[rng.choice(6, n, p=[0.1, 0.2, 0.25, 0.2, 0.16, 0.09])] * mag[:, None]
    S = np.zeros_like(sky)

    def put(dy, dx, w, sel=slice(None)):
        np.add.at(S, (np.clip(y[sel] + dy, 0, TH - 1), (x[sel] + dx) % TW), c[sel] * w)
    put(0, 0, 1.0)
    mid = mag > 0.45
    for oy, ox in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        put(oy, ox, 0.3, mid)
    big = mag > 1.0                                         # soft halo
    for oy, ox in ((1, 1), (1, -1), (-1, 1), (-1, -1), (0, 2), (0, -2), (2, 0), (-2, 0)):
        put(oy, ox, 0.12, big)
    for i in np.nonzero(mag > 1.4)[0]:                      # diffraction spikes, longer on brighter stars
        for k in range(2, 3 + int(mag[i] * 2.2)):
            w = 0.55 / k ** 1.15
            for dy, dx in ((0, k), (0, -k), (k, 0), (-k, 0)):
                S[min(max(y[i] + dy, 0), TH - 1), (x[i] + dx) % TW] += c[i] * w
    sky += S
    twinkle = np.clip(S.max(2) / (sky.max(2) + 1e-6), 0, 1)  # stars scintillate, nebula doesn't
    return np.concatenate([sky, twinkle[..., None]], 2).astype(np.float32)


def build_disk_tex(rng):
    """Two textures: fine wavy filaments, and large clumps that rotate at a different rate."""
    R = np.linspace(0, 1, NR)[:, None]
    P = np.linspace(0, 2 * np.pi, NP, endpoint=False)[None, :]
    F = np.zeros((NR, NP))
    for _ in range(64):  # thin wavy filaments: high radial, low (integer) azimuthal frequency
        F += rng.uniform(.3, 1) * np.sin(rng.uniform(25, 170) * R + rng.integers(0, 6) * P + rng.uniform(0, 6.3)
                                         + rng.uniform(.3, 1.6) * np.sin(rng.integers(1, 5) * P + rng.uniform(0, 6.3)))
    G = np.zeros((NR, NP))
    for _ in range(12):
        G += np.sin(rng.uniform(2, 14) * R + rng.integers(1, 10) * P + rng.uniform(0, 6.3))
    F = (F - F.min()) / (F.max() - F.min())
    G = (G - G.min()) / (G.max() - G.min())
    return (0.12 + 1.7 * F ** 2.5).astype(np.float32), (0.45 + 0.85 * G ** 1.3).astype(np.float32)


def build_lens_table():
    """Integrate the Schwarzschild photon orbit u(phi) = 1/r (Binet: u'' = -u + 1.5u^2, rs = 1) once for
    every impact parameter. Spherical symmetry means any camera angle reuses this one table."""
    q = np.linspace(-1, 1, NQ)  # rows cluster near the critical impact parameter (photon ring)
    b = np.maximum(np.where(q >= 0, B_CRIT + q ** 3 * (CAM_DIST - B_CRIT), B_CRIT * (1 + q ** 3)), 1e-4)
    u0 = 1 / CAM_DIST
    u = np.full(NQ, u0)
    w = np.sqrt(np.maximum(1 / b ** 2 - u0 * u0 * (1 - u0), 0))  # du/dphi > 0: heading inward
    nst = int(PHI_TAB / PHI_STEP) + 2
    U = np.zeros((NQ, nst), np.float32)
    Wt = np.zeros((NQ, nst), np.float32)
    phi_inf = np.full(NQ, np.nan)  # direction angle at infinity; NaN = captured
    esc = np.zeros(NQ, bool)
    cap = np.zeros(NQ, bool)
    h = PHI_STEP

    def f(x):
        return -x + 1.5 * x * x

    for j in range(int(PHI_ESC / h)):
        if j < nst:
            U[:, j], Wt[:, j] = u, w
        elif (esc | cap).all():
            break
        k1u, k1w = w, f(u)
        k2u, k2w = w + 0.5 * h * k1w, f(u + 0.5 * h * k1u)
        k3u, k3w = w + 0.5 * h * k2w, f(u + 0.5 * h * k2u)
        k4u, k4w = w + h * k3w, f(u + h * k3u)
        un = u + h / 6 * (k1u + 2 * k2u + 2 * k3u + k4u)
        wn = w + h / 6 * (k1w + 2 * k2w + 2 * k3w + k4w)
        new = ~esc & ~cap & (un <= 0)
        phi_inf[new] = (j + u[new] / (u[new] - un[new])) * h
        esc |= new
        cap |= ~esc & (un >= 1)
        u = np.where(esc, 0.0, np.where(cap, 1.0, un))
        w = np.where(esc | cap, 0.0, wn)
    return U, Wt, phi_inf


def sky_coords(dirs):
    th = np.clip((np.arccos(np.clip(dirs[:, 1], -1, 1)) / np.pi * SKY_H).astype(np.int32), 0, SKY_H - 1)
    ph = (np.arctan2(dirs[:, 2], dirs[:, 0]) % (2 * np.pi)) / (2 * np.pi) * SKY_W
    return th, ph.astype(np.float32)


class Scene:
    def __init__(self, cols, rows):
        rng = np.random.default_rng(7)
        self.rng = np.random.default_rng()
        self.atlas = build_atlas()
        self.heat = heat_lut()
        self.sky = build_sky(rng)
        self.dtex, self.dtex2 = build_disk_tex(rng)
        self.U, self.Wt, self.phi_inf = build_lens_table()
        self.spots = dict(r=np.array([3.6, 4.4, 5.7, 7.6, 9.8]), ph=rng.uniform(0, 2 * np.pi, 5),
                          a=np.array([1.8, 1.3, 1.1, 0.9, 0.7]))
        N = 2600  # swarm
        u = rng.normal(size=(N, 3)); u /= np.linalg.norm(u, axis=1, keepdims=True)
        self.sw = dict(u=u.astype(np.float32), tv=T_SWARM + SW_SPREAD * np.arange(N) / N,
                       side=rng.choice([-1.0, 1.0], N), jit=rng.normal(0, 0.012, (N, 2)))
        N = 1600  # supernova debris, biased toward the camera (+z)
        dd = rng.normal(size=(N, 3)); dd[:, 2] = np.abs(dd[:, 2]) * 1.4
        dd /= np.linalg.norm(dd, axis=1, keepdims=True)
        kinds = np.array([[1.6, 1.7, 2.0], [0.7, 1.0, 2.0], [2.0, 1.3, 0.5], [2.0, 0.7, 0.2]], np.float32)
        self.deb = dict(d=dd, v=rng.uniform(0.6, 4.0, N), col=kinds[rng.integers(0, 4, N)])
        N = 2200  # debris spiralling into the new disk (world units, disk plane)
        self.tun = dict(a=rng.uniform(0, 2 * np.pi, 1400), R=rng.uniform(0.3, 2.2, 1400),  # warp streaks
                        z0=rng.uniform(0, 8, 1400), v=rng.uniform(5, 11, 1400))
        self.inf = dict(r0=rng.uniform(6, 20, N), a0=rng.uniform(0, 2 * np.pi, N),
                        h0=rng.choice([-1.0, 1.0], N) * rng.uniform(0.4, 3.0, N),
                        ts=T_INFALL + rng.uniform(0, 2.0, N), life=rng.uniform(1.3, 2.0, N))
        self.yaw, self.pitch, self.fov = YAW0, PITCH0, VFOV0
        self.t_out = None
        self.resize(cols, rows)

    # ---------------------------------------------------------------- setup: grid, lens (fov), view (angles)
    def resize(self, cols, rows):
        self.cols, self.rows, self.n = cols, rows, cols * rows
        self.W, self.H = cols * CW, rows * CH
        j, i = np.meshgrid(np.arange(cols), np.arange(rows))
        self.X = (((j + 0.5) * CW - self.W / 2) / (self.H / 2)).ravel().astype(np.float32)
        self.Y = ((self.H / 2 - (i + 0.5) * CH) / (self.H / 2)).ravel().astype(np.float32)
        self.rho = np.hypot(self.X, self.Y)
        self.ang = ((np.arctan2(self.X, self.Y) / (2 * np.pi)) % 1.0).astype(np.float32)  # 0 at top, clockwise
        self.cidx = ((j + 3 * i) % NG + (i % 2) * 3 * NG).ravel()
        aspect = self.W / self.H
        self.vig = np.clip(1.08 - 0.3 * ((self.X / aspect) ** 2 + self.Y ** 2), 0.45, 1).astype(np.float32)

        font = load_font(BOLD_FONTS, int(self.H * 0.12))
        x0 = (self.W - font.getlength(PHRASE)) / 2
        asc, _ = font.getmetrics()
        y0 = self.H / 2 + asc * 0.3

        def to_grid(draw_fn):
            im = Image.new("L", (self.W, self.H))
            draw_fn(ImageDraw.Draw(im))
            return np.asarray(im.resize((cols, rows), Image.BOX), np.float32).ravel() / 255

        self.text, self.cursor = [], []
        for k in range(NCH + 1):
            self.text.append(to_grid(lambda dr: dr.text((x0, y0), PHRASE[:k], font=font, fill=255, anchor="ls")))
            cx = x0 + font.getlength(PHRASE[:k]) + 3
            self.cursor.append(to_grid(lambda dr: dr.rectangle(
                [cx, y0 - asc * 0.72, cx + font.getlength("n") * 0.75, y0 + 2], fill=255)))
        cf = load_font(BOLD_FONTS, int(self.H * 0.15))  # end-card title, kept at 2x grid resolution
        im = Image.new("L", (self.W, self.H))
        ImageDraw.Draw(im).text((self.W / 2, self.H / 2), PHRASE, font=cf, fill=255, anchor="mm")
        self.card = np.asarray(im.resize((cols * 2, rows * 2), Image.BOX), np.float32) / 255
        pts = np.nonzero(self.text[-1] > 0.4)[0]
        self.sw_org = np.stack([self.X[pts], self.Y[pts]], 1)
        self._lens_setup()
        self.reset()

    def _lens_setup(self):
        """Per-pixel quantities that depend on the grid and zoom but not on the camera angle."""
        tf = math.tan(self.fov / 2)
        dc = np.stack([self.X * tf, self.Y * tf, np.ones(self.n, np.float32)], 1).astype(np.float64)
        dc /= np.linalg.norm(dc, axis=1, keepdims=True)
        self.dcam = dc.astype(np.float32)
        rad = np.hypot(dc[:, 0], dc[:, 1])
        self.e2c = np.where(rad[:, None] > 1e-9, dc[:, :2] / np.maximum(rad, 1e-9)[:, None], [1.0, 0.0]).astype(np.float32)
        b = CAM_DIST * rad / math.sqrt(1 - 1 / CAM_DIST)  # sin(angle to hole) = rad; static-observer correction
        self.b = b.astype(np.float32)
        q = np.where(b >= B_CRIT, np.cbrt((b - B_CRIT) / (CAM_DIST - B_CRIT)), np.cbrt((b - B_CRIT) / B_CRIT))
        fq = np.clip((np.clip(q, -1, 1) + 1) / 2 * (NQ - 1), 0, NQ - 1.001)
        qi = fq.astype(np.int64)
        qw = fq - qi
        pinf = self.phi_inf[qi] * (1 - qw) + self.phi_inf[qi + 1] * qw
        self.qrow = np.round(fq).astype(np.int64)  # nearest row: rows are already dense near the ring
        self.absorbed = np.isnan(pinf).astype(np.float32)
        pinf = np.nan_to_num(pinf)
        self.cpinf, self.spinf = np.cos(pinf).astype(np.float32)[:, None], np.sin(pinf).astype(np.float32)[:, None]
        self.ring = (np.exp(-((self.b - B_CRIT * 1.01) / 0.07) ** 2)
                     + 0.2 * np.exp(-((self.b - B_CRIT) / 0.45) ** 2) * (self.b > B_CRIT)).astype(np.float32)
        self.haze = (np.exp(-((self.b - B_CRIT * 1.25) / 1.6) ** 2) * (self.b > B_CRIT)).astype(np.float32)
        self._view_setup()

    def _lookup(self, phi):
        fp = np.clip(phi / PHI_STEP, 0, self.U.shape[1] - 1.001)
        j0 = fp.astype(np.int64)
        wp = (fp - j0).astype(np.float32)
        i = self.qrow

        def lin(T):
            return T[i, j0] * (1 - wp) + T[i, j0 + 1] * wp
        return lin(self.U), lin(self.Wt)

    def _view_setup(self):
        """Everything that depends on the camera angle: sky directions, disk hits, Doppler, jets."""
        cy_, sy_, cp, sp = math.cos(self.yaw), math.sin(self.yaw), math.cos(self.pitch), math.sin(self.pitch)
        e1 = np.array([cp * sy_, sp, -cp * cy_], np.float32)           # hole -> camera
        fwd, right = -e1, np.array([cy_, 0.0, sy_], np.float32)
        up = np.cross(fwd, right).astype(np.float32)
        self.cam = (CAM_DIST * e1, fwd, right, up)
        dc, e2c = self.dcam, self.e2c
        dw = dc[:, :1] * right + dc[:, 1:2] * up + dc[:, 2:3] * fwd   # unlensed ray directions (world)
        e2 = e2c[:, :1] * right + e2c[:, 1:2] * up                  # in-orbit-plane axis, perpendicular to e1
        esc = np.where(self.absorbed[:, None] > 0, dw, self.cpinf * e1 + self.spinf * e2)
        self.d_u, self.d_l = dw, esc
        self.sky_u, self.sky_l = sky_coords(dw), sky_coords(esc)

        # the orbit P(phi) = r (cos phi e1 + sin phi e2) crosses the disk plane y = 0 every pi radians
        phi0 = (np.arctan2(-e1[1], e2[:, 1]) % np.pi).astype(np.float32)
        self.layers = []
        for k in range(3):
            ph = phi0 + k * np.pi
            u, w = self._lookup(ph)
            r = 1 / np.maximum(u, 1e-6)
            sel = np.nonzero((r >= R_IN) & (r <= R_OUT) & (ph < PHI_TAB - 2 * PHI_STEP))[0]
            c, s = np.cos(ph[sel])[:, None], np.sin(ph[sel])[:, None]
            rh = c * e1 + s * e2[sel]
            P = rh * r[sel, None]
            vdir = -w[sel, None] * rh + u[sel, None] * (-s * e1 + c * e2[sel])
            vdir /= np.linalg.norm(vdir, axis=1, keepdims=True) + 1e-12
            rr = r[sel]
            x = R_IN / rr
            beta = np.minimum(0.6, np.sqrt(0.5 / (rr - 1)))
            bdir = np.stack([P[:, 2], np.zeros_like(rr), -P[:, 0]], 1) / rr[:, None]  # rotation sense
            g = np.sqrt(1 - beta ** 2) / (1 + np.sum(bdir * vdir, 1) * beta)        # photon dir = -vdir
            ge = 1 + 0.6 * (g - 1)
            slab = np.clip(1 / np.maximum(np.abs(vdir[:, 1]), 1e-3), 1, 12) ** 0.45  # grazing rays see more disk
            fade = sstep(R_IN, R_IN + 0.35, rr) * (1 - sstep(R_OUT - 5, R_OUT, rr))
            dop = DISK_GAIN * ge ** 2.5 * slab * (1.0, 0.85, 0.6)[k]
            self.layers.append(dict(
                idx=sel, r=rr.astype(np.float32), phi=np.arctan2(P[:, 2], P[:, 0]).astype(np.float32),
                om=(OMEGA_K * rr ** -1.5).astype(np.float32),
                ridx=np.clip(np.log(rr / R_IN) / math.log(R_OUT / R_IN) * NR, 0, NR - 1).astype(np.int32),
                dop=(dop * fade).astype(np.float32), base=(dop * fade * x ** 1.5).astype(np.float32),
                temp=np.clip((0.28 + 0.66 * x ** 0.75) * ge ** 1.3, 0, 0.999).astype(np.float32),
                abase=(0.9 * fade * np.clip(slab / 2, 0.5, 1.3)).astype(np.float32)))

        # jets along the spin axis: closest approach of each pixel ray to the y axis
        C = CAM_DIST * e1
        dy, dC = dw[:, 1], dw @ C
        den = np.maximum(1 - dy * dy, 1e-4)
        ts = (dy * C[1] - dC) / den                     # ray parameter at closest approach
        ya = (C[1] - dy * dC) / den                     # signed height on the axis there
        sa = np.abs(ya)
        Px, Pz = C[0] + ts * dw[:, 0], C[2] + ts * dw[:, 2]
        r2 = Px ** 2 + Pz ** 2
        wj = 0.3 + 0.1 * sa                             # the jet widens into a cone
        L = (sstep(1.0, 2.6, sa) * np.exp(-sa / 16) * wj * 1.77 * np.minimum(1 / np.sqrt(den), 2.5) * (ts > 0)
             * (1 + 0.55 * np.sign(ya) * e1[1]))        # beaming: the jet heading toward the camera is brighter
        front = ts < -dC                                # in front of the hole: drawn over the disk
        L = np.where(front, L, L * (1 - self.absorbed))
        env = np.exp(-r2 / (1.4 * wj) ** 2)
        sel = np.nonzero(env * L > 1e-3)[0]             # only rays that pass near a jet get per-frame work
        f32 = np.float32
        self.jd = dict(idx=sel, front=front[sel], sa=sa[sel].astype(f32), wj=wj[sel].astype(f32),
                       d=(Px * right[0] + Pz * right[2])[sel].astype(f32),  # signed offset across the jet
                       core=np.exp(-r2[sel] / (0.32 * wj[sel]) ** 2).astype(f32),
                       env=env[sel].astype(f32), L=L[sel].astype(f32))

    def set_view(self, yaw, pitch, fov):
        if abs(fov - self.fov) > 1e-6:
            self.yaw, self.pitch, self.fov = yaw, pitch, fov
            self._lens_setup()
        elif abs(yaw - self.yaw) > 1e-6 or abs(pitch - self.pitch) > 1e-6:
            self.yaw, self.pitch = yaw, pitch
            self._view_setup()

    def project(self, P):
        C, fwd, right, up = self.cam
        rel = P - C
        z = rel @ fwd
        tf = math.tan(self.fov / 2) * np.maximum(z, 1e-3)
        return (rel @ right) / tf, (rel @ up) / tf, z

    def reset(self):
        self.acc = np.zeros((self.n, 3), np.float32)
        self.snap = None
        self.t_out = None
        self.trail = TRAIL
        self.last_t = None

    # ---------------------------------------------------------------- helpers
    def splat(self, hdr, X, Y, col):
        j = np.floor((X * (self.H / 2) + self.W / 2) / CW).astype(np.int64)
        i = np.floor((self.H / 2 - Y * (self.H / 2)) / CH).astype(np.int64)
        ok = (j >= 0) & (j < self.cols) & (i >= 0) & (i < self.rows)
        flat = ((i[ok] * self.cols + j[ok]) * 3)[:, None] + np.arange(3)
        col = np.broadcast_to(col, (len(X), 3))[ok]
        hdr += np.bincount(flat.ravel(), weights=col.ravel(), minlength=3 * self.n).reshape(-1, 3).astype(np.float32)

    def sky_lookup(self, th, ph, t):
        x = ph + t * SKY_SPIN
        x0 = np.floor(x)
        f = (x - x0)[:, None]
        x0 = x0.astype(np.int64) % SKY_W
        a, b = self.sky[th, x0], self.sky[th, (x0 + 1) % SKY_W]
        tw = 1 + 0.55 * a[:, 3] * np.sin(t * 6.0 + x0 * 2.39 + th * 1.13)  # twinkle: phase fixed per texel
        return (a[:, :3] * (1 - f) + b[:, :3] * f) * tw[:, None]

    def shock(self, hdr, R, w, amp, col):
        if amp > 0.01:
            hdr += (np.exp(-((self.rho - R) / w) ** 2) * amp)[:, None] * col

    # ---------------------------------------------------------------- intro pieces
    def _swarm(self, hdr, t):
        s = self.sw
        org = self.sw_org[np.arange(len(s["u"])) % len(self.sw_org)] + s["jit"]
        vis = t >= s["tv"]
        pr = sstep(0, SW_FLY, t - s["tv"])
        th = 0.9 * (t - T_SWARM)
        ux, uy, uz = s["u"].T
        x = ux * math.cos(th) + uz * math.sin(th)
        z = -ux * math.sin(th) + uz * math.cos(th)
        R0 = 0.36 * (1 + 0.05 * math.sin(t * 9))
        dx, dy = R0 * x - org[:, 0], R0 * uy - org[:, 1]
        sw = np.sin(np.pi * pr) * 0.4 * s["side"]
        X = org[:, 0] + dx * pr - dy * sw
        Y = org[:, 1] + dy * pr + dx * sw
        front = 0.5 + 0.5 * z
        b = (0.35 + 0.9 * front * pr + 0.5 * (1 - pr)) * (1 - sstep(T_STAR + 0.2, T_STAR + 1.2, t))
        col = (TEXT_COL * (1 - pr[:, None]) * 0.6 + GOLD * pr[:, None]) * b[:, None]
        self.splat(hdr, X[vis], Y[vis], col[vis])

    def _star(self, hdr, t):
        a = sstep(T_STAR, T_STAR + 1.0, t)
        p = float(np.clip((t - T_COL) / (T_COL_END - T_COL), 0, 1))
        Rs = 0.36 * (1 + 0.045 * math.sin(2 * math.pi * 1.4 * t) + 0.02 * math.sin(2 * math.pi * 3.7 * t)) * (1 - p * p)
        if Rs < 0.004:
            return np.zeros(self.n, bool)
        X, Y = self.X, self.Y
        d = self.rho / Rs
        inside = d < 1
        mu = np.sqrt(np.clip(1 - d * d, 0, 1))
        boil = (np.sin(X * 23 / Rs * 0.36 + mu * 9 + t * 3.1) * np.sin(Y * 19 / Rs * 0.36 - X * 7 + t * 2.3)
                + 0.6 * np.sin((X + Y) * 37 + mu * 14 - t * 5.2) + 0.4 * np.sin(X * 51 - Y * 29 + t * 7.7))
        boil = 0.5 + 0.25 * boil
        I = (0.35 + 0.65 * mu) * (0.6 + 0.6 * boil) * inside * (2.4 + 4 * p)
        temp = np.clip(0.72 + 0.25 * mu * boil + 0.3 * p, 0, 0.999)
        col = self.heat[(temp * 255).astype(np.int32)] * I[:, None]
        col = col * (1 - p * p) + np.array([0.8, 0.95, 1.4], np.float32) * I[:, None] * p * p
        corona = np.exp(-np.clip(d - 1, 0, None) * 5) * (~inside) * 0.45 * (1 + 2 * p)
        hdr += a * (col + corona[:, None] * np.array([1.4, 0.8, 0.3], np.float32))
        return inside

    @staticmethod
    def vortex_xy(r, a, h):
        """Whirlpool plane seen from VORTEX_EL above it, with perspective: (X, Y, depth offset, scale)."""
        xp, zp = r * np.cos(a), r * np.sin(a)
        ce, se = math.cos(VORTEX_EL), math.sin(VORTEX_EL)
        Z3 = -h * se + zp * ce
        k = VORTEX_D / np.maximum(VORTEX_D + Z3, 0.3)
        return xp * k, (h * ce + zp * se) * k, Z3, k

    def splat_sized(self, hdr, X, Y, col, scale):
        """Splat, and widen particles that are close to the camera."""
        self.splat(hdr, X, Y, col)
        big = scale > 1.5
        if big.any():
            dx = CW / (self.H / 2)
            self.splat(hdr, X[big] + dx, Y[big], col[big] * 0.6)
            self.splat(hdr, X[big] - dx, Y[big], col[big] * 0.35)

    def _collapse(self, hdr, t):
        if self.snap is None:  # every glyph on screen at the moment of collapse becomes a particle
            rng = np.random.default_rng(11)  # fixed seed: every render worker picks the same particles
            sk = self.sky_lookup(*self.sky_u, T_COL)
            sel = np.nonzero((sk.max(1) > 0.06) & (self.rho > 0.38))[0]
            if len(sel) > 6000:
                sel = rng.choice(sel, 6000, replace=False)
            X, Y = self.X[sel], self.Y[sel]
            self.snap = dict(X0=X, Y0=Y, r0=np.hypot(X, Y), a0=np.arctan2(Y, X), col=sk[sel],
                             h0=rng.normal(0, 0.15, len(sel)), dl=rng.uniform(0, 0.3, len(sel)))
        s = self.snap
        p = (t - T_COL) / (T_COL_END - T_COL)
        Rs = 0.36 * (1 - p * p)
        hot = np.array([1.5, 1.15, 0.8], np.float32)
        acc = []
        for k, wgt in enumerate((1.0, 0.55, 0.3, 0.15)):  # current position plus 3 earlier ones = motion streak
            q = np.clip((p - 0.022 * k - s["dl"]) / (1 - s["dl"]), 0, 1) ** 1.8
            r = s["r0"] * (1 - q) ** 1.3
            a = s["a0"] + 2.2 * q + 1.6 * q / (0.12 + r)          # whips round faster as it nears the core
            h = s["h0"] * (1 - q) - 0.12 * q * q / (0.15 + r)     # sinks into a funnel
            Xv, Yv, Z3, sc = self.vortex_xy(r, a, h)
            bl = sstep(0, 0.4, q)                                 # leave the sky position, join the vortex
            X = s["X0"] * (1 - bl) + Xv * bl
            Y = s["Y0"] * (1 - bl) + Yv * bl
            sc = 1 + (sc - 1) * bl
            vis = (r > 0.01) & ~((Z3 * bl > 0) & (np.hypot(X, Y) < Rs * 0.95))  # passes behind the star
            col = (s["col"] * (1 - q[:, None]) + hot * q[:, None] * 0.8) * ((1 + 3 * q) * sc ** 1.5 * wgt)[:, None]
            acc.append((X[vis], Y[vis], col[vis], sc[vis]))
        self.splat_sized(hdr, *(np.concatenate(z) for z in zip(*acc)))

    def _supernova(self, hdr, tau):
        rho = self.rho
        flash = 2.5 * math.exp(-tau / 0.08) + 0.35 * math.exp(-tau / 0.4)
        hdr += flash * np.array([1.0, 0.97, 1.05], np.float32)
        hdr += (np.exp(-rho ** 2 / (0.02 + 0.3 * tau)) * 8 * math.exp(-tau / 0.35))[:, None] * np.array([1, 0.95, 1.2], np.float32)
        for delay, col, spd in ((0.0, BLUE_RING, 1.3), (0.22, GOLD_RING, 1.0)):
            tt = tau - delay
            if tt > 0:
                self.shock(hdr, 0.04 + 2.8 * (1 - math.exp(-tt * spd)), 0.025 + 0.06 * tt, 3.5 * math.exp(-tt / 0.9), col)
        dbr = self.deb
        pos = dbr["d"] * (dbr["v"] * tau)[:, None]
        depth = 3.0 - pos[:, 2]
        ok = depth > 0.12
        bright = (0.35 / np.maximum(depth, 0.12) ** 1.2) * math.exp(-tau / 1.6)
        col = dbr["col"] * bright[:, None]
        self.splat(hdr, (pos[:, 0] * 1.1 / depth)[ok], (pos[:, 1] * 1.1 / depth)[ok], col[ok])

    def _infall(self, hdr, t):
        f = self.inf
        rs = B_CRIT / (CAM_DIST * math.tan(self.fov / 2))
        acc = []
        for k, wgt in enumerate((1.0, 0.55, 0.3, 0.15)):  # current position plus 3 earlier ones = motion streak
            s = (t - 0.045 * k - f["ts"]) / f["life"]
            vis = (s > 0) & (s < 1)
            s = s[vis]
            r = R_IN + (f["r0"][vis] - R_IN) * (1 - s) ** 1.6
            a = f["a0"][vis] - 2.2 * s * (1 + 8 / r)
            y = f["h0"][vis] * (1 - s) ** 2.2                       # rains down from above/below onto the disk
            X, Y, z = self.project(np.stack([r * np.cos(a), y, r * np.sin(a)], 1))
            ok = (z > 0.5) & ~((z > CAM_DIST) & (np.hypot(X, Y) < rs))   # hidden behind the shadow
            sc = CAM_DIST / np.maximum(z, 0.5)
            temp = np.clip(0.35 + 0.6 * s, 0, 0.99)
            col = self.heat[(temp * 255).astype(np.int32)] * ((0.6 + 1.8 * s) * (1 - s) ** 0.3 * sc ** 1.3 * wgt)[:, None]
            acc.append((X[ok], Y[ok], col[ok], sc[ok]))
        self.splat_sized(hdr, *(np.concatenate(z) for z in zip(*acc)))

    # ---------------------------------------------------------------- main scene
    def _disk(self, B, td, front):
        sp = self.spots
        for k in (2, 1, 0):  # farthest image first, nearest composited over it
            L = self.layers[k]
            if not len(L["idx"]):
                continue
            rot = L["phi"] + L["om"] * td                    # co-rotating azimuth
            pidx = (rot * (NP / (2 * np.pi))).astype(np.int64) & (NP - 1)
            pidx2 = ((rot - L["om"] * td * 0.45 + 0.12 * td) * (NP / (2 * np.pi))).astype(np.int64) & (NP - 1)
            pat = self.dtex[L["ridx"], pidx] * self.dtex2[L["ridx"], pidx2]
            hot = np.zeros_like(pat)
            for r0, p0, a0 in zip(sp["r"], sp["ph"], sp["a"]):  # orbiting hot spots, lensed like the disk
                dr = L["r"] - r0
                near = np.abs(dr) < 1.2
                if near.any():
                    dp = (rot[near] - p0 + np.pi) % (2 * np.pi) - np.pi
                    hot[near] += a0 * np.exp(-(dr[near] / 0.35) ** 2 - (dp / 0.28) ** 2)
            I = L["base"] * pat + L["dop"] * hot * 0.5
            a = np.clip((pat + hot) * L["abase"], 0, 0.95)
            fl = 0.0
            if front is not None:
                ign = np.clip(front - L["r"], 0, 1)
                fl = np.exp(-((L["r"] - front) / 0.6) ** 2) * 2.0
                I = I * ign
                a = np.clip(a * ign + fl * 0.5, 0, 0.95)
            temp = np.clip(L["temp"] * (0.75 + 0.3 * pat) + hot * 0.25 + fl * 0.3, 0, 0.999)
            col = self.heat[(temp * 255).astype(np.int32)] * (I + fl)[:, None]
            i = L["idx"]
            B[i] = col + (1 - a)[:, None] * B[i]

    def _main(self, hdr, t, td):
        sky_a = sstep(T_SN + 0.3, T_OPEN + 0.8, t)
        if t >= T_OPEN + OPEN_DUR:
            sk = self.sky_lookup(*self.sky_l, t)
            shadow = self.absorbed
        else:  # shadow opens from the centre: lensing spreads outward over impact parameter
            Ropen = sstep(T_OPEN, T_OPEN + OPEN_DUR, t) * 18
            s = np.clip((Ropen - self.b) / 1.5, 0, 1)
            if Ropen > 0:
                d = self.d_u * (1 - s[:, None]) + self.d_l * s[:, None]
                d /= np.linalg.norm(d, axis=1, keepdims=True) + 1e-9
                sk = self.sky_lookup(*sky_coords(d), t)
            else:
                sk = self.sky_lookup(*self.sky_u, t)
            shadow = self.absorbed * s
        B = sk * (sky_a * (1 - shadow))[:, None]

        ja = float(sstep(T_JET, T_JET + 1.0, t))
        J = None
        if ja > 0:
            J = self._jets(td, ja)
            back = ~self.jd["front"]
            B[self.jd["idx"][back]] += J[back]

        rp = sstep(T_RING, T_RING + RING_DUR, t)
        if rp > 0:
            reveal = np.clip((rp * 1.02 - self.ang) * 30, 0, 1)
            head = np.exp(-((self.ang - rp) * 35) ** 2) * 3 * (rp < 1)
            shimmer = 1 + 0.12 * math.sin(t * 2.3)
            B += (self.ring * (reveal * shimmer + head) * RING_GAIN)[:, None] * VIOLET

        if t >= T_IGN:
            ip = float(sstep(T_IGN, T_IGN + IGN_DUR, t))
            front = None if ip >= 1 else R_IN - 0.5 + (R_OUT + 3 - R_IN) * ip ** 1.3
            B += (self.haze * 0.35 * ip)[:, None] * HAZE       # warm lensed glow hugging the shadow
            self._disk(B, td, front)
        if J is not None:
            fr = self.jd["front"]
            B[self.jd["idx"][fr]] += J[fr]
        hdr += B

    def _jets(self, td, ja):
        """Relativistic jets: a hot spine, a double helix of strands twisting up a widening sheath,
        and bright knots travelling outward."""
        j = self.jd
        sa, wj, d = j["sa"], j["wj"], j["d"]
        ph = 1.5 * sa - 7.0 * td                          # helix phase: the twist climbs the jet
        strands = np.zeros_like(sa)
        for off in (0.0, math.pi):
            a = ph + off
            strands += np.exp(-((d - 0.55 * wj * np.cos(a)) / (0.17 * wj)) ** 2) * (0.35 + 0.65 * np.sin(a) ** 2 * (np.sin(a) > 0))  # near side brighter
        knot = ((1 + np.cos(1.1 * sa - 6.5 * td)) * 0.5) ** 8
        tint = sstep(3, 18, sa)[:, None]                  # hot blue-white at the base, violet far out
        sheath_col = JET_COL * (1 - tint) + np.array([0.55, 0.3, 1.2], np.float32) * tint
        g = (j["L"] * (0.45 * JET_GAIN * ja * (1 + 0.06 * math.sin(td * 13))) * (1 + 1.6 * knot))[:, None]
        J = g * (j["core"][:, None] * JET_CORE * 0.7 + strands[:, None] * JET_COL * 1.4
                 + j["env"][:, None] * sheath_col * 0.22)
        return J + J * J * 0.12                           # bright parts burn toward white

    # ---------------------------------------------------------------- outro
    def start_outro(self, t):
        self.t_out = t
        self.view_out = (self.yaw, self.pitch, self.fov)

    def outro_done(self, t):
        return self.t_out is not None and t - self.t_out >= O_END

    def _outro(self, t):
        u = t - self.t_out
        hdr = np.zeros((self.n, 3), np.float32)
        shake = 0.0
        self.trail = TRAIL
        if u < O_IMPLODE:  # dive: rise over the disk, spin faster and faster, fall until the shadow fills the screen
            p = float(sstep(0, O_IMPLODE, u))
            y0, p0, f0 = self.view_out
            self.set_view(y0 + 1.3 * u ** 2.2, p0 + (0.5 - p0) * float(sstep(0, 1.6, u)),
                          f0 * (math.radians(4) / f0) ** (p ** 1.4))
            self.trail = TRAIL + 0.2 * p                         # longer streaks as it speeds up
            self._main(hdr, max(t, T_MAIN), t + 5 * u ** 3)
            hdr *= 1 + 0.6 * p
            ramp = float(sstep(0.7, 1.9, u))
            if ramp > 0:  # glyphs rushing past the camera: the jump to warp as you fall in
                tn = self.tun
                z = (tn["z0"] - tn["v"] * u) % 8 + 0.15
                a = tn["a"] + 1.2 * u
                sc = 1 / z
                col = np.array([0.7, 0.9, 1.6], np.float32) * (ramp * np.minimum(sc, 3) * 1.8)[:, None]
                self.splat_sized(hdr, tn["R"] * np.cos(a) * sc, tn["R"] * np.sin(a) * sc, col, sc * 2)
            shake = 5 * p * p
        elif u < O_IMPLODE + 0.35:  # implosion: a pinpoint flash, then nothing
            v = u - O_IMPLODE
            hdr += (np.exp(-self.rho ** 2 / 0.004) * 12 * math.exp(-v / 0.08))[:, None] * np.array([1, 0.95, 1.3], np.float32)
            hdr += 1.2 * math.exp(-v / 0.05)
            shake = 16 * math.exp(-v / 0.12)
        elif u < O_CARD:
            self.acc *= 0.5 ** (self.dt * 30)
            self.set_view(*self.view_out)  # the end card's stars use the pre-dive sky
        else:
            shake = self._endcard(hdr, u - O_CARD, t)
        return hdr, shake

    def sample(self, img, bx, by):
        """Bilinear sample of a screen-covering image (any resolution, 1 or 3 channels) at normalized coords."""
        h, w = img.shape[:2]
        fx = (bx * (self.H / 2) + self.W / 2) / self.W * w - 0.5
        fy = (self.H / 2 - by * (self.H / 2)) / self.H * h - 0.5
        x0, y0 = np.floor(fx), np.floor(fy)
        wx, wy = fx - x0, fy - y0
        ok = (x0 >= 0) & (x0 < w - 1) & (y0 >= 0) & (y0 < h - 1)
        x0 = np.clip(x0, 0, w - 2).astype(np.int64)
        y0 = np.clip(y0, 0, h - 2).astype(np.int64)
        if img.ndim == 3:
            wx, wy, ok = wx[:, None], wy[:, None], ok[:, None]
        return ((img[y0, x0] * (1 - wx) + img[y0, x0 + 1] * wx) * (1 - wy)
                + (img[y0 + 1, x0] * (1 - wx) + img[y0 + 1, x0 + 1] * wx) * wy) * ok

    def _endcard(self, hdr, v, t):
        """'event horizon' scans in, a black hole grows inside it and lenses the words into an Einstein
        ring (point-mass lens: source = image * (1 - E^2/r^2)), then swallows everything to one cursor."""
        X, Y = self.X, self.Y
        if v < C_SWALLOW:
            rv = float(sstep(0, C_REVEAL, v))
            E = 0.55 * float(sstep(C_REVEAL, C_LENS, v))           # Einstein radius
            c = float(sstep(C_LENS, C_SWALLOW, v))
            s = max((1 - c) ** 1.5, 1e-3)
            x, y = X / s, Y / s                                     # swallow: whole lensed scene shrinks + spins
            if c > 0:
                tw = 5 * c * c / (0.3 + np.hypot(x, y))
                ct, st = np.cos(tw), np.sin(tw)
                x, y = x * ct - y * st, x * st + y * ct
            r2 = x * x + y * y + 1e-6
            rr = np.sqrt(r2)
            k = E * E / r2
            bx, by = x * (1 - k), y * (1 - k)
            mu = np.clip(1 / np.abs(1 - k * k + 1e-4), 1, 8)        # magnification: brightest on the ring
            outside = (rr > 0.42 * E).astype(np.float32)            # the shadow
            sweep = 1 - 2.4 * rv                                    # scan line, top to bottom
            T = self.sample(self.card, bx, by) * outside * (by > sweep)
            f = np.clip((bx + 1.2) / 2.4, 0, 1)[:, None]            # cyan-white -> violet across the word
            base = np.array([0.75, 1.05, 1.1], np.float32) * (1 - f) + np.array([0.9, 0.55, 1.5], np.float32) * f
            m = np.clip((mu - 1) / 4, 0, 1)[:, None]
            shimmer = 1 + 0.6 * np.exp(-((bx - (v * 1.1 - 1.6)) / 0.12) ** 2)
            hdr += (base * (1 - m) + WHITE_GOLD * m) * (T * np.sqrt(mu) * shimmer * 1.9)[:, None]
            sky = self.sky_lookup(*self.sky_u, t).reshape(self.rows, self.cols, 3)
            hdr += self.sample(sky, bx, by) * (outside * 0.6 * float(sstep(0.3, 1.2, v)))[:, None]
            if rv < 1:
                hdr += (np.exp(-((Y - sweep) / 0.03) ** 2) * 0.5)[:, None] * np.array([0.5, 0.9, 1.3], np.float32)
            if E > 0.02:
                hdr += (np.exp(-((rr - E) / 0.03) ** 2) * 0.45)[:, None] * VIOLET
                hdr += (np.exp(-((rr - 0.42 * E) / 0.018) ** 2) * 1.6)[:, None] * WHITE_GOLD
            hdr *= 1 + 2 * c
            return 6 * (1 - rv) + 4 * c * c                          # glitchy RGB split while scanning in
        if v < C_FLASH:  # the singularity: one point of light
            w = v - C_SWALLOW
            hdr += (np.exp(-self.rho ** 2 / 0.003) * 10 * math.exp(-w / 0.07))[:, None] * np.array([1, 0.95, 1.3], np.float32)
            hdr += 0.6 * math.exp(-w / 0.04)
            return 12 * math.exp(-w / 0.1)
        fade = 1 - float(sstep(C_CURSOR, C_CURSOR + 0.3, v))  # what's left: a blinking cursor
        if ((v - C_FLASH) * 2.2) % 1 < 0.55:
            hdr += (((np.abs(X) < 0.05) & (np.abs(Y) < 0.1)) * fade * 1.6)[:, None] * TEXT_COL
        return 0.0

    # ---------------------------------------------------------------- frame
    def render(self, t):
        # trails decay by elapsed time, so they look the same however often this scene renders
        self.dt = 1 / 30 if self.last_t is None else min(max(t - self.last_t, 0.0), 0.5)
        self.last_t = t
        if self.t_out is not None:
            return self.compose(*self._outro(t))
        hdr = np.zeros((self.n, 3), np.float32)
        shake = 0.0
        if t < T_SWARM + 0.8:
            k = int(np.clip((t - T_TYPE0) / T_CHAR + 1, 0, NCH))
            hdr += self.text[k][:, None] * TEXT_COL * (1 - sstep(T_SWARM, T_SWARM + 0.8, t))
            if t < T_SWARM and (t * 2.2) % 1 < 0.55:
                hdr += self.cursor[k][:, None] * TEXT_COL
        if T_SWARM <= t < T_STAR + 1.2:
            self._swarm(hdr, t)
        if T_STAR <= t < T_COL_END:
            inside = self._star(hdr, t)
            if t < T_COL:
                hdr += self.sky_lookup(*self.sky_u, t) * (sstep(T_STAR, T_STAR + 1.6, t) * 0.9 * ~inside)[:, None]
            else:
                self._collapse(hdr, t)
                shake = 3 * ((t - T_COL) / (T_COL_END - T_COL)) ** 2
        if T_COL_END <= t < T_SN:
            self.acc *= 0.5 ** (self.dt * 30)  # the beat of black is really black
        if t >= T_SN:
            tau = t - T_SN
            self._main(hdr, t, t)
            if T_INFALL <= t < T_IGN + 2.5:
                self._infall(hdr, t)
            if tau < 3.5:
                self._supernova(hdr, tau)
                shake = 10 * math.exp(-tau / 0.3)
        return self.compose(hdr, shake)

    def compose(self, hdr, shake):
        rows, cols = self.rows, self.cols
        hdr *= self.vig[:, None]
        np.maximum(hdr, self.acc * self.trail ** (self.dt * 30), out=self.acc)   # motion trails
        ld = 1.0 - np.exp(-self.acc * EXPOSURE)
        lum = ld.max(1)
        gi = (self.cidx + NG * ((lum > 0.3).astype(np.int64) + (lum > 0.62))).reshape(rows, cols)
        # glyph mask image: one atlas glyph per cell, laid out at full pixel resolution
        m = self.atlas[gi].transpose(0, 2, 1, 3).reshape(self.H, self.W)
        ab = 1 + int(min(shake, 24) / 6)                        # chromatic aberration, stronger when shaking
        m3 = np.zeros((self.H, self.W, 3), np.uint8)
        m3[:, ab:, 0] = m[:, :-ab]
        m3[:, :, 1] = m
        m3[:, :-ab, 2] = m[:, ab:]
        col = Image.fromarray((ld * 255).astype(np.uint8).reshape(rows, cols, 3))
        img = ImageChops.multiply(col.resize((self.W, self.H), Image.NEAREST), Image.fromarray(m3))

        bl = np.clip((ld - 0.4) * (255 * BLOOM), 0, 255).astype(np.uint8).reshape(rows, cols, 3)
        small = Image.fromarray(bl)
        bloom = ImageChops.add(small.filter(ImageFilter.GaussianBlur(1.0)), small.filter(ImageFilter.GaussianBlur(3.5)))
        img = ImageChops.screen(img, bloom.resize(img.size, Image.BILINEAR))
        off = (0, 0) if shake < 0.3 else tuple(int(v) for v in self.rng.normal(0, shake, 2))
        return img, off


def worker_main(wid, cols, rows, shm_names, jobs, results):
    """Render process: owns a Scene, renders the frames it is sent into shared-memory slots (BGRX)."""
    shms = [shared_memory.SharedMemory(name=n) for n in shm_names]
    scene = Scene(cols, rows)
    results.put(("ready", wid))
    epoch = None
    while True:
        job = jobs.get()
        if job is None:
            break
        k, slot, t, cols, rows, view, t_out, view_out, ep = job
        if (cols, rows) != (scene.cols, scene.rows):
            scene.resize(cols, rows)
        if ep != epoch:
            scene.reset()
            epoch = ep
        scene.t_out, scene.view_out = t_out, view_out
        if t_out is None:
            scene.set_view(*view)
        img, off = scene.render(t)
        shms[slot].buf[:scene.W * scene.H * 4] = img.tobytes("raw", "BGRX")  # what a Windows DIB wants
        results.put((k, slot, scene.W, scene.H, off))
    for s in shms:
        s.close()


class FramePool:
    """WORKERS render processes sharing one job queue, and 2 x WORKERS shared-memory frame slots."""

    def __init__(self, n, cols, rows, max_bytes):
        import ctypes
        ctx = mp.get_context("spawn")
        self.n = n
        self.shms = [shared_memory.SharedMemory(create=True, size=max_bytes) for _ in range(2 * n)]
        self.addr = [ctypes.addressof(ctypes.c_char.from_buffer(s.buf)) for s in self.shms]  # for GDI blits
        self.results = ctx.Queue()
        self.jobs = ctx.Queue()
        names = [s.name for s in self.shms]
        self.procs = [ctx.Process(target=worker_main, args=(w, cols, rows, names, self.jobs, self.results),
                                  daemon=True) for w in range(n)]
        for p in self.procs:
            p.start()

    def wait_ready(self, timeout=120):
        for _ in range(self.n):
            self.results.get(timeout=timeout)

    def submit(self, job):
        self.jobs.put(job)

    def poll(self):
        out = []
        while True:
            try:
                out.append(self.results.get_nowait())
            except queue.Empty:
                return out

    def image(self, slot, W, H):
        return Image.frombuffer("RGB", (W, H), self.shms[slot].buf, "raw", "BGRX", 0, 1)

    def close(self):
        for _ in self.procs:
            self.jobs.put(None)
        for p in self.procs:
            p.join(timeout=2)
            if p.is_alive():
                p.terminate()
        for s in self.shms:
            s.close()
            s.unlink()


class Gdi:
    """Windows: draw frames straight from shared memory onto the window (Tk's photo paste is ~10x slower),
    and wait for vsync with DwmFlush so every frame is on screen for the same number of refreshes."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as wt
        self.c = ctypes
        self.u32, self.g32, self.dwm = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.dwmapi
        self.u32.GetDC.restype = wt.HDC
        self.u32.GetDC.argtypes = [wt.HWND]
        self.u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        self.g32.GetDeviceCaps.argtypes = [wt.HDC, ctypes.c_int]
        self.g32.SetStretchBltMode.argtypes = [wt.HDC, ctypes.c_int]
        self.g32.PatBlt.argtypes = [wt.HDC] + [ctypes.c_int] * 4 + [wt.DWORD]
        self.g32.StretchDIBits.argtypes = ([wt.HDC] + [ctypes.c_int] * 8
                                           + [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.DWORD])

        class BIH(ctypes.Structure):
            _fields_ = [(n, t) for n, t in (("size", wt.DWORD), ("w", wt.LONG), ("h", wt.LONG), ("planes", wt.WORD),
                                            ("bits", wt.WORD), ("comp", wt.DWORD), ("img", wt.DWORD), ("xp", wt.LONG),
                                            ("yp", wt.LONG), ("used", wt.DWORD), ("imp", wt.DWORD))]
        self.bih = BIH(ctypes.sizeof(BIH), 0, 0, 1, 32, 0, 0, 0, 0, 0, 0)
        dc = self.u32.GetDC(None)
        self.refresh = self.g32.GetDeviceCaps(dc, 116) or 60  # VREFRESH
        self.u32.ReleaseDC(None, dc)
        if self.refresh <= 1:
            self.refresh = 60

    def vsync(self):
        return self.dwm.DwmFlush() == 0

    def blit(self, hwnd, addr, W, H, s, x, y, cw, ch):
        self.bih.w, self.bih.h = W, -H  # top-down rows
        dc = self.u32.GetDC(hwnd)
        self.g32.SetStretchBltMode(dc, 3)  # nearest: crisp glyphs when scaled up
        self.g32.StretchDIBits(dc, x, y, W * s, H * s, 0, 0, W, H, addr, self.c.byref(self.bih), 0, 0x00CC0020)
        for r in ((0, 0, cw, y), (0, y + H * s, cw, ch - y - H * s), (0, y, x, H * s), (x + W * s, y, cw - x - W * s, H * s)):
            if r[2] > 0 and r[3] > 0:
                self.g32.PatBlt(dc, *r, 0x42)  # black margins (and where the shake moved the frame from)
        self.u32.ReleaseDC(hwnd, dc)


class App:
    TITLE = (("Black Hole" if getattr(sys, "frozen", False) else "blackhole.py")
             + "   drag to turn - wheel to zoom - F fullscreen - R replay - Esc close")

    def __init__(self):
        import threading
        import tkinter as tk
        sys.setswitchinterval(0.001)  # the frame thread must get the GIL back quickly
        self.gdi = None
        if sys.platform == "win32":
            import ctypes
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("blackhole.ascii")  # taskbar shows our icon, not Python's
                ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp 1:1 glyph pixels
                ctypes.windll.winmm.timeBeginPeriod(1)
                self.gdi = Gdi()
            except (AttributeError, OSError):
                pass
        refresh = self.gdi.refresh if self.gdi else 60
        self.div = max(1, round(refresh / FPS))     # 240 Hz -> every 2nd refresh = 120 fps
        self.tick_dt = self.div / refresh if self.gdi else 1 / FPS
        self.root = r = tk.Tk()
        r.title(self.TITLE)
        from PIL import ImageTk
        self.icons = [ImageTk.PhotoImage(make_icon(n)) for n in (256, 48, 32, 16)]
        r.iconphoto(True, *self.icons)
        r.geometry(f"{WIN_W}x{WIN_H}")
        r.configure(bg="black")
        self.canvas = cv = tk.Canvas(r, bg="black", highlightthickness=0, width=WIN_W, height=WIN_H)
        cv.pack(fill="both", expand=True)
        r.update()  # show the (black) window while the render workers start up
        self.hwnd = cv.winfo_id()
        self.max_cols = max(r.winfo_screenwidth(), WIN_W) // CW
        self.max_rows = max(r.winfo_screenheight(), WIN_H) // CH
        self.grid, self.scale, self.client = (WIN_W // CW, WIN_H // CH), 1, (WIN_W, WIN_H)
        self.pool = FramePool(WORKERS, *self.grid, self.max_cols * CW * self.max_rows * CH * 4)
        self.pool.wait_ready()
        self.photo = self.item = None
        self.free = list(range(2 * WORKERS))  # shared-memory slots not holding a frame
        self.inflight = 0
        self.ready = {}                       # frame (= tick) number -> (slot, W, H, shake offset)
        self.k = self.shown = 0
        self.lat = 5                          # ticks from dispatch to display; adapts to render time
        self.late = self.age = self.ticks = 0
        self.skipped = set()
        self.epoch, self.t_out, self.view_out = 0, None, None
        self.pending = None
        self.frames, self.fps_t, self.last = 0, time.perf_counter(), time.perf_counter()
        self.view = [YAW0, PITCH0, VFOV0]
        self.vel = [0.0, 0.0]          # yaw/pitch angular velocity: mouse speed while dragging, inertia after
        self.drag = None
        self.homing = False

        for key in ("<f>", "<F>", "<F11>"):
            r.bind(key, lambda e: r.attributes("-fullscreen", not r.attributes("-fullscreen")))
        r.bind("<Escape>", lambda e: r.attributes("-fullscreen", False) if r.attributes("-fullscreen") else self.close())
        r.protocol("WM_DELETE_WINDOW", self.close)
        for key in ("<r>", "<R>"):
            r.bind(key, lambda e: self.restart(0.0))
        r.bind("<space>", lambda e: self.restart(T_MAIN))
        for key in ("<c>", "<C>"):
            r.bind(key, lambda e: self.home())
        r.bind("<Left>", lambda e: self.nudge(0.8, 0))
        r.bind("<Right>", lambda e: self.nudge(-0.8, 0))
        r.bind("<Up>", lambda e: self.nudge(0, 0.5))
        r.bind("<Down>", lambda e: self.nudge(0, -0.5))
        for key in ("<plus>", "<equal>", "<KP_Add>"):
            r.bind(key, lambda e: self.zoom(0.9))
        for key in ("<minus>", "<KP_Subtract>"):
            r.bind(key, lambda e: self.zoom(1 / 0.9))
        cv.bind("<ButtonPress-1>", self.on_press)
        cv.bind("<B1-Motion>", self.on_drag)
        cv.bind("<ButtonRelease-1>", self.on_release)
        cv.bind("<Double-Button-1>", lambda e: self.home())
        cv.bind("<MouseWheel>", lambda e: self.zoom(0.92 ** (e.delta / 120)))
        cv.bind("<Button-4>", lambda e: self.zoom(0.92))
        cv.bind("<Button-5>", lambda e: self.zoom(1 / 0.92))
        cv.bind("<Configure>", self.on_resize)
        self.restart(0.0)
        self.running = True
        self.next_tick = time.perf_counter()
        if self.gdi:
            self.thread = threading.Thread(target=self.frame_thread, daemon=True)
            self.thread.start()
        self.loop()

    # ---- input
    def on_press(self, e):
        self.drag = (e.x, e.y, time.perf_counter())
        self.vel = [0.0, 0.0]
        self.homing = False

    def on_drag(self, e):
        if not self.drag:
            return
        x0, y0, t0 = self.drag
        now = time.perf_counter()
        dyaw, dpitch = -(e.x - x0) * 0.006, (e.y - y0) * 0.006
        self.view[0] += dyaw
        self.view[1] = float(np.clip(self.view[1] + dpitch, -PITCH_MAX, PITCH_MAX))
        dt = max(now - t0, 1e-3)
        a = 1 - math.exp(-dt / 0.03)  # time-based smoothing, so 1000 Hz mice don't make it jittery
        self.vel = [self.vel[0] + (dyaw / dt - self.vel[0]) * a, self.vel[1] + (dpitch / dt - self.vel[1]) * a]
        self.drag = (e.x, e.y, now)

    def on_release(self, e):
        if self.drag and time.perf_counter() - self.drag[2] > 0.08:
            self.vel = [0.0, 0.0]  # held still before letting go: no fling
        self.drag = None

    def nudge(self, vyaw, vpitch):
        self.homing = False
        self.vel = [self.vel[0] + vyaw, self.vel[1] + vpitch]

    def zoom(self, f):
        self.homing = False
        self.view[2] = float(np.clip(self.view[2] * f, FOV_MIN, FOV_MAX))

    def home(self):
        self.homing = True
        self.vel = [0.0, 0.0]
        self.view[0] = (self.view[0] + math.pi) % (2 * math.pi) - math.pi  # take the short way back

    def restart(self, at):
        self.t0 = time.perf_counter() - at
        self.epoch += 1  # workers reset their scenes when they see a new epoch
        self.t_out = None

    def close(self):
        if self.t_out is None:
            self.view_out = tuple(self.view)
            self.t_out = time.perf_counter() - self.t0 + self.lat * self.tick_dt  # display time, like frames
        else:
            self.quit()  # closing again skips the outro

    def quit(self):
        self.running = False
        if self.gdi:
            self.thread.join(1.0)
        self.root.destroy()

    def on_resize(self, e):
        self.client = (e.width, e.height)
        s = max(1, round(min(e.width / WIN_W, e.height / WIN_H))) if self.gdi else 1  # big windows: bigger glyphs
        cols = min(max(64, e.width // (CW * s)), self.max_cols)
        rows = min(max(32, e.height // (CH * s)), self.max_rows)
        if (cols, rows, s) == (*self.grid, self.scale):
            return
        if self.pending:
            self.root.after_cancel(self.pending)
        self.pending = self.root.after(150, lambda: self.rebuild(cols, rows, s))

    def rebuild(self, cols, rows, s):
        self.pending = None
        self.grid, self.scale = (cols, rows), s  # workers re-layout when their next job has the new size

    # ---- camera (Tk thread)
    def step_view(self, dt):
        if self.t_out is not None:
            return  # the outro flies the camera itself
        v = self.view
        if self.homing:
            k = 1 - math.exp(-dt * 5)
            for i, target in enumerate((YAW0, PITCH0, VFOV0)):
                v[i] += (target - v[i]) * k
            self.homing = abs(v[0] - YAW0) + abs(v[1] - PITCH0) + abs(v[2] - VFOV0) > 1e-4
        elif not self.drag:
            v[0] += self.vel[0] * dt
            v[1] += self.vel[1] * dt
            damp = math.exp(-dt * 1.6)
            self.vel = [self.vel[0] * damp, self.vel[1] * damp]
            if abs(self.vel[0]) + abs(self.vel[1]) < 1e-3:
                self.vel = [0.0, 0.0]
        v[1] = float(np.clip(v[1], -PITCH_MAX, PITCH_MAX))

    def predicted_view(self, now):
        """Where the camera will be when this frame reaches the screen, so dragging doesn't feel behind."""
        y, p, f = self.view
        vy, vp = self.vel
        if self.homing or (self.drag and now - self.drag[2] > 0.05):  # mouse held still
            vy = vp = 0.0
        h = 0.85 * self.lat * self.tick_dt
        return y + vy * h, float(np.clip(p + vp * h, -PITCH_MAX, PITCH_MAX)), f

    # ---- frames: one tick per displayed frame (frame thread on Windows, Tk timer elsewhere)
    def tick(self, now):
        for k, slot, W, H, off in self.pool.poll():
            self.inflight -= 1
            self.age = max(self.age, self.k - k)
            if k <= self.shown:  # arrived after its turn: drop it
                self.free.append(slot)
                continue
            self.ready[k] = (slot, W, H, off)
        target = self.k - self.lat  # the frame dispatched lat ticks ago is due now
        if target > self.shown:
            if target not in self.ready and target not in self.skipped:
                self.late += 1
            due = [k for k in self.ready if k <= target]
            if due:
                for k in due:  # all but the newest were never shown in time
                    if k != max(due):
                        self.free.append(self.ready.pop(k)[0])
                self.present(*self.ready.pop(max(due)))
            self.shown = target
            self.skipped = {k for k in self.skipped if k > target}
        self.ticks += 1
        if self.late >= 3 or self.ticks >= 240:  # every 2 s: fit lat to how long renders really take
            if self.late >= 2:
                self.lat = min(self.lat + 1, 14)
            elif self.late == 0 and self.age <= self.lat - 2:
                self.lat = max(self.lat - 1, 2)
            self.late = self.age = self.ticks = 0
        if self.inflight < WORKERS and self.free:
            t = now - self.t0 + self.lat * self.tick_dt  # scene time at the moment it will be on screen
            self.pool.submit((self.k, self.free.pop(), t, *self.grid, self.predicted_view(now),
                              self.t_out, self.view_out, self.epoch))
            self.inflight += 1
        else:
            self.skipped.add(self.k)  # every worker busy: no frame for this tick (not a lateness)
        self.k += 1

    def present(self, slot, W, H, off):
        s = self.scale
        dx, dy = int(off[0] * s), int(off[1] * s)
        if self.gdi:
            cw, ch = self.client
            self.gdi.blit(self.hwnd, self.pool.addr[slot], W, H, s, (cw - W * s) // 2 + dx, (ch - H * s) // 2 + dy, cw, ch)
        else:
            from PIL import ImageTk
            if self.photo is None or (self.photo.width(), self.photo.height()) != (W, H):
                self.photo = ImageTk.PhotoImage("RGB", (W, H))
                if self.item is None:
                    self.item = self.canvas.create_image(0, 0)
                self.canvas.itemconfigure(self.item, image=self.photo)
            img = self.pool.image(slot, W, H)
            self.photo.paste(img)
            del img
            self.canvas.coords(self.item, self.client[0] / 2 + dx, self.client[1] / 2 + dy)
        self.free.append(slot)
        self.frames += 1

    def frame_thread(self):
        n = 0
        while self.running:
            if self.gdi.vsync():
                n += 1
                if n % self.div:
                    continue
            else:  # no compositor (remote desktop...): plain timer
                self.next_tick = max(self.next_tick + self.tick_dt, time.perf_counter() - self.tick_dt)
                time.sleep(max(0.0, self.next_tick - time.perf_counter()))
            if self.running:
                self.tick(time.perf_counter())

    def loop(self):  # Tk thread: camera, title, end of the outro (and ticks when there's no frame thread)
        now = time.perf_counter()
        if self.t_out is not None and now - self.t0 >= self.t_out + O_END:
            self.quit()
            return
        self.step_view(min(now - self.last, 0.1))
        self.last = now
        if not self.gdi and now >= self.next_tick:
            self.next_tick = max(self.next_tick + self.tick_dt, now - self.tick_dt)
            self.tick(now)
        if now - self.fps_t > 1:
            self.root.title(f"{self.TITLE}   {self.frames / (now - self.fps_t):.0f} fps")
            self.frames, self.fps_t = 0, now
        self.root.after(1 if not self.gdi else 2, self.loop)

    def run(self):
        try:
            self.root.mainloop()
        finally:
            self.running = False
            self.pool.close()


def bench(outdir=None):
    """Headless self-check: intro, a turning camera, and the outro at 30 fps steps; times and sanity checks."""
    if outdir:
        os.makedirs(outdir, exist_ok=True)
    t0 = time.perf_counter()
    sc = Scene(WIN_W // CW, WIN_H // CH)
    print(f"grid {sc.cols}x{sc.rows}, setup incl. lensing table {time.perf_counter() - t0:.2f}s")

    s = time.perf_counter()
    for k in range(20):
        sc.set_view(YAW0 + 0.05 * k, PITCH0 + 0.03 * k, VFOV0)
    print(f"camera turn (view update) {(time.perf_counter() - s) / 20 * 1000:.1f} ms")
    sc.set_view(YAW0, PITCH0, VFOV0)

    shots = [0.8, 2.0, 3.6, 4.8, 5.2, 5.5, 6.0, 6.5, 7.5, 8.0, 9.0, 12.0, 20.0]
    times = []

    def frame(t, name=None):
        s = time.perf_counter()
        img, _ = sc.render(t)
        times.append(time.perf_counter() - s)
        assert img.size == (sc.W, sc.H)
        if outdir and name:
            img.save(f"{outdir}/{name}.png")
        return np.asarray(img).astype(float)

    fps = 30  # sequential checks step at 30 fps; the pool test below measures real throughput
    for f in range(int(21 * fps)):
        t = f / fps
        a = frame(t, next((f"t{x:05.2f}" for x in shots if abs(t - x) < 0.5 / fps), None))
        if abs(t - (T_SN - 0.05)) < 0.5 / fps:
            assert a.mean() < 3, "beat of black before the supernova is not black"
        if abs(t - 20.0) < 0.5 / fps:
            assert a[sc.H // 2 - 50, sc.W // 2].sum() < 30, "shadow (above the disk band) should be black"
            assert a.mean() > 8, "main scene too dark"
    for name, yaw, pitch, fov in (("view_above", 0.6, math.radians(28), VFOV0), ("view_top", 0.0, math.radians(80), VFOV0),
                                  ("view_below", -0.4, math.radians(-15), VFOV0), ("view_zoom", 0.3, math.radians(9), math.radians(18))):
        sc.set_view(yaw, pitch, fov)
        for k in range(8):
            a = frame(21 + k / fps, name if k == 7 else None)
        assert a.mean() > 5, f"{name} too dark"
    sc.set_view(YAW0, PITCH0, VFOV0)
    t_close = 30.0
    for k in range(5):
        frame(t_close - 0.2 + k * 0.05)
    sc.start_outro(t_close)
    oshots = {0.9: "o_dive1", 1.6: "o_dive2", 2.2: "o_warp", 3.25: "o_scan", 4.0: "o_lens1", 4.7: "o_lens2",
              5.25: "o_ring", 5.65: "o_swallow", 6.6: "o_cursor"}
    f = 0
    while not sc.outro_done(t_close + f / fps):
        u = f / fps
        a = frame(t_close + u, next((n for x, n in oshots.items() if abs(u - x) < 0.5 / fps), None))
        if abs(u - 2.85) < 0.5 / fps:
            assert a.mean() < 3, "outro black beat not black"
        f += 1
    assert a.mean() < 3, "outro should end on black"
    ms = np.array(times) * 1000
    print(f"render ms: mean {ms.mean():.1f}  p95 {np.percentile(ms, 95):.1f}  max {ms.max():.1f}; outro {f / fps:.1f}s")

    # throughput of the render pool, as fast as it goes (the app paces it to FPS)
    cols, rows = sc.cols, sc.rows
    pool = FramePool(WORKERS, cols, rows, sc.W * sc.H * 4)
    try:
        pool.wait_ready()
        for label, t_base, t_out, turn in (("main", 16.0, None, 0), ("main, camera turning", 16.0, None, 1),
                                           ("outro dive", 31.0, 30.0, 0)):
            k = done = inflight = 0
            lat = []
            sent, s = {}, time.perf_counter()
            while time.perf_counter() - s < 2.0:
                while inflight < WORKERS:
                    view = (YAW0 + turn * 0.01 * k, PITCH0, VFOV0)
                    pool.submit((k, k % (2 * WORKERS), t_base + k / FPS, cols, rows, view, t_out,
                                 view if t_out else None, 10 + turn + (t_out or 0)))
                    sent[k], k, inflight = time.perf_counter(), k + 1, inflight + 1
                for r in pool.poll():
                    lat.append(time.perf_counter() - sent.pop(r[0]))
                    inflight, done = inflight - 1, done + 1
                time.sleep(0.0005)
            rate = done / (time.perf_counter() - s)
            while inflight:  # drain, so the next phase's frame numbers start clean
                inflight -= len(pool.poll())
                time.sleep(0.001)
            print(f"pool ({WORKERS} workers) {label}: {rate:.0f} fps max, render latency "
                  f"median {np.median(lat) * 1000:.0f} ms, p95 {np.percentile(lat, 95) * 1000:.0f} ms")
            if t_out is None:
                img = pool.image(0, sc.W, sc.H)
                assert np.asarray(img).mean() > 5, "pool frame (BGRX in shared memory) should show the scene"
                del img  # it borrows the shared memory, which can't close while it's alive
    finally:
        pool.close()


if __name__ == "__main__":
    mp.freeze_support()  # packaged exe: let the render workers start as workers, not as new copies of the app
    if "--bench" in sys.argv:
        i = sys.argv.index("--bench")
        bench(sys.argv[i + 1] if len(sys.argv) > i + 1 else None)
    else:
        App().run()
