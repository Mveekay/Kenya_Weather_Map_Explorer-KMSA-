#!/usr/bin/env python3
"""Plot maps from the 'day1' weather text file.

File format (no header, 5 whitespace-separated columns, one grid point per row):
    lon  lat  rainfall  tmin  tmax
Rows run west->east along each latitude, then step north.
Column meanings for 3-5 are inferred (see caveats): rainfall (mm/day),
daily minimum and maximum temperature (deg C).

Usage:  python3 plot_day1.py day1.txt [output_dir]
"""
import sys, os
import numpy as np
import matplotlib
matplotlib.use("Agg")            # draw to files, no window needed
import matplotlib.pyplot as plt

try:                              # cartopy is optional (gives coastlines/borders)
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    HAVE_CARTOPY = True
except ImportError:
    HAVE_CARTOPY = False

infile = sys.argv[1] if len(sys.argv) > 1 else "day1.txt"
outdir = sys.argv[2] if len(sys.argv) > 2 else "."
os.makedirs(outdir, exist_ok=True)

# ---- 1. read the table ------------------------------------------------
data = np.loadtxt(infile)                       # shape (n_points, 5)
lon, lat = data[:, 0], data[:, 1]

# ---- 2. turn the flat list into a 2-D grid (lat rows x lon columns) ----
lons = np.unique(lon)
lats = np.unique(lat)
ix = np.searchsorted(lons, lon)                 # column index of each point
iy = np.searchsorted(lats, lat)                 # row index of each point

def to_grid(values):
    g = np.full((lats.size, lons.size), np.nan) # NaN = no data in the file
    g[iy, ix] = values
    return np.ma.masked_invalid(g)

fields = {   # name: (grid, colorbar label, colormap, levels)
    "rainfall": (to_grid(data[:, 2]), "Rainfall (mm/day, assumed)", "YlGnBu",
                 [0, 0.5, 1, 2, 5, 10, 20, 40, 80, 170]),
    "tmin": (to_grid(data[:, 3]), "Minimum temperature (°C, assumed)", "coolwarm", None),
    "tmax": (to_grid(data[:, 4]), "Maximum temperature (°C, assumed)", "YlOrRd", None),
}
titles = {"rainfall": "Day 1 rainfall", "tmin": "Day 1 minimum temperature",
          "tmax": "Day 1 maximum temperature"}

extent = [lons.min(), lons.max(), lats.min(), lats.max()]

_features_ok = None
def have_features():
    """Coastline files are downloaded on first use; check once that this works
    (needs internet). If not, we still draw the maps, just without coastlines."""
    global _features_ok
    if _features_ok is None:
        try:
            from cartopy.io import shapereader
            for cat, nm in [("physical", "coastline"), ("physical", "ocean"),
                            ("physical", "lakes"), ("cultural", "admin_0_boundary_lines_land")]:
                shapereader.natural_earth("50m", cat, nm)
            _features_ok = True
        except Exception as e:
            print("Coastline data unavailable (no internet?) - drawing without coastlines.")
            _features_ok = False
    return _features_ok

def make_axes(fig, pos=111):
    """Axes with a map projection (cartopy) or a plain lat/lon axes."""
    if HAVE_CARTOPY:
        ax = fig.add_subplot(pos, projection=ccrs.PlateCarree())
        ax.set_extent(extent, crs=ccrs.PlateCarree())
        if have_features():
            ax.add_feature(cfeature.OCEAN.with_scale("50m"), facecolor="#dfe9f2", zorder=0)
            ax.add_feature(cfeature.LAKES.with_scale("50m"), facecolor="#dfe9f2",
                           edgecolor="k", linewidth=0.4, zorder=3)
            ax.add_feature(cfeature.COASTLINE.with_scale("50m"), linewidth=0.8, zorder=3)
            ax.add_feature(cfeature.BORDERS.with_scale("50m"), linestyle="--",
                           linewidth=0.6, zorder=3)
        gl = ax.gridlines(draw_labels=True, linewidth=0.3, color="gray", alpha=0.6)
        gl.top_labels = gl.right_labels = False
        return ax
    ax = fig.add_subplot(pos)
    ax.set_xlim(extent[:2]); ax.set_ylim(extent[2:])
    ax.set_aspect("equal"); ax.set_xlabel("Longitude (°E)"); ax.set_ylabel("Latitude (°N)")
    ax.grid(alpha=0.3)
    return ax

def draw(ax, name, vmin=None, vmax=None):
    grid, label, cmap, levels = fields[name]
    kw = dict(shading="auto", cmap=cmap, zorder=1)
    if HAVE_CARTOPY:
        kw["transform"] = ccrs.PlateCarree()
    if levels:                                   # rainfall: discrete, skewed scale
        norm = matplotlib.colors.BoundaryNorm(levels, plt.get_cmap(cmap).N)
        return ax.pcolormesh(lons, lats, grid, norm=norm, **kw), label
    return ax.pcolormesh(lons, lats, grid, vmin=vmin, vmax=vmax, **kw), label

# ---- 3. one figure per variable ---------------------------------------
for name in fields:
    fig = plt.figure(figsize=(8, 8))
    ax = make_axes(fig)
    mesh, label = draw(ax, name)
    fig.colorbar(mesh, ax=ax, shrink=0.75, pad=0.04, label=label,
                 extend="max" if name == "rainfall" else "neither")
    ax.set_title(f"{titles[name]}\n{lons.min():.1f}–{lons.max():.1f}°E, "
                 f"{lats.min():.1f}–{lats.max():.1f}°N")
    fig.savefig(os.path.join(outdir, f"day1_{name}.png"), dpi=130, bbox_inches="tight")
    plt.close(fig)

# ---- 4. combined 3-panel overview -------------------------------------
fig = plt.figure(figsize=(18, 6.5))
for k, name in enumerate(fields, 1):
    ax = make_axes(fig, 130 + k)
    mesh, label = draw(ax, name)
    fig.colorbar(mesh, ax=ax, orientation="horizontal", shrink=0.9, pad=0.1, label=label)
    ax.set_title(titles[name])
fig.suptitle("Day 1 model output", fontsize=14)
fig.savefig(os.path.join(outdir, "day1_overview.png"), dpi=110, bbox_inches="tight")
print("Saved PNGs to", os.path.abspath(outdir), "| cartopy:", HAVE_CARTOPY)
