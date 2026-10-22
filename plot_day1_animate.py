#!/usr/bin/env python3
"""Animated maps from the 'dayN' weather text files (lon lat rainfall tmin tmax).

Two modes, chosen automatically:
  * ONE file  -> GIF that fades  rainfall -> Tmin -> Tmax  (title + colorbar update)
  * SEVERAL files (day1.txt day2.txt ...) -> GIF of ONE variable (--var) across the
    days, with the SAME colour scale in every frame and a "Day N" label.

Examples:
  python3 plot_day1_animate.py day1.txt
  python3 plot_day1_animate.py day1.txt day2.txt day3.txt --var tmax --out tmax_days.gif
Files are used in the order given; the Nth file is labelled "Day N".
Column meanings (rainfall mm/day, Tmin/Tmax degC) are inferred, as in plot_day1.py.
"""
import argparse, os, shutil
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import animation, cm, colors
from matplotlib.colorbar import Colorbar

try:                                   # cartopy is optional (coastlines)
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    HAVE_CARTOPY = True
except ImportError:
    HAVE_CARTOPY = False

# name: (data column, title, colorbar label, colormap, fixed levels or None)
VARS = {
    "rainfall": (2, "Rainfall", "Rainfall (mm/day, assumed)", "YlGnBu",
                 [0, 0.5, 1, 2, 5, 10, 20, 40, 80, 170]),
    "tmin": (3, "Minimum temperature", "Minimum temperature (°C, assumed)", "coolwarm", None),
    "tmax": (4, "Maximum temperature", "Maximum temperature (°C, assumed)", "YlOrRd", None),
}

# ---------- reading ----------------------------------------------------
def load(path):
    """Return lons, lats and a dict name -> 2-D grid (NaN where no data)."""
    d = np.loadtxt(path)
    lons, lats = np.unique(d[:, 0]), np.unique(d[:, 1])
    ix, iy = np.searchsorted(lons, d[:, 0]), np.searchsorted(lats, d[:, 1])
    grids = {}
    for name, (col, *_rest) in VARS.items():
        g = np.full((lats.size, lons.size), np.nan)
        g[iy, ix] = d[:, col]
        grids[name] = g
    return lons, lats, grids

def make_norm(name, grids):
    """Colour normalisation; fixed over ALL grids given so frames are comparable."""
    levels, cmap = VARS[name][4], VARS[name][3]
    if levels:
        return colors.BoundaryNorm(levels, plt.get_cmap(cmap).N)
    vals = np.concatenate([g[np.isfinite(g)] for g in grids])
    return colors.Normalize(np.floor(vals.min()), np.ceil(vals.max()))

def to_rgba(grid, name, norm):
    """Grid -> RGBA image array (NaN transparent) so frames can be blended."""
    rgba = plt.get_cmap(VARS[name][3])(norm(np.ma.masked_invalid(grid)))
    rgba[~np.isfinite(grid), 3] = 0
    return rgba

# ---------- map set-up -------------------------------------------------
def have_features():
    try:
        from cartopy.io import shapereader
        for cat, nm in [("physical", "coastline"), ("physical", "ocean"),
                        ("physical", "lakes"), ("cultural", "admin_0_boundary_lines_land")]:
            shapereader.natural_earth("50m", cat, nm)
        return True
    except Exception:
        print("Coastline data unavailable (no internet?) - drawing without coastlines.")
        return False

def make_figure(lons, lats, dpi):
    fig = plt.figure(figsize=(7, 7.6), dpi=dpi)
    ext = [lons.min(), lons.max(), lats.min(), lats.max()]
    pos = [0.12, 0.17, 0.80, 0.70]
    if HAVE_CARTOPY:
        ax = fig.add_axes(pos, projection=ccrs.PlateCarree())
        ax.set_extent(ext, crs=ccrs.PlateCarree())
        if have_features():
            for f, kw in [(cfeature.LAKES, dict(facecolor="none", edgecolor="k", linewidth=0.4)),
                          (cfeature.COASTLINE, dict(linewidth=0.8)),
                          (cfeature.BORDERS, dict(linestyle="--", linewidth=0.6))]:
                ax.add_feature(f.with_scale("50m"), zorder=3, **kw)
        gl = ax.gridlines(draw_labels=True, linewidth=0.3, color="gray", alpha=0.6)
        gl.top_labels = gl.right_labels = False
    else:
        ax = fig.add_axes(pos)
        ax.set_xlim(ext[:2]); ax.set_ylim(ext[2:]); ax.set_aspect("equal")
        ax.set_xlabel("Longitude (°E)"); ax.set_ylabel("Latitude (°N)"); ax.grid(alpha=0.3)
    return fig, ax, ext

