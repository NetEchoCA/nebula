#!/usr/bin/env python3
"""Draws nebula's Homepage background (stack/homepage/nebula.jpg): an original, procedurally
generated nebula – soft clouds of violet, magenta and teal with a sparse star field, kept dark
so the dashboard stays readable. Needs numpy and Pillow (only to regenerate the image):

    python3 tools/make-nebula-background.py [--seed N] [--out FILE]
"""
import argparse

import numpy as np
from PIL import Image

W, H = 2560, 1440


def fbm(rng, octaves=7, base=3, persistence=0.55):
    """Fractal noise in 0..1: random grids, smoothly scaled up and summed."""
    out = np.zeros((H, W), np.float32)
    amp, total = 1.0, 0.0
    for o in range(octaves):
        gh, gw = base * 2 ** o, int(base * 2 ** o * W / H)
        grid = Image.fromarray(rng.random((gh + 1, gw + 1)).astype(np.float32), "F")
        out += amp * np.asarray(grid.resize((W, H), Image.BICUBIC), np.float32)
        total += amp
        amp *= persistence
    out /= total
    return (out - out.min()) / (out.max() - out.min())


def gblur(a, sigma):
    """Gaussian blur (separable), for float images."""
    r = int(sigma * 3) + 1
    k = np.exp(-(np.arange(-r, r + 1) ** 2) / (2 * sigma ** 2)).astype(np.float32)
    k /= k.sum()
    a = np.apply_along_axis(lambda m: np.convolve(m, k, mode="same"), 0, a)
    return np.apply_along_axis(lambda m: np.convolve(m, k, mode="same"), 1, a)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default="stack/homepage/nebula.jpg")
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    x, y = xx / W, yy / H

    # cloud density: a soft diagonal band, broken up by noise, with wispy ridges
    warp = fbm(rng, base=2)
    band = np.exp(-(((y - 0.25 - 0.55 * x) + 0.25 * (warp - 0.5)) / 0.32) ** 2)
    n1, n2, n3 = fbm(rng), fbm(rng, base=4), fbm(rng, base=2)
    ridges = 1 - np.abs(2 * fbm(rng, base=5) - 1)
    dens = np.clip(band * (0.55 * n1 + 0.45 * ridges ** 3) * 1.6 - 0.18, 0, 1) ** 1.6

    # colours: violet ↔ magenta, with teal where n3 is high
    violet = np.array([88, 44, 160], np.float32)
    magenta = np.array([176, 56, 140], np.float32)
    teal = np.array([36, 128, 150], np.float32)
    blue = np.array([52, 84, 196], np.float32)
    c = (violet * (1 - n2)[..., None] + magenta * n2[..., None])
    c = c * (1 - n3)[..., None] ** 0.7 + (teal * 0.6 + blue * 0.4) * (n3 ** 2)[..., None]
    sky = np.array([7, 9, 22], np.float32)
    img = sky + c * dens[..., None] * 0.55

    # a faint glow along the band's core
    core = np.exp(-(((y - 0.22 - 0.55 * x) + 0.2 * (warp - 0.5)) / 0.09) ** 2) * n1 ** 2
    img += np.array([120, 90, 170], np.float32) * (core * 0.18)[..., None]

    # stars: many faint, a few brighter with a small glow
    stars = np.zeros((H, W), np.float32)
    n = 2600
    sx, sy = rng.integers(0, W, n), rng.integers(0, H, n)
    stars[sy, sx] = rng.random(n) ** 3 * 0.9 + 0.1
    big = np.zeros((H, W), np.float32)
    m = 45
    big[rng.integers(0, H, m), rng.integers(0, W, m)] = 1.0
    s = gblur(stars, 0.7) * 3.2 + gblur(big, 2.2) * 22
    img += np.clip(s, 0, 1)[..., None] * np.array([215, 220, 255], np.float32) * 0.75

    # vignette, and keep the top (header widgets) a little darker
    v = 1 - 0.55 * (((x - 0.5) * 1.3) ** 2 + ((y - 0.55) * 1.1) ** 2)
    v *= 0.8 + 0.2 * np.clip(y * 2.5, 0, 1)
    img = np.clip(img * v[..., None], 0, 255).astype(np.uint8)

    Image.fromarray(img, "RGB").save(a.out, quality=82, optimize=True, progressive=True)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