def run(files, var, out, fps, hold, fade, dpi, mp4):
    loaded = [load(f) for f in files]
    lons, lats = loaded[0][0], loaded[0][1]
    for f, (lo, la, _) in zip(files, loaded):
        if lo.shape != lons.shape or la.shape != lats.shape or \
           not (np.allclose(lo, lons) and np.allclose(la, lats)):
            raise SystemExit(f"{f}: grid differs from {files[0]}; cannot animate together.")

    # ---- build the list of "slides": (rgba, title, norm, colormap, label, sub-label)
    slides = []
    if len(files) == 1:                                  # variable cycle
        for name in VARS:
            norm = make_norm(name, [loaded[0][2][name]])
            slides.append((to_rgba(loaded[0][2][name], name, norm), name, norm, "Day 1"))
    else:                                                # day series, one variable
        norm = make_norm(var, [g[2][var] for g in loaded])   # fixed scale for ALL days
        for i, (_, _, g) in enumerate(loaded, 1):
            slides.append((to_rgba(g[var], var, norm), var, norm, f"Day {i}"))

    # ---- frames: hold each slide, then cross-fade to the next (no wrap-around jump
    # for the cycle: it fades back to the first slide so the loop is smooth)
    frames = []                                          # (slideA, slideB, t)
    n = len(slides)
    for i in range(n):
        frames += [(i, i, 0.0)] * hold
        if i < n - 1 or len(files) == 1:
            j = (i + 1) % n
            frames += [(i, j, k / (fade + 1)) for k in range(1, fade + 1)]

    fig, ax, ext = make_figure(lons, lats, dpi)
    dx, dy = np.diff(lons).mean() / 2, np.diff(lats).mean() / 2
    kw = dict(origin="lower", extent=[ext[0]-dx, ext[1]+dx, ext[2]-dy, ext[3]+dy],
              interpolation="nearest", zorder=1)
    if HAVE_CARTOPY:
        kw["transform"] = ccrs.PlateCarree()
    im = ax.imshow(slides[0][0], **kw)
    title = ax.set_title("")
    cbar_slot = {}                                       # holds the current colorbar axes

    def draw(k):
        a, b, t = frames[k]
        im.set_data((1 - t) * slides[a][0] + t * slides[b][0])      # blend colours
        s = slides[b] if t >= 0.5 else slides[a]                    # switch text at midpoint
        _, name, norm, day = s
        title.set_text(f"{day}: {VARS[name][1]}")
        if "ax" in cbar_slot:                                        # fresh colorbar axes each
            cbar_slot["ax"].remove()                                 # frame (keeps size fixed)
        cax = cbar_slot["ax"] = fig.add_axes([0.15, 0.07, 0.74, 0.03])
        Colorbar(cax, cm.ScalarMappable(norm, VARS[name][3]), orientation="horizontal",
                 extend="max" if name == "rainfall" else "neither").set_label(VARS[name][2])
        return im, title

    anim = animation.FuncAnimation(fig, draw, frames=len(frames), blit=False)
    anim.save(out, writer=animation.PillowWriter(fps=fps))
    print(f"Saved {out}  ({len(frames)} frames, {os.path.getsize(out)/1e6:.1f} MB)")
    if mp4:
        if shutil.which("ffmpeg"):
            mp = os.path.splitext(out)[0] + ".mp4"
            anim.save(mp, writer=animation.FFMpegWriter(fps=fps))
            print("Saved", mp)
        else:
            print("ffmpeg not found (sudo apt install ffmpeg) - skipping MP4.")
    plt.close(fig)

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+", help="day1.txt [day2.txt ...]")
    p.add_argument("--var", choices=VARS, default="rainfall", help="variable for multi-day mode")
    p.add_argument("--out", default=None, help="output .gif path")
    p.add_argument("--fps", type=int, default=8)
    p.add_argument("--hold", type=int, default=8, help="frames to hold each slide")
    p.add_argument("--fade", type=int, default=6, help="cross-fade frames between slides")
    p.add_argument("--dpi", type=int, default=80, help="lower = smaller file")
    p.add_argument("--mp4", action="store_true", help="also write MP4 (needs ffmpeg)")
    a = p.parse_args()
    out = a.out or ("day1_cycle.gif" if len(a.files) == 1 else f"days_{a.var}.gif")
    run(a.files, a.var, out, a.fps, a.hold, a.fade, a.dpi, a.mp4)
