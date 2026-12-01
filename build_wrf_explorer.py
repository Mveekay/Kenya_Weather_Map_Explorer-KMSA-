#!/usr/bin/env python3
"""
build_wrf_explorer.py
=====================
Builds one self-contained interactive HTML explorer from a WRF CF NetCDF file
(e.g. wrf_20261028T03Z.nc): East Africa domain, Kenya counties & wards, animated
frames, thick international borders.

See PROMPT_WRF_HTML_EXPLORER.md for the design prompt this script follows.

Usage
    python build_wrf_explorer.py --nc wrf_20261028T03Z.nc
    python build_wrf_explorer.py --nc wrf_….nc --out kenya_wrf_explorer.html
    python build_wrf_explorer.py --nc wrf_….nc --hourly --stride 3

Requirements
    pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
GADM / Natural Earth are cached under --cache (network only on first download).
"""
import argparse, base64, io, json, re, sys, time, urllib.request, zipfile, zlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
import cartopy.crs as ccrs
import cartopy.feature as cf
import cartopy.io.shapereader as shpreader
from scipy.ndimage import zoom as ndzoom
from PIL import Image
import shapely
from shapely import STRtree
from shapely.geometry import shape, box, Polygon
from shapely.ops import unary_union

# --------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------
GADM_URL = "https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_KEN_{lvl}.json.zip"

WATER = "#00A0FF"                 # sea and lakes
UPSAMPLE = 8                      # slightly lower than text explorer: WRF grids are denser
RAIN_DPI, TEMP_DPI, NEW_DPI = 280, 240, 200

RAIN_LEVELS = [1, 5, 10, 15, 20, 25, 30, 35, 40, 50, 60, 70, 80, 100]
RAIN_COLORS = ["#40f300", "#36bf06", "#2baf2a", "#1b8f19", "#ccebff", "#b4dbff", "#8ec3e6",
               "#47a6e6", "#2582c1", "#ffc800", "#ffa500", "#ef7000", "#f00000"]
RAIN_OVER = "#570000"

TEMP_LEVELS = [5, 10, 15, 20, 25, 30, 35, 40, 45]
TEMP_COLORS = ["#a000c8", "#4a12cf", "#0973e8", "#00c8c8", "#00d55d",
               "#6be321", "#e6dc32", "#e9a02b", "#e34c31", "#ad005d"]


def ramp(name, n, lo=0.0, hi=1.0):
    """n hex colours sampled from a matplotlib colormap"""
    cm = plt.get_cmap(name)
    return [matplotlib.colors.to_hex(cm(v)) for v in np.linspace(lo, hi, n)]


def _open(levels, cmap, lo=0.0, hi=1.0):
    cols = ramp(cmap, len(levels) + 1, lo, hi)
    return dict(levels=levels, colors=cols[1:-1], under=cols[0], over=cols[-1], legend="open")


# WRF-oriented registry (columns produced by load_wrf_frames)
REGISTRY = [
    dict(key="rain", col="rain", needs=["rain"], name="Precipitation", title="Precipitation Forecast",
         unit="mm", usfx=" mm", here="Precipitation here", ltitle="Precipitation (mm)", ext="max", dec=1,
         levels=RAIN_LEVELS, colors=RAIN_COLORS, under=None, over=RAIN_OVER, legend="edges",
         landmask=False, fill=0.0, clip=(0, None), off=0, scale=10, dpi=RAIN_DPI, ncolors=64, fx="rain"),
    dict(key="tmax", col="tmax", needs=["tmax"], name="Maximum temperature", title="Maximum Temperature Forecast",
         unit="C", usfx="°C", here="Max temperature here", ltitle="Maximum temperature (°C)", ext="max", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="tmin", col="tmin", needs=["tmin"], name="Minimum temperature", title="Minimum Temperature Forecast",
         unit="C", usfx="°C", here="Min temperature here", ltitle="Minimum temperature (°C)", ext="min", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="t2", col="t2", needs=["t2"], name="Temperature (2 m)", title="2 m Air Temperature Forecast",
         unit="C", usfx="°C", here="Temperature here", ltitle="2 m air temperature (°C)", ext="max", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="cloud", col="cloud", needs=["cloud"], name="Cloud cover", title="Cloud Cover Forecast",
         unit="%", usfx="%", here="Cloud cover here", ltitle="Cloud cover (%)", ext="max", dec=0,
         **_open([10, 20, 30, 40, 50, 60, 70, 80, 90], "Blues", 0.0, 1.0),
         landmask=True, fill=None, clip=(0, 100), off=0, scale=100, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="msl", col="msl", needs=["msl"], name="Mean sea level pressure", title="Mean Sea Level Pressure Forecast",
         unit="hPa", usfx=" hPa", here="MSL pressure here", ltitle="Mean sea level pressure (hPa)", ext="max", dec=0,
         **_open([1000, 1005, 1010, 1015, 1020, 1025, 1030, 1035], "viridis"),
         landmask=False, fill=None, clip=None, off=0, scale=50, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="wind", col="wspd", needs=["u10", "v10"], name="Wind speed", title="10 m Wind Speed Forecast",
         unit="m/s", usfx=" m/s", here="Wind speed here", ltitle="Wind speed at 10 m (m/s)", ext="max", dec=1,
         **_open([1, 2, 3, 4, 5, 6, 8, 10, 12, 15], "PuRd", 0.08, 1.0),
         landmask=True, fill=None, clip=(0, None), off=0, scale=100, dpi=NEW_DPI, ncolors=32, fx="", aux="wdir"),
]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# --------------------------------------------------------------------------------------
# 1. Load WRF NetCDF → per-frame flat tables (lon, lat, variables)
# --------------------------------------------------------------------------------------
def _to_celsius(arr):
    a = np.asarray(arr, dtype=np.float64)
    return a - 273.15 if np.nanmedian(a) > 150 else a


def _frame_df(lons, lats, fields):
    """Build a sorted lon/lat table; fields are 2-D [lat, lon] arrays."""
    LON, LAT = np.meshgrid(lons, lats)
    data = {"lon": LON.ravel(order="C"), "lat": LAT.ravel(order="C")}
    for k, z in fields.items():
        data[k] = np.asarray(z, dtype=np.float64).ravel(order="C")
    return pd.DataFrame(data)


def _find_var(ds, names):
    """Return the first matching data variable from a list of aliases."""
    for name in names:
        if name in ds.data_vars:
            return ds[name]
    return None


def _field_at(da, i, lats, lons):
    """Extract a 2-D field and put it in [lat, lon] order."""
    if "time" in da.dims:
        da = da.isel(time=i)
    # Select singleton dimensions (e.g. height=2m) without guessing across levels.
    for dim in list(da.dims):
        if dim not in ("lat", "lon"):
            if da.sizes[dim] == 1:
                da = da.isel({dim: 0})
            else:
                raise ValueError(f"variable {da.name!r} has unsupported dimension {dim!r}={da.sizes[dim]}")
    if set(da.dims) != {"lat", "lon"}:
        raise ValueError(f"variable {da.name!r} must have lat/lon dimensions; got {da.dims}")
    return np.asarray(da.transpose("lat", "lon").values, dtype=np.float64)


def _convert_pressure_hpa(arr, da):
    units = str(da.attrs.get("units", "")).lower().replace(" ", "")
    if units in ("pa", "pascal", "pascals") or (not units and np.nanmedian(arr) > 2000):
        return arr / 100.0
    return arr


def _convert_precip_mm(arr, da):
    units = str(da.attrs.get("units", "")).lower().replace(" ", "")
    if units in ("m", "meter", "metre", "meters", "metres", "mofwaterequivalent"):
        return arr * 1000.0
    # Many forecast pipelines store tp_sum in mm even when units metadata is absent.
    return arr


def load_wrf_frames(nc_path, hourly=False, stride=3):
    """
    Load either raw WRF fields (tp/t2/tcc/msl/u10/v10) or pre-aggregated
    daily fields (tp_sum/t2_max/t2_min/t2_mean/tcc_mean/msl_mean/u10_mean/v10_mean).
    Daily aggregate variables are kept as supplied; they are NOT aggregated twice.
    """
    notes = []
    path = Path(nc_path)
    if not path.exists():
        sys.exit(f"NetCDF not found: {path}")
    ds = xr.open_dataset(path)
    try:
        for req in ("time", "lat", "lon"):
            if req not in ds.coords and req not in ds.variables:
                sys.exit(f"{path}: missing coordinate/variable '{req}'")
        lats = np.asarray(ds["lat"].values, dtype=np.float64)
        lons = np.asarray(ds["lon"].values, dtype=np.float64)
        if lats.ndim != 1 or lons.ndim != 1:
            sys.exit("This loader expects 1-D lat and lon coordinates")
        if lats[0] > lats[-1]:
            ds = ds.reindex(lat=lats[::-1])
            lats = lats[::-1]
        times = pd.to_datetime(np.asarray(ds["time"].values))
        eat = times + pd.Timedelta(hours=3)
        have = set(ds.data_vars)
        notes.append(f"opened {path.name}: time={len(times)} lat={len(lats)} lon={len(lons)}")
        notes.append(f"variables: {', '.join(sorted(have))}")

        # Prefer explicitly aggregated fields when present.
        tp_sum = _find_var(ds, ("tp_sum", "precip_sum", "rain_sum"))
        tmax_da = _find_var(ds, ("t2_max", "tmax", "tasmax"))
        tmin_da = _find_var(ds, ("t2_min", "tmin", "tasmin"))
        tmean_da = _find_var(ds, ("t2_mean", "t2", "t2m", "tas"))
        cloud_mean = _find_var(ds, ("tcc_mean", "tcc", "cloud_fraction"))
        msl_mean = _find_var(ds, ("msl_mean", "msl", "mslp"))
        u_mean = _find_var(ds, ("u10_mean", "u10"))
        v_mean = _find_var(ds, ("v10_mean", "v10"))

        aggregated = any(v is not None for v in (tp_sum, tmax_da, tmin_da, tmean_da, cloud_mean, msl_mean))
        if aggregated:
            notes.append("detected pre-aggregated WRF fields; preserving supplied daily statistics")
            if hourly:
                notes.append("--hourly requested, but this file contains daily aggregates; output remains daily")
        else:
            # Raw/sub-daily WRF input path.
            tp = _find_var(ds, ("tp", "total_precipitation"))
            t2 = _find_var(ds, ("t2", "t2m"))
            cloud_mean = _find_var(ds, ("tcc", "cloud_fraction"))
            msl_mean = _find_var(ds, ("msl", "mslp"))
            u_mean = _find_var(ds, ("u10",))
            v_mean = _find_var(ds, ("v10",))
            tp_sum = None
            tmax_da = tmin_da = tmean_da = None

        days, labels = [], []
        if aggregated:
            indices = list(range(len(times)))
            for i in indices:
                fields = {}
                if tp_sum is not None:
                    fields["rain"] = _convert_precip_mm(_field_at(tp_sum, i, lats, lons), tp_sum)
                if tmax_da is not None:
                    fields["tmax"] = _to_celsius(_field_at(tmax_da, i, lats, lons))
                if tmin_da is not None:
                    fields["tmin"] = _to_celsius(_field_at(tmin_da, i, lats, lons))
                if tmean_da is not None:
                    fields["t2"] = _to_celsius(_field_at(tmean_da, i, lats, lons))
                if cloud_mean is not None:
                    c = _field_at(cloud_mean, i, lats, lons)
                    if np.isfinite(c).any() and np.nanmax(c) <= 1.5:
                        c = c * 100.0
                    fields["cloud"] = np.clip(c, 0, 100)
                if msl_mean is not None:
                    fields["msl"] = _convert_pressure_hpa(_field_at(msl_mean, i, lats, lons), msl_mean)
                if u_mean is not None and v_mean is not None:
                    uu = _field_at(u_mean, i, lats, lons)
                    vv = _field_at(v_mean, i, lats, lons)
                    fields["u10"], fields["v10"] = uu, vv
                    fields["wspd"] = np.hypot(uu, vv)
                    fields["wdir"] = (270.0 - np.degrees(np.arctan2(vv, uu))) % 360.0
                days.append(_frame_df(lons, lats, fields))
                labels.append(eat[i].strftime("%a %d %b") + " (EAT day)")
        else:
            # Original raw WRF processing path.
            if hourly:
                idx = list(range(0, len(times), max(1, int(stride))))
                if idx[-1] != len(times) - 1:
                    idx.append(len(times) - 1)
                notes.append(f"hourly mode: {len(idx)} frames (stride={stride})")
                prev_tp = None
                for i in idx:
                    fields = {}
                    if tp is not None:
                        cur = _field_at(tp, i, lats, lons)
                        fields["rain"] = np.zeros_like(cur) if prev_tp is None else np.maximum(cur - prev_tp, 0.0)
                        prev_tp = cur
                    if t2 is not None:
                        tc = _to_celsius(_field_at(t2, i, lats, lons))
                        fields["t2"] = tc; fields["tmax"] = tc; fields["tmin"] = tc
                    if cloud_mean is not None:
                        c = _field_at(cloud_mean, i, lats, lons)
                        if np.isfinite(c).any() and np.nanmax(c) <= 1.5: c = c * 100.0
                        fields["cloud"] = np.clip(c, 0, 100)
                    if msl_mean is not None:
                        fields["msl"] = _convert_pressure_hpa(_field_at(msl_mean, i, lats, lons), msl_mean)
                    if u_mean is not None and v_mean is not None:
                        uu, vv = _field_at(u_mean, i, lats, lons), _field_at(v_mean, i, lats, lons)
                        fields["u10"], fields["v10"] = uu, vv
                        fields["wspd"] = np.hypot(uu, vv)
                        fields["wdir"] = (270.0 - np.degrees(np.arctan2(vv, uu))) % 360.0
                    days.append(_frame_df(lons, lats, fields))
                    labels.append(eat[i].strftime("%a %d %b %H:%M EAT"))
            else:
                groups = {}
                for i, t in enumerate(eat):
                    groups.setdefault(t.strftime("%Y-%m-%d"), []).append(i)
                keys = sorted(groups)
                notes.append(f"daily mode (EAT): {', '.join(keys)}")
                last_tp = None
                for key in keys:
                    ii = groups[key]
                    if len(keys) > 1 and len(ii) < 3 and key == keys[-1]:
                        notes.append(f"skipped short trailing day {key} ({len(ii)} hours)")
                        continue
                    fields = {}
                    if tp is not None:
                        end = _field_at(tp, ii[-1], lats, lons)
                        fields["rain"] = end if last_tp is None else np.maximum(end - last_tp, 0.0)
                        last_tp = end
                    if t2 is not None:
                        block = np.stack([_field_at(t2, j, lats, lons) for j in ii])
                        block = _to_celsius(block)
                        fields["tmax"] = np.nanmax(block, axis=0)
                        fields["tmin"] = np.nanmin(block, axis=0)
                        fields["t2"] = np.nanmean(block, axis=0)
                    if cloud_mean is not None:
                        c = np.stack([_field_at(cloud_mean, j, lats, lons) for j in ii])
                        if np.isfinite(c).any() and np.nanmax(c) <= 1.5: c = c * 100.0
                        fields["cloud"] = np.clip(np.nanmean(c, axis=0), 0, 100)
                    if msl_mean is not None:
                        pblock = np.stack([_field_at(msl_mean, j, lats, lons) for j in ii])
                        fields["msl"] = _convert_pressure_hpa(np.nanmean(pblock, axis=0), msl_mean)
                    if u_mean is not None and v_mean is not None:
                        uu = np.nanmean(np.stack([_field_at(u_mean, j, lats, lons) for j in ii]), axis=0)
                        vv = np.nanmean(np.stack([_field_at(v_mean, j, lats, lons) for j in ii]), axis=0)
                        fields["u10"], fields["v10"] = uu, vv
                        fields["wspd"] = np.hypot(uu, vv)
                        fields["wdir"] = (270.0 - np.degrees(np.arctan2(vv, uu))) % 360.0
                    days.append(_frame_df(lons, lats, fields))
                    labels.append(pd.Timestamp(key).strftime("%a %d %b") + " (EAT day)")
                days = [(d.drop(columns=["t2"]) if {"tmax", "tmin", "t2"} <= set(d.columns) else d) for d in days]

        if not days:
            sys.exit("no frames could be built from the NetCDF")
        start_ms = int(pd.Timestamp(eat[0].strftime("%Y-%m-%d"), tz="UTC").timestamp() * 1000)
        # Explain any unavailable parameters rather than silently implying they exist.
        for var, label in (("swdown", "Radiation (shortwave)"), ("psfc_mean", "Surface pressure"), ("olr", "Outgoing longwave radiation")):
            if var not in have:
                notes.append(f"not in file — skipped: {label}")
        return days, labels, notes, start_ms, lons, lats
    finally:
        ds.close()


def resolve_registry(days, only=None):
    """pick the parameters that can be built from the available columns (+ data present)."""
    have = set.intersection(*[set(d.columns) for d in days])
    out, skipped = [], []
    for key in dict.fromkeys(P["key"] for P in REGISTRY):
        if only and key not in only:
            continue
        variants = [P for P in REGISTRY if P["key"] == key]
        ok = [P for P in variants if all(c in have for c in P["needs"])
              and P["col"] in days[0].columns and any(d[P["col"]].notna().any() for d in days)]
        if ok:
            out.append(ok[0])
        else:
            skipped.append((variants[-1]["name"], [c for c in variants[-1]["needs"] if c not in have]))
    return out, skipped


def to_grid(d, col, lons, lats):
    """reshape flat table (row-major lat×lon from _frame_df) onto [lat, lon]."""
    expected = len(lats) * len(lons)
    if len(d) == expected:
        return d[col].values.reshape(len(lats), len(lons))
    return d.pivot_table(index="lat", columns="lon", values=col, dropna=False).reindex(index=lats, columns=lons).values


# --------------------------------------------------------------------------------------
# 2. Boundaries (GADM counties / constituencies / wards, Natural Earth lines)
# --------------------------------------------------------------------------------------
def fetch_gadm(cache):
    out = {}
    for lvl in (1, 2, 3):
        js = cache / f"gadm41_KEN_{lvl}.json"
        if not js.exists():
            z = cache / f"gadm41_KEN_{lvl}.json.zip"
            log("downloading", GADM_URL.format(lvl=lvl))
            urllib.request.urlretrieve(GADM_URL.format(lvl=lvl), z)
            with zipfile.ZipFile(z) as zf:
                zf.extract(js.name, cache)
        out[lvl] = json.load(open(js))["features"]
    return out


# ---- TEST-ONLY offline stub: rebuild boundaries from a previously generated explorer page ----
def _path_to_geom(d):
    rings = []
    for part in d.split("Z"):
        part = part.strip()
        if not part: continue
        pts = [tuple(float(v) for v in xy.split(",")) for xy in part.lstrip("M").split("L")]
        rings.append([(x, -y) for x, y in pts])
    polys = []                                      # first ring = exterior; rings inside an exterior = holes
    for r in rings:
        pt = Polygon(r).representative_point()
        for P in polys:
            if P[0].contains(pt): P[1].append(r); break
        else: polys.append([Polygon(r).buffer(0), [], r])
    out = []
    for P in polys:
        pg = Polygon(P[2], P[1])
        out.append(pg if pg.is_valid else pg.buffer(0))
    return unary_union(out)


def stub_from_html(path):
    s = Path(path).read_text(encoding="utf-8")
    a = s.index("const DATA=") + 11; b = s.index(";\nconst META", a)
    data = json.loads(s[a:b])
    g = {1: [], 2: [], 3: []}
    for i, c in enumerate(data):
        g[1].append(dict(properties=dict(NAME_1=c["n"], GID_1=f"C{i}"), geometry=_path_to_geom(c["d"])))
        for j, x in enumerate(c["cons"]):
            g[2].append(dict(properties=dict(NAME_2=x["n"], GID_1=f"C{i}", GID_2=f"C{i}.{j}"), geometry=_path_to_geom(x["d"])))
            for w in x["wards"]:
                g[3].append(dict(properties=dict(NAME_3=w["n"], GID_2=f"C{i}.{j}"), geometry=_path_to_geom(w["d"])))
    lines = {k: re.search(r'<path d="([^"]*)" class="ln %s"' % k, s).group(1) for k in ("lake", "coast", "border")}
    return g, lines


# --------------------------------------------------------------------------------------
# 3. Rasters (smoothed, one PNG per parameter and day, base64)
# --------------------------------------------------------------------------------------
def render_png(Z, extent, P, water=None):
    """water = None -> Natural Earth ocean/lakes; or (ocean_geoms, lake_geoms) for the offline stub"""
    X0, X1, Y0, Y1 = extent
    W, H = X1 - X0, Y1 - Y0
    fig = plt.figure(figsize=(W * 0.8, H * 0.8), dpi=P["dpi"])
    ax = fig.add_axes([0, 0, 1, 1], projection=ccrs.PlateCarree())
    ax.set_extent([X0, X1, Y0, Y1], crs=ccrs.PlateCarree())
    ax.set_aspect("auto"); ax.set_axis_off(); ax.patch.set_visible(False)
    if water is None:
        ocean = cf.NaturalEarthFeature("physical", "ocean", "10m")
        lakes = cf.NaturalEarthFeature("physical", "lakes", "10m")
        land = cf.NaturalEarthFeature("physical", "land", "10m")
        add = lambda feat, **kw: ax.add_feature(feat, **kw)
    else:
        ocean, lakes = water[0], water[1]
        land = water[2]
        add = lambda geoms, **kw: ax.add_geometries(geoms, crs=ccrs.PlateCarree(), **kw) if len(geoms) else None
    cmap = ListedColormap(P["colors"])
    cmap.set_under(P["under"] if P["under"] else (1, 1, 1, 0))
    if P["over"]: cmap.set_over(P["over"])
    cmap.set_bad((1, 1, 1, 0))
    norm = BoundaryNorm(P["levels"], cmap.N)
    if not P["landmask"]:
        # rain is drawn over the sea; land without rain stays white
        add(ocean, facecolor=WATER, edgecolor="none", zorder=0)
        add(land, facecolor="white", edgecolor="none", zorder=0.5)
    fill = P["fill"] if P["fill"] is not None else (float(np.nanmean(Z)) if np.isfinite(Z).any() else 0.0)
    Zin = np.nan_to_num(Z, nan=fill)
    if P["fill"] is None and 0.02 < np.isnan(Z).mean() < 1:        # big gap (e.g. data for part of the map only):
        from scipy.ndimage import distance_transform_edt           # copy the nearest real value into the gap so the
        ii = distance_transform_edt(np.isnan(Z), return_distances=False, return_indices=True)   # smoothing does not ring at its edge
        Zin = Z[tuple(ii)]
    Zf = ndzoom(Zin, UPSAMPLE, order=3, mode="nearest")
    if P["clip"]:                                           # cubic splines overshoot: keep inside the valid range
        lo, hi = P["clip"]; Zf = np.clip(Zf, lo, hi)
    valid = ndzoom((~np.isnan(Z)).astype(np.float32), UPSAMPLE, order=1, mode="nearest") >= 0.5
    Zf = np.where(valid, Zf, np.nan)
    ax.imshow(Zf, origin="lower", extent=[X0, X1, Y0, Y1], cmap=cmap, norm=norm,
              interpolation="nearest", zorder=1, transform=ccrs.PlateCarree(), aspect="auto")
    if P["landmask"]:
        # land-only variables: the sea is painted over the raster
        add(ocean, facecolor=WATER, edgecolor="none", zorder=1.5)
    add(lakes, facecolor=WATER, edgecolor="none", zorder=2)
    buf = io.BytesIO(); fig.savefig(buf, format="png", facecolor="white"); plt.close(fig)
    im = Image.open(io.BytesIO(buf.getvalue())).convert("RGB")
    im = im.quantize(colors=P["ncolors"], method=Image.MEDIANCUT, dither=Image.NONE)
    out = io.BytesIO(); im.save(out, format="PNG", optimize=True)
    return base64.b64encode(out.getvalue()).decode()


# --------------------------------------------------------------------------------------
# 4. Value grids for the hover read-out (uint16, zlib, base64)
#    uint16 = round((value + off) * scale); 65535 = no data. off/scale are per parameter.
# --------------------------------------------------------------------------------------
def auto_encoding(P, days):
    """choose off / scale for one parameter from its real data range over all days (registry values are the
    starting point). off is a whole number >= 0 that lifts the minimum (plus 2 units headroom) above zero;
    scale is the registry scale, reduced only if the span would not fit in uint16."""
    cols = [d[P["col"]].values for d in days]
    v = np.concatenate([c[np.isfinite(c)] for c in cols]) if cols else np.array([])
    if v.size == 0: return P["off"], P["scale"]
    lo, hi = float(v.min()), float(v.max())
    off = float(np.ceil(-lo) + 2) if lo < 0 else 0.0
    if lo >= 0: off = 0.0
    elif P["off"] > off: off = float(P["off"])             # keep the registry offset when it already has more room
    scale = P["scale"]
    for sc in sorted({scale, 100, 50, 20, 10, 5, 2, 1}, reverse=True):
        if sc > P["scale"]: continue
        scale = sc
        if (hi + off + 1) * sc <= 65534: break
    return int(off), int(scale)


def encode_grid(Z, off, scale, name=""):
    q = np.round((Z + off) * scale)
    if np.nanmax(q, initial=0) > 65534 or np.nanmin(q, initial=0) < 0:
        print(f"WARNING: hover values of '{name}' outside the encodable range (off={off}, scale={scale}, "
              f"data {np.nanmin(Z):.3g}..{np.nanmax(Z):.3g}); out-of-range cells are clipped in the hover read-out only",
              flush=True)
        q = np.clip(q, 0, 65534)
    u = np.where(np.isnan(Z), 65535, q).astype("<u2")
    return base64.b64encode(zlib.compress(u.tobytes(), 9)).decode()


# --------------------------------------------------------------------------------------
# 5. Area statistics + simplified outlines for counties > constituencies > wards
# --------------------------------------------------------------------------------------
NICE = lambda n: re.sub(r"(?<=[a-z\.])(?=[A-Z])", " ", n).strip()     # "BaringoCentral" -> "Baringo Central"


def outline(g):
    polys = [g] if g.geom_type == "Polygon" else [p for p in g.geoms if p.geom_type == "Polygon"]
    return "".join("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in r.coords) + "Z"
                   for p in polys for r in [p.exterior] + list(p.interiors))


def build_admin(gadm, days, plist):
    n = len(days)
    tree = STRtree(shapely.points(days[0].lon.values, days[0].lat.values))
    vals = {(p, k): days[k][P["col"]].values for p, P in enumerate(plist) for k in range(n)}
    rnd = lambda v: None if not np.isfinite(v) else round(float(v), 1)

    def rec(feature, name, tol_cap):
        g = shape(feature["geometry"])
        idx = tree.query(g, predicate="intersects"); near = 0
        if len(idx) == 0:                                   # smaller than one grid cell
            idx = np.array([tree.nearest(g.representative_point())]); near = 1
        mm = []                                             # [param][day] -> mean, extreme
        for p, P in enumerate(plist):
            for k in range(n):
                v = vals[(p, k)][idx]; v = v[np.isfinite(v)]
                if len(v) == 0: mm += [None, None]; continue
                mm += [rnd(v.mean()), rnd(v.min() if P["ext"] == "min" else v.max())]
        tol = min(tol_cap, 0.03 * np.sqrt(g.area))
        gs = g.simplify(tol, preserve_topology=True)
        if gs.is_empty: gs = g
        rp = gs.representative_point(); b = gs.bounds
        return dict(n=name, d=outline(gs), bbox=[round(v, 3) for v in b], lx=round(rp.x, 3), ly=round(-rp.y, 3),
                    mm=mm, cells=int(len(idx)), near=near)

    counties, cons = {}, {}
    for f in gadm[1]:
        r = rec(f, NICE(f["properties"]["NAME_1"]), 0.004); r["cons"] = []
        counties[f["properties"]["GID_1"]] = r
    for f in gadm[2]:
        p = f["properties"]
        name = NICE(p["NAME_2"]) if not p["NAME_2"].isdigit() else f"Unnamed (code {p['NAME_2']})"
        r = rec(f, name, 0.004); r["wards"] = []
        cons[p["GID_2"]] = r; counties[p["GID_1"]]["cons"].append(r)
    for f in gadm[3]:
        p = f["properties"]
        cons[p["GID_2"]]["wards"].append(rec(f, NICE(p["NAME_3"]), 0.005))
    out = sorted(counties.values(), key=lambda c: c["n"])
    for c in out:
        c["cons"].sort(key=lambda x: x["n"])
        for s in c["cons"]: s["wards"].sort(key=lambda x: x["n"])
    return out


def vector_lines(extent):
    """coastline, international borders and lake outlines as SVG paths (stay sharp when zoomed)"""
    X0, X1, Y0, Y1 = extent
    clip = box(X0 - 0.2, Y0 - 0.2, X1 + 0.2, Y1 + 0.2)

    def paths(geoms, tol=0.003):
        out = []
        for g in geoms:
            g = g.intersection(clip)
            if g.is_empty: continue
            g = g.simplify(tol)
            parts = [g] if g.geom_type in ("LineString", "Polygon") else list(getattr(g, "geoms", []))
            for p in parts:
                if p.geom_type == "Polygon":
                    for r in [p.exterior] + list(p.interiors):
                        out.append("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in r.coords))
                elif p.geom_type == "LineString":
                    out.append("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in p.coords))
        return "".join(out)

    rd = lambda cat, name: [r.geometry for r in shpreader.Reader(shpreader.natural_earth("10m", cat, name)).records()]
    return dict(coast=paths(rd("physical", "coastline")),
                border=paths(rd("cultural", "admin_0_boundary_lines_land")),
                lake=paths(rd("physical", "lakes")))


# --------------------------------------------------------------------------------------
# 6. Assemble the page
# --------------------------------------------------------------------------------------
J = lambda o: json.dumps(o, separators=(",", ":"))


def js_params(plist, days=None):
    """the registry as the JS PARAMS config (legend colours / ticks, units, labels)"""
    out = []
    for P in plist:
        cols = P["colors"] if P["legend"] == "edges" else [P["under"]] + P["colors"] + [P["over"]]
        out.append(dict(key=P["key"], name=P["name"], title=P["title"], usfx=P["usfx"], here=P["here"],
                        ext="lowest" if P["ext"] == "min" else "max", ltitle=P["ltitle"], colors=cols,
                        labels=P["levels"], center=(P["legend"] == "open"), dec=P["dec"], fx=P["fx"],
                        off=P["off"], scale=P["scale"], aux=P.get("aux", ""),
                        cov=[round(float(d[P["col"]].notna().mean()), 3) for d in days] if days else []))
    return out


def main():
    ap = argparse.ArgumentParser(description="Build Kenya WRF NetCDF → interactive HTML weather explorer")
    ap.add_argument("--nc", required=True, help="WRF CF NetCDF path (e.g. wrf_20261028T03Z.nc)")
    ap.add_argument("--only", nargs="*", help="parameter keys only: rain tmax tmin t2 cloud msl wind")
    ap.add_argument("--out", default="kenya_wrf_explorer.html")
    ap.add_argument("--cache", default="cache", help="folder for GADM / Natural Earth cache")
    ap.add_argument("--hourly", action="store_true", help="animate hourly (or strided) fields instead of daily aggregates")
    ap.add_argument("--stride", type=int, default=3, help="with --hourly, keep every Nth time step (default 3)")
    ap.add_argument("--offline-stub-from-html", metavar="OLD.html",
                    help="TEST ONLY: reuse boundaries from an earlier explorer HTML")
    a = ap.parse_args()
    cache = Path(a.cache)
    cache.mkdir(parents=True, exist_ok=True)

    log("reading WRF NetCDF")
    days, frame_labels, notes, start_ms, lons, lats = load_wrf_frames(a.nc, hourly=a.hourly, stride=a.stride)
    for n in notes:
        log("  note:", n)
    plist, skipped = resolve_registry(days, a.only)
    have = [c for c in days[0].columns]
    log("columns found:", " ".join(have))
    for n, m in skipped:
        log(f"  parameter '{n}' not offered: " + (f"missing column(s) {m}" if m else "no data"))
    if not plist:
        sys.exit("no parameter can be built from the NetCDF variables present")
    log("parameters:", ", ".join(P["name"] for P in plist))
    log("frames:", len(days), "→", "; ".join(frame_labels))

    X0, X1, Y0, Y1 = float(lons.min()), float(lons.max()), float(lats.min()), float(lats.max())
    extent = (X0, X1, Y0, Y1)
    W, H = X1 - X0, Y1 - Y0

    log("boundaries")
    water = None
    if a.offline_stub_from_html:
        log("  TEST-ONLY offline stub boundaries from", a.offline_stub_from_html)
        gadm, lines = stub_from_html(a.offline_stub_from_html)
        land = unary_union([shape(f["geometry"]) for f in gadm[1]])
        ocean = box(X0 - 1, Y0 - 1, X1 + 1, Y1 + 1).difference(land)
        water = ([ocean], [], [land])
    else:
        gadm = fetch_gadm(cache)

    log(f"rendering {len(plist) * len(days)} rasters (this takes a few minutes)")
    imgs = []
    for P in plist:
        row = []
        blank = None
        for k, d in enumerate(days):
            if not d[P["col"]].notna().any():
                if blank is None:
                    blank = render_png(to_grid(d, P["col"], lons, lats), extent, P, water)
                row.append(blank)
                log(f"  {P['key']} frame {k + 1}: NO DATA")
                continue
            row.append(render_png(to_grid(d, P["col"], lons, lats), extent, P, water))
            log(f"  {P['key']} frame {k + 1}: {len(row[-1]) / 1e3:.0f} KB")
        imgs.append(row)

    log("hover grids")
    for P in plist:
        P["off"], P["scale"] = auto_encoding(P, days)
        v = np.concatenate([d[P["col"]].values for d in days])
        v = v[np.isfinite(v)]
        log(f"  {P['key']}: data {v.min():.4g}..{v.max():.4g} -> off={P['off']}, scale={P['scale']}")
    grids = [[encode_grid(to_grid(d, P["col"], lons, lats), P["off"], P["scale"], P["key"]) for d in days] for P in plist]
    aux = {str(p): [encode_grid(to_grid(d, P["aux"], lons, lats), 0, 10, P["aux"]) for d in days]
           for p, P in enumerate(plist) if P.get("aux")}
    gmeta = dict(nx=len(lons), ny=len(lats), x0=float(lons[0]), y0=float(lats[0]),
                 dx=float((lons[-1] - lons[0]) / (len(lons) - 1)), dy=float((lats[-1] - lats[0]) / (len(lats) - 1)))

    log("area statistics for counties, constituencies and wards")
    admin = build_admin(gadm, days, plist)
    # quick sanity: Nairobi / Mombasa / Trans Nzoia present
    names = {c["n"] for c in admin}
    for want in ("Nairobi", "Mombasa", "Trans Nzoia"):
        log(f"  county '{want}':", "OK" if want in names else "MISSING")

    log("vector coastline / borders / lakes")
    if not a.offline_stub_from_html:
        lines = vector_lines(extent)

    meta = dict(x0=round(X0, 4), y0=round(-Y1, 4), w=round(W, 4), h=round(H, 4))
    tokens = {
        "ASPECT": f"{W:.4f} / {H:.4f}", "VB": f"{meta['x0']} {meta['y0']} {meta['w']} {meta['h']}",
        "X0": meta["x0"], "Y0": meta["y0"], "W": meta["w"], "H": meta["h"],
        "LAKE": lines["lake"], "COAST": lines["coast"], "BORDER": lines["border"],
        "DATA": J(admin).replace("</", "<\\/"), "META": J(meta), "GRID": J(gmeta), "GRID_P": J(grids),
        "GRID_AUX": J(aux), "IMGS": J(imgs), "PARAMS": J(js_params(plist, days)), "START_MS": start_ms,
        "NDAYS": len(days), "FRAME_LABELS": J(frame_labels),
    }
    html = TEMPLATE
    for k, v in tokens.items():
        html = html.replace(f"%%{k}%%", str(v))
    left = re.findall(r"%%[A-Z0-9_]+%%", html)
    if left:
        sys.exit(f"unreplaced template tokens: {set(left)}")
    Path(a.out).write_text(html, encoding="utf-8")
    log(f"wrote {a.out} ({len(html) / 1e6:.1f} MB)")


# --------------------------------------------------------------------------------------
# Page template (HTML + CSS + JavaScript)
# --------------------------------------------------------------------------------------
TEMPLATE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Kenya WRF Weather Explorer</title>
<style>
:root{
  --bg:#f4f6f8; --surface:#ffffff; --ink:#14212b; --muted:#566673; --line:#d5dde3; --accent:#0a5fa8; --sel:#d4261c; --hover:rgba(10,95,168,.10);
  box-sizing:border-box; padding-top:env(safe-area-inset-top,0px); padding-bottom:env(safe-area-inset-bottom,0px);
}
@media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){--bg:#10171d; --surface:#18222b; --ink:#e7eef3; --muted:#9db0bd; --line:#2c3a45; --accent:#58b0ff; --sel:#ff6b5e; --hover:rgba(88,176,255,.14);}
}
:root[data-theme="dark"]{--bg:#10171d; --surface:#18222b; --ink:#e7eef3; --muted:#9db0bd; --line:#2c3a45; --accent:#58b0ff; --sel:#ff6b5e; --hover:rgba(88,176,255,.14);}
*,*::before,*::after{box-sizing:inherit}
html{scroll-padding-top:env(safe-area-inset-top,0px)}
body{margin:0;background:var(--bg);color:var(--ink);font-family:"Source Sans 3","Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:16px;line-height:1.45}
.wrap{max-width:1180px;margin:0 auto;padding:20px 16px 32px}
h1{font-size:1.35rem;line-height:1.25;margin:0 0 2px;font-weight:700}
.sub{margin:0 0 16px;color:var(--muted);font-size:.95rem;font-weight:700}
.bar{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:flex-end;margin-bottom:14px}
.f{display:flex;flex-direction:column;gap:3px;min-width:0}
.bar label{font-weight:600;font-size:.85rem}
select{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:9px 12px;min-width:190px;max-width:100%}
select:disabled{opacity:.55}
#ward option{font-weight:700}
select:focus-visible,button:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
button.reset{font:inherit;color:var(--accent);background:transparent;border:1px solid var(--line);border-radius:6px;padding:9px 12px;cursor:pointer}
button.reset[hidden]{display:none}
.grid{display:block;max-width:760px;margin:0 auto}
.mapbox{background:#fff;border:1px solid var(--line);border-radius:8px;overflow:hidden;position:relative}
.zc{position:absolute;top:10px;left:10px;z-index:3;display:flex;flex-direction:column;gap:4px}
.zc button{width:34px;height:34px;border:1px solid #b9c4cc;border-radius:6px;background:#fff;color:#14212b;font-size:1.2rem;line-height:1;cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.2)}
.zc button:hover{background:#eef3f6}
.zc button:focus-visible{outline:3px solid var(--accent);outline-offset:1px}
.mapbox svg{user-select:none;-webkit-user-select:none;display:block;width:100%;height:auto;aspect-ratio:%%ASPECT%%;touch-action:manipulation;cursor:default}
.ln{vector-effect:non-scaling-stroke;pointer-events:none;stroke-linejoin:round}
.ln.lake{stroke:#00355c;stroke-width:.8px}
.ln.coast{stroke:#000;stroke-width:1.4px}
.ln.border{stroke:#111;stroke-width:3.0px;stroke-dasharray:none}
.county{fill:transparent;stroke:#6b6b6b;stroke-width:.55px;vector-effect:non-scaling-stroke;cursor:pointer;transition:fill .3s ease,stroke .3s ease}
.county:hover{fill:var(--hover);stroke:#555}
.only .county{pointer-events:none;stroke:transparent}
.inner{fill:none;stroke:#4a4a4a;stroke-width:1px;stroke-dasharray:4 3;vector-effect:non-scaling-stroke;pointer-events:none;stroke-linejoin:round}
.inner2g path{fill:none;stroke:#6f6f6f;stroke-width:.6px;vector-effect:non-scaling-stroke;pointer-events:none;stroke-linejoin:round}
.inner2g{pointer-events:none}
.ctx{fill:none;stroke:#e08a82;stroke-width:1.6px;vector-effect:non-scaling-stroke;pointer-events:none}
.selp{fill:rgba(212,38,28,.10);stroke:var(--sel);stroke-width:2.6px;vector-effect:non-scaling-stroke;pointer-events:none}
.hit{fill:transparent;stroke:none;cursor:pointer}
.hit{transition:fill .25s ease}
.hit:hover{fill:rgba(10,95,168,.16)}
.hit.nc{cursor:default}
.lab{font-family:inherit;text-anchor:middle;dominant-baseline:central;fill:#111;paint-order:stroke;stroke:#fff;stroke-width:3px;stroke-linejoin:round;pointer-events:none;font-weight:600;display:block}
.lab.wd,#selLabel{font-weight:800}
.only #labels .lab{display:none}
.legend{padding:10px 12px 12px;border-top:1px solid #e3e8ec;background:#fff;color:#14212b}
.legend .ttl{font-size:.82rem;margin:0 0 6px;font-weight:600}
.ramp{display:flex;align-items:stretch;height:16px;border:1px solid #888}
.ramp i{flex:1}
.ticks{position:relative;height:1.1rem;font-size:.72rem;color:#333;margin-top:2px}
.ticks span{position:absolute;top:0;transform:translateX(-50%)}
.ticks span:first-child{transform:none}
.ticks span:last-child{transform:translateX(-100%)}
.hint{color:var(--muted);font-size:.9rem;margin:10px 2px 0}
#tip{position:fixed;pointer-events:none;background:#14212b;color:#fff;font-size:.82rem;line-height:1.35;padding:5px 8px;border-radius:5px;z-index:5;display:none;white-space:nowrap}
@media (prefers-reduced-motion:reduce){.county{transition:none}}

/* ---- animation controls ---- */
.anim{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;background:var(--surface);border-top:1px solid var(--line);padding:10px 14px}
.anim button{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;min-width:36px;height:36px;padding:0 10px;cursor:pointer;line-height:1;transition:background .2s,transform .15s;display:inline-flex;align-items:center;justify-content:center;user-select:none}
.anim button:hover:not(:disabled){background:var(--hover)}
.anim button:active:not(:disabled){transform:scale(.95)}
.anim button:disabled{opacity:.5;cursor:not-allowed}
.anim button.play{min-width:96px;font-weight:700;color:#fff;background:var(--accent);border-color:var(--accent)}
:root:not([data-theme="light"]) .anim button.play{color:#fff}
.anim button.play:hover:not(:disabled){background:var(--accent);filter:brightness(1.12)}
.speed-wrap{display:flex;align-items:center;gap:6px}
.speed-lbl{font-size:.82rem;font-weight:600;color:var(--muted)}
.anim select{min-width:0;padding:6px 9px;font-size:.84rem;border-radius:6px;border:1px solid var(--line);background:var(--surface);color:var(--ink)}
.track{position:relative;flex:1 1 200px;min-width:160px;padding-bottom:2px}
.track input[type=range]{width:100%;margin:0;accent-color:var(--accent);display:block;height:22px;cursor:pointer}
.track input[type=range]:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.pbar{height:4px;background:var(--line);border-radius:2px;overflow:hidden;margin:2px 2px 0}
.pbar i{display:block;height:100%;background:var(--accent);transform-origin:left center;transform:scaleX(0)}
.stk{display:flex;justify-content:space-between;font-size:.68rem;color:var(--muted);margin:3px 2px 0;user-select:none}
.dlab{font-size:.88rem;font-weight:700;min-width:145px;white-space:nowrap;color:var(--ink)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.fx{transition:opacity .2s ease}
.fx-out{opacity:0}
.rl{will-change:opacity}
#fx{pointer-events:none}
#fx *{pointer-events:none}
#fx .fxr,#fx .fxt{display:none}
svg.nofx #fx{display:none!important}
svg.nofx .ln.border,svg.nofx .county,svg.nofx .selp{animation:none!important}
/* calm: no decorative animation while playing or zoomed to a constituency / ward (keeps frames cheap) */
svg.calm #fx{display:none!important}
svg.calm .ln.border,svg.calm .county,svg.calm .selp,svg.calm .fin,svg.calm .fxr,svg.calm .fxt,svg.calm.intro,svg.calm.intro .county{animation:none!important}
/* ward outlines are hidden while the view is animating */
svg.moving #inner2{display:none}
svg.zoomed #fx{opacity:0}
#fx{transition:opacity .4s}
@media (prefers-reduced-motion:no-preference){
  .mapbox svg.intro{animation:intro .95s cubic-bezier(.2,.7,.2,1) both;transform-origin:50% 50%}
  svg.intro .county{stroke-dasharray:3000;stroke-dashoffset:3000;animation:draw 1.7s ease-out var(--d,0s) forwards}
  .ln.border{animation:flow 1.8s linear infinite}
  svg[data-fx="rain"] #fx .fxr{display:block}
  svg[data-fx="temp"] #fx .fxt{display:block}
  .fxr .streaks{animation:fall 1.15s linear infinite}
  .fxr .sweep{animation:sweep 7s ease-in-out infinite}
  .fxr.shim{animation:shim 4.5s ease-in-out infinite alternate}
  .fxt{animation:breathe 7s ease-in-out infinite alternate}
  .fin{animation:fadein .6s ease both}
  .selp.fin{animation:fadein .6s ease both,pulse 2.6s ease-in-out .6s infinite alternate}
  svg.busy *{animation-play-state:paused!important}
  @media (pointer:coarse){.ln.border{animation:none}}
}
@media (prefers-reduced-motion:reduce){
  .fx,#fx,.anim button{transition:none}
}
@keyframes intro{from{opacity:0;transform:scale(.94)}to{opacity:1;transform:scale(1)}}
@keyframes draw{to{stroke-dashoffset:0}}
@keyframes flow{to{stroke-dashoffset:-10}}
@keyframes fall{from{transform:translate(0,0)}to{transform:translate(0,.35px)}}
@keyframes sweep{from{transform:translate(0,0)}to{transform:translate(calc(var(--sw,8px) + 2px),0)}}
@keyframes shim{from{opacity:.55}to{opacity:1}}
@keyframes breathe{from{opacity:.05}to{opacity:.3}}
@keyframes fadein{from{opacity:0}to{opacity:1}}
@keyframes pulse{from{stroke-opacity:.8;stroke-width:2.6px;fill:rgba(212,38,28,.08)}to{stroke-opacity:1;stroke-width:3.4px;fill:rgba(212,38,28,.2)}}
</style>
</head>
<body>
<div class="wrap">
  <h1 id="h1"></h1>
  <p class="sub" id="sub"></p>

  <div class="bar">
    <div class="f"><label for="param">Parameter</label><select id="param"></select></div>
    <div class="f"><label for="day">Time step</label><select id="day"></select></div>
    <div class="f"><label for="county">County</label><select id="county"><option value="">All counties</option></select></div>
    <div class="f"><label for="ward">Ward</label><select id="ward" disabled><option value="">Choose a county first</option></select></div>
    <button class="reset" id="reset" hidden>Show all counties</button>
  </div>

  <div class="grid">
    <div class="mapbox">
      <div class="zc"><button id="zin" aria-label="Zoom in" title="Zoom in">+</button><button id="zout" aria-label="Zoom out" title="Zoom out">−</button><button id="zhome" aria-label="Reset view" title="Reset view">⌂</button></div>
      <svg id="map" viewBox="%%VB%%" role="img" aria-label="WRF weather map of Kenya with county and international boundaries">
        <defs>
          <clipPath id="kclip"></clipPath>
          <clipPath id="selclip"><path id="selclipP" d=""/></clipPath>
          <pattern id="rainpat" patternUnits="userSpaceOnUse" width=".35" height=".35">
            <line x1=".09" y1=".02" x2=".065" y2=".13" stroke="#fff" stroke-width="1.1" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
            <line x1=".26" y1=".19" x2=".235" y2=".30" stroke="#fff" stroke-width="1.1" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
          </pattern>
          <linearGradient id="sweepg" x1="0" x2="1" y1="0" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".28"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
          <radialGradient id="glowg" cx=".5" cy=".5" r=".6"><stop offset="0" stop-color="#fff" stop-opacity=".55"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
        </defs>
        <g id="clipG">
        <g id="rasters">
          <image id="base" class="rl" href="" x="%%X0%%" y="%%Y0%%" width="%%W%%" height="%%H%%" preserveAspectRatio="none" style="image-rendering:auto"/>
          <image id="base2" class="rl" href="" x="%%X0%%" y="%%Y0%%" width="%%W%%" height="%%H%%" preserveAspectRatio="none" style="image-rendering:auto;opacity:0"/>
        </g>
        <g id="fx" clip-path="url(#kclip)" aria-hidden="true">
          <g class="fxr shim"><rect id="rainrect" class="streaks" fill="url(#rainpat)" opacity=".5"/></g>
          <g class="fxr"><rect id="sweeprect" class="sweep" fill="url(#sweepg)"/></g>
          <rect id="glowrect" class="fxt" fill="url(#glowg)"/>
        </g>
        <g id="lines" fill="none"><path d="%%LAKE%%" class="ln lake"/><path d="%%COAST%%" class="ln coast"/><path d="%%BORDER%%" class="ln border"/></g>
        <g id="counties"></g>
        </g>
        <g id="inner2" class="inner2g"></g><path id="inner" class="inner" d=""/>
        <path id="ctx" class="ctx" d=""/><path id="selp" class="selp" d=""/>
        <g id="hit"></g>
        <g id="labels"></g>
        <g id="ilabels"></g>
        <text id="selLabel" class="lab" x="0" y="0" style="display:none"></text>
      </svg>
      <div class="anim" role="group" aria-label="Forecast animation controls">
        <button id="prev" type="button" aria-label="Previous day (Left arrow)" title="Previous day (Left arrow)">&#8249;</button>
        <button id="play" type="button" class="play" aria-label="Play forecast loop (Space)" title="Play / Pause (Space)" aria-pressed="false">&#9654; Play</button>
        <button id="next" type="button" aria-label="Next day (Right arrow)" title="Next day (Right arrow)">&#8250;</button>
        <div class="track">
          <input id="dslide" type="range" min="1" max="7" step="1" value="1" aria-label="Forecast time scrubber">
          <div class="pbar" aria-hidden="true"><i id="pfill"></i></div>
          <div class="stk" id="stk" aria-hidden="true"></div>
        </div>
        <div class="dlab" id="dlab" aria-live="polite"></div>
        <div class="speed-wrap">
          <label for="speed" class="speed-lbl">Speed:</label>
          <select id="speed" aria-label="Playback speed">
            <option value="1400">0.5×</option>
            <option value="750" selected>1×</option>
            <option value="400">1.75×</option>
            <option value="250">2.5×</option>
          </select>
        </div>
        <button id="fxbtn" type="button" aria-pressed="true" title="Toggle map effects">Effects: On</button>
      </div>
      <div class="legend">
        <p class="ttl" id="ltitle"></p>
        <div class="ramp" id="ramp"></div>
        <div class="ticks" id="ticks"></div>
      </div>
    </div>
    <p class="hint">Choose a county, then a ward, or click a county on the map. Press Space to Play/Pause, &larr;/&rarr; to step days.</p>
  </div>
</div>
<div id="tip"></div>
<script>
'use strict';
const DATA=%%DATA%%;
const META=%%META%%;
const GRID=%%GRID%%;
const GRID_P=%%GRID_P%%;      // [parameter][day] -> zlib-compressed uint16 grid, base64 (uint16 = round((v+off)*scale))
const GRID_AUX=%%GRID_AUX%%;  // {parameterIndex: [day] -> wind direction grid (deg*10)}
const IMGS=%%IMGS%%;          // [parameter][day] -> base64 PNG
const PARAMS=%%PARAMS%%;      // registry generated by the builder: name,title,usfx,here,ext,ltitle,colors,labels,center,dec,fx,off,scale,aux
PARAMS.forEach(P=>{P.frac=P.center?(i=>(i+1)/P.colors.length):(i=>i/P.colors.length);});
const START=%%START_MS%%;
const NDAYS=%%NDAYS%%;
const FRAME_LABELS=%%FRAME_LABELS%%;

const NS='http://www.w3.org/2000/svg';
const $=id=>document.getElementById(id);
const svg=$('map'), gC=$('counties'), gL=$('labels'), selp=$('selp'), ctx=$('ctx'), selLabel=$('selLabel');
// controls and play state are declared up here so nothing can touch them before initialisation
const dslide=$('dslide'), playBtn=$('play'), speedSel=$('speed'), pfill=$('pfill'), fxBtn=$('fxbtn');
let playing=false, tStart=0, raf=0, zraf=0, settleT=0, lastLS=0, lblRaf=0;
const REDUCE=matchMedia('(prefers-reduced-motion: reduce)');
const clipG=$('clipG'), clipP=$('selclipP'), innerEl=$('inner'), inner2G=$('inner2'), ilabels=$('ilabels'), hitG=$('hit');
const selC=$('county'), selW=$('ward'), resetBtn=$('reset'), tip=$('tip'), daySel=$('day'), parSel=$('param');
const full=[META.x0,META.y0,META.w,META.h], ASP=full[2]/full[3];
let cur=full.slice(), moved=false, DAY=1, PARAM=0, gridArr=null, auxArr=null, lastDist=0;
const st={c:'',s:'',w:''};
const ptrs=new Map();
const gridsP=PARAMS.map(()=>[]), gridsAux={};
const fmt=v=>v.toFixed(1);
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
const county=n=>DATA.find(c=>c.n===n);

const U=(v,P)=>v.toFixed(P.dec)+P.usfx;
// tip text is built on demand from the packed stats (nothing is rewritten when the day changes)
const tipText=o=>{
  const P=PARAMS[PARAM], i=(PARAM*NDAYS+DAY-1)*2, m=o.mm[i], x=o.mm[i+1];
  return m==null?`${o.n}: no data`:`${o.n}: mean ${U(m,P)}, ${P.ext} ${U(x,P)}`;
};
const frameLabel=k=>FRAME_LABELS[k-1]||('Frame '+k);
const isoDate=d=>d.toISOString().slice(0,10);

// ---------- view (zoom / pan) ----------
let labelNodes=[];
const collectLabels=()=>{labelNodes=[...gL.children,...ilabels.children,selLabel];};
function sizeLabels(){
  lastLS=performance.now();
  const px=svg.getBoundingClientRect().width||600, fs=cur[2]/px*10.5;
  for(const t of labelNodes){
    const f=t._wd?cur[2]/px*10:t._il?fs*.85:fs;
    if(t._f===f) continue;
    t._f=f; t.style.fontSize=f+'px'; t.style.strokeWidth=(f*.28)+'px';
  }
}
function sizeLabelsSoon(){ if(lblRaf) return; lblRaf=requestAnimationFrame(()=>{lblRaf=0;sizeLabels();}); }
function updTouch(){
  const z=cur[2]<full[2]-1e-6;
  svg.style.touchAction=z?'none':'pan-y';
  if(!ptrs.size) svg.style.cursor=z?'grab':'default';
}
function setVB(v,anim){
  cur=v;svg.setAttribute('viewBox',v.join(' '));svg.classList.toggle('zoomed',v[2]<full[2]*.6);
  if(!anim) sizeLabelsSoon(); else if(performance.now()-lastLS>120) sizeLabels();   // labels: throttled while animating
  updTouch();
}
// ward outlines for a county: one small path per constituency, drawn only while inside the view
function cullWards(){
  if(!inner2G.firstChild) return;
  const x0=cur[0],y0=cur[1],x1=x0+cur[2],y1=y0+cur[3];
  for(const p of inner2G.children){
    const b=p._bb, vis=!(b[2]<x0||b[0]>x1||-b[3]>y1||-b[1]<y0);
    if(vis!==p._vis){p._vis=vis;p.style.display=vis?'':'none';}
  }
}
function settle(){ svg.classList.remove('moving'); sizeLabels(); cullWards(); }
function settleSoon(){ clearTimeout(settleT); settleT=setTimeout(settle,140); }
function cancelAnim(){ if(zraf){cancelAnimationFrame(zraf);zraf=0;settle();} }
function animateTo(target){
  cancelAnim();                                  // only one zoom animation can ever run
  const start=cur.slice();
  if(REDUCE.matches||start.every((s,i)=>Math.abs(s-target[i])<1e-9)){setVB(target);settle();return;}
  svg.classList.add('moving');
  const t0=performance.now(), dur=450;
  (function step(now){
    let k=Math.min(1,(now-t0)/dur); k=k<.5?2*k*k:1-Math.pow(-2*k+2,2)/2;
    setVB(start.map((s,i)=>s+(target[i]-s)*k),k<1);
    if(k<1) zraf=requestAnimationFrame(step); else {zraf=0;settle();}
  })(t0);
}
function boxFor(o,minSpan){
  const [x0,y0,x1,y1]=o.bbox, minx=x0,maxx=x1,miny=-y1,maxy=-y0;
  let w=(maxx-minx)*1.35, h=(maxy-miny)*1.35;
  w=Math.max(w,minSpan); h=Math.max(h,minSpan/ASP);
  if(w/h>ASP) h=w/ASP; else w=h*ASP;
  w=Math.min(w,full[2]); h=w/ASP;
  let x=(minx+maxx)/2-w/2, y=(miny+maxy)/2-h/2;
  x=Math.min(Math.max(x,full[0]),full[0]+full[2]-w); y=Math.min(Math.max(y,full[1]),full[1]+full[3]-h);
  return [x,y,w,h];
}
const rectOf=()=>svg.getBoundingClientRect();
const toSvg=(cx,cy)=>{const r=rectOf();return [cur[0]+(cx-r.left)/r.width*cur[2],cur[1]+(cy-r.top)/r.height*cur[3]];};
function clampVB(x,y,w){
  w=Math.min(Math.max(w,0.15),full[2]); const h=w/ASP;
  x=Math.min(Math.max(x,full[0]),full[0]+full[2]-w); y=Math.min(Math.max(y,full[1]),full[1]+full[3]-h);
  return [x,y,w,h];
}
function zoomAt(f,cx,cy){
  cancelAnim();
  const p=toSvg(cx,cy), r=rectOf(), w=Math.min(Math.max(cur[2]/f,0.15),full[2]), h=w/ASP;
  setVB(clampVB(p[0]-(cx-r.left)/r.width*w, p[1]-(cy-r.top)/r.height*h, w));
  settleSoon();
}

// ---------- counties, labels, dropdown ----------
DATA.forEach(c=>{
  const p=document.createElementNS(NS,'path'); p._o=c; p.setAttribute('d',c.d); p.setAttribute('class','county');
  p.style.setProperty('--d',(Math.random()*.5).toFixed(2)+'s');
  p.addEventListener('click',()=>{if(!moved)go(c.n,'','')});
  p.addEventListener('mouseleave',()=>tip.style.display='none');
  gC.appendChild(p);
  const cp=document.createElementNS(NS,'path'); cp.setAttribute('d',c.d); $('kclip').appendChild(cp);
  const t=document.createElementNS(NS,'text'); t.setAttribute('x',c.lx); t.setAttribute('y',c.ly); t.setAttribute('class','lab'); t.textContent=c.n;
  gL.appendChild(t);
  const o=document.createElement('option'); o.value=c.n; o.textContent=c.n; selC.appendChild(o);
});

// ---------- selection ----------
function buildHits(){
  hitG.innerHTML='';
  if(!st.c) return;
  const c=county(st.c), s=st.s?c.cons.find(x=>x.n===st.s):null, w=s&&st.w?s.wards.find(x=>x.n===st.w):null;
  let items,nav;
  if(w){items=[w];nav=null;}
  else if(s){items=s.wards;nav=o=>go(st.c,st.s,o.n);}
  else{items=c.cons;nav=o=>go(st.c,o.n,'');}
  items.forEach(o=>{
    const p=document.createElementNS(NS,'path'); p.setAttribute('d',o.d); p.setAttribute('class','hit'+(nav?'':' nc')); p._o=o;
    if(nav) p.addEventListener('click',()=>{if(!moved)nav(o);});
    hitG.appendChild(p);
  });
}
function go(cn,sn,wn){
  st.c=cn; st.s=sn; st.w=wn;
  selC.value=cn;
  const c=cn?county(cn):null;
  if(c){
    const all=[]; c.cons.forEach(x=>x.wards.forEach(y=>all.push([x.n,y.n]))); all.sort((a,b)=>a[1].localeCompare(b[1]));
    selW.innerHTML='<option value="">All wards</option>'+all.map(([a,b])=>`<option value="${esc(a)}|${esc(b)}">${esc(b)} (${esc(a)})</option>`).join('');
    selW.disabled=false; selW.value=wn?sn+'|'+wn:'';
  } else { selW.innerHTML='<option value="">Choose a county first</option>'; selW.disabled=true; }
  const s=c&&sn?c.cons.find(x=>x.n===sn):null;
  const w=s&&wn?s.wards.find(x=>x.n===wn):null;
  resetBtn.hidden=!c;
  selLabel.style.display='none'; selp.setAttribute('d',''); ctx.setAttribute('d','');
  innerEl.setAttribute('d',''); inner2G.textContent=''; ilabels.textContent=''; svg.classList.toggle('only',!!c);
  updCalm();
  if(!c){ clipG.removeAttribute('clip-path'); collectLabels(); animateTo(full.slice()); buildHits(); return; }
  const target=w||s||c;
  if(w){ ctx.setAttribute('d',s.d); selp.setAttribute('d',w.d); }
  else if(s){ ctx.setAttribute('d',c.d); selp.setAttribute('d',s.d); }
  else { selp.setAttribute('d',c.d); }
  // the selected area is shown on its own: a clipPath hides everything outside it (cheaper than a full-extent white mask)
  selLabel.textContent=target.n; selLabel.setAttribute('x',target.lx); selLabel.setAttribute('y',target.ly); selLabel.style.display=w?'block':'none';
  clipP.setAttribute('d',target.d); clipG.setAttribute('clip-path','url(#selclip)');
  // boundaries of the areas inside the selection (constituencies for a county, wards for a constituency)
  innerEl.setAttribute('d', w ? '' : s ? s.wards.map(x=>x.d).join('') : c.cons.map(x=>x.d).join(''));
  if(!w&&!s){                                    // county: wards, one path per constituency, culled to the view
    const fr=document.createDocumentFragment();
    c.cons.forEach(x=>{const p=document.createElementNS(NS,'path'); p.setAttribute('d',x.wards.map(y=>y.d).join('')); p._bb=x.bbox; p._vis=true; fr.appendChild(p);});
    inner2G.appendChild(fr);
  }
  if(!w){
    const fr=document.createDocumentFragment();
    (s?s.wards:c.cons).forEach(o=>{
      const t=document.createElementNS(NS,'text'); t.setAttribute('x',o.lx); t.setAttribute('y',o.ly);
      t.setAttribute('class',s?'lab il wd':'lab il'); t._il=1; t._wd=!!s; t.textContent=o.n; fr.appendChild(t);
    });
    ilabels.appendChild(fr);
  }
  selLabel._wd=1;
  collectLabels();
  animateTo(boxFor(target, w?0.12:s?0.3:0.6));
  buildHits();
  if(!REDUCE.matches&&!svg.classList.contains('calm')){
    const fe=[innerEl,inner2G,ctx,selp,ilabels,selLabel];
    fe.forEach(e=>e.classList.remove('fin')); void svg.getBoundingClientRect(); fe.forEach(e=>e.classList.add('fin'));
  }
}
function updCalm(){ svg.classList.toggle('calm',playing||!!st.s||!!st.w); }

// ---------- parameter / day ----------
PARAMS.forEach((P,i)=>{const o=document.createElement('option');o.value=i;o.textContent=P.name;parSel.appendChild(o);});
for(let k=1;k<=NDAYS;k++){
  const o=document.createElement('option');
  o.value=k; o.textContent=frameLabel(k);
  daySel.appendChild(o);
}
dslide.max=NDAYS; dslide.setAttribute('max',NDAYS);
$('stk').innerHTML=Array.from({length:NDAYS},(_,i)=>'<span>'+(i+1)+'</span>').join('');
// ---------- smooth transitions ----------
let firstPaint=true, legendP=-1;
function swapText(el,txt){
  if(el.textContent===txt) return;
  const apply=()=>{el.textContent=txt;};
  if(playing||firstPaint||REDUCE.matches){apply();return;}
  el.classList.add('fx','fx-out'); clearTimeout(el._t);
  el._t=setTimeout(()=>{apply();el.classList.remove('fx-out');},190);
}
function renderLegend(){
  if(PARAM===legendP) return;
  const lg=document.querySelector('.legend'), idx=legendP=PARAM;
  const apply=()=>{
    const Q=PARAMS[idx];
    $('ltitle').textContent=Q.ltitle;
    $('ramp').innerHTML=Q.colors.map(c=>`<i style="background:${c}"></i>`).join('');
    $('ticks').innerHTML=Q.labels.map((v,j)=>`<span style="left:${Q.frac(j)*100}%${Q.center?';transform:translateX(-50%)':''}">${v}</span>`).join('');
  };
  if(firstPaint||REDUCE.matches||playing){apply();return;}
  lg.classList.add('fx','fx-out'); clearTimeout(lg._t);
  lg._t=setTimeout(()=>{apply();lg.classList.remove('fx-out');},190);
}
// PNGs are turned into blob: URLs once, so swapping a frame never re-parses a ~300 KB data: URI
const imgCache=new Map();
function blobUrl(b64){
  const bin=atob(b64), u=new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++) u[i]=bin.charCodeAt(i);
  return URL.createObjectURL(new Blob([u],{type:'image/png'}));
}
function prep(p,k){
  const key=p*NDAYS+k-1;
  let e=imgCache.get(key);
  if(!e){
    const url=blobUrl(IMGS[p][k-1]), im=new Image(); im.src=url;
    e={url,ready:im.decode?im.decode().catch(()=>{}):Promise.resolve()};
    imgCache.set(key,e);
  }
  return e.ready;
}
const RL=[$('base'),$('base2')]; let rcur=0, rtok=0, rfirst=true, rTimer=0;
function finishFade(){
  clearTimeout(rTimer);
  const a=RL[rcur], b=RL[1-rcur];
  a.style.transition='none'; a.style.opacity='1'; b.style.transition='none'; b.style.opacity='0';
}
async function showRaster(p,k){
  const tok=++rtok;
  await prep(p,k);
  if(tok!==rtok) return;
  const uri=imgCache.get(p*NDAYS+k-1).url, old=RL[rcur];
  const iv=+speedSel.value||750, fade=!st.c&&!(playing&&iv<400);   // cross-fade only on the national view; zoomed views swap directly
  if(rfirst||REDUCE.matches||!fade){ rfirst=false; finishFade(); old.setAttribute('href',uri); }
  else if(old.getAttribute('href')!==uri){
    finishFade();
    const n=RL[1-rcur];
    n.style.transition='none'; n.style.opacity='0'; n.setAttribute('href',uri);
    old.parentNode.appendChild(n);
    void n.getBoundingClientRect();
    const dur=Math.min(260,Math.max(80,Math.round(iv*0.35)));
    n.style.transition='opacity '+dur+'ms ease'; n.style.opacity='1';
    rcur=1-rcur; rTimer=setTimeout(finishFade,dur+20);
  }
  prep(p,k%NDAYS+1);
}

// Day change: raster, legend, text and value-grid lookups only. No DOM rebuilds, no per-area stat rewrites
// (tip text is computed on hover from the packed stats; hit areas are rebuilt only when the selection changes).
function setDay(k){
  DAY=k; daySel.value=k; parSel.value=PARAM;
  const P=PARAMS[PARAM];
  showRaster(PARAM,k);
  svg.dataset.fx=P.fx;
  const cv=(P.cov||[])[k-1]; let cn='';
  if(cv!=null&&cv<0.001) cn=' · No data for this frame';
  else if(cv!=null&&cv<0.97) cn=` · Data covers only ${Math.round(cv*100)}% of the map`;
  swapText($('sub'),frameLabel(k)+' · Kenya / East Africa WRF forecast'+cn);
  swapText($('h1'),P.title);
  renderLegend();
  const dl=frameLabel(k);
  swapText($('dlab'),dl); dslide.value=k; dslide.setAttribute('aria-valuetext',dl);
  document.title=`${P.title} – Kenya WRF`;
  gridArr=gridsP[PARAM][k-1]||null;
  auxArr=(gridsAux[PARAM]||[])[k-1]||null;
}
function updatePBar(day,frac=0){
  const den=Math.max(1,NDAYS-1); const pos=Math.min(1,Math.max(0,((day-1)+Math.min(1,Math.max(0,frac)))/den));
  pfill.style.transform='scaleX('+pos.toFixed(4)+')';
}
daySel.addEventListener('change',()=>{setDay(+daySel.value);if(playing)restartTimer();else updatePBar(+daySel.value,0);});
parSel.addEventListener('change',()=>{PARAM=+parSel.value;setDay(DAY);updatePBar(DAY,0);if(playing){restartTimer();for(let d=1;d<=NDAYS;d++)prep(PARAM,d);}else updatePBar(DAY,0);});
dslide.addEventListener('input',()=>{setDay(+dslide.value);if(playing)restartTimer();else updatePBar(+dslide.value,0);});
$('prev').addEventListener('click',()=>{setDay((DAY+NDAYS-2)%NDAYS+1);if(playing)restartTimer();else updatePBar(DAY,0);});
$('next').addEventListener('click',()=>{setDay(DAY%NDAYS+1);if(playing)restartTimer();else updatePBar(DAY,0);});
speedSel.addEventListener('change',()=>{if(playing)tStart=performance.now();});

// ---------- play / pause loop ----------
function restartTimer(){tStart=performance.now();updatePBar(DAY,0);}
function tick(now){
  if(!playing) return;
  const iv=+speedSel.value||750;
  const elapsed=now-tStart;
  const k=elapsed/iv;
  if(k>=1){
    const nextDay=DAY%NDAYS+1;
    setDay(nextDay);
    tStart=now;
    updatePBar(nextDay,0);
  } else {
    updatePBar(DAY,k);
  }
  raf=requestAnimationFrame(tick);
}
function setPlaying(on){
  if(on&&REDUCE.matches) on=false;
  playing=on; cancelAnimationFrame(raf); updCalm();
  playBtn.innerHTML=on?'&#10074;&#10074; Pause':'&#9654; Play';
  playBtn.setAttribute('aria-label',on?'Pause forecast loop (Space)':'Play forecast loop (Space)');
  playBtn.setAttribute('aria-pressed',on?'true':'false');
  if(on){
    svg.classList.remove('intro');
    for(let d=1;d<=NDAYS;d++)prep(PARAM,d);
    restartTimer();
    raf=requestAnimationFrame(tick);
  } else {
    updatePBar(DAY,0);
  }
}
playBtn.addEventListener('click',()=>setPlaying(!playing));
document.addEventListener('visibilitychange',()=>{if(playing)restartTimer();});
function applyReduce(){
  if(REDUCE.matches){
    setPlaying(false); playBtn.disabled=true; speedSel.disabled=true; fxBtn.disabled=true;
    setFx(false);
    playBtn.title='Autoplay is off (reduced motion). Use the arrows or slider.';
  }else{playBtn.disabled=false;speedSel.disabled=false;fxBtn.disabled=false;playBtn.title='';}
}
function setFx(on){
  svg.classList.toggle('nofx', !on);
  fxBtn.setAttribute('aria-pressed', on?'true':'false');
  fxBtn.textContent='Effects: '+(on?'On':'Off');
  if(!on) svg.classList.remove('intro');
}
fxBtn.addEventListener('click',()=>setFx(svg.classList.contains('nofx')));
if(REDUCE.addEventListener) REDUCE.addEventListener('change',applyReduce);
else if(REDUCE.addListener) REDUCE.addListener(applyReduce);

// ---------- value under the pointer ----------
async function inflate(b64){
  const bin=atob(b64), u=new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++) u[i]=bin.charCodeAt(i);
  const ab=await new Response(new Blob([u]).stream().pipeThrough(new DecompressionStream('deflate'))).arrayBuffer();
  return new Uint16Array(ab);
}
const COMPASS=['N','NNE','NE','ENE','E','ESE','SE','SSE','S','SSW','SW','WSW','W','WNW','NW','NNW'];
function valueAt(lon,lat){
  if(!gridArr) return null;
  const i=Math.round((lon-GRID.x0)/GRID.dx), j=Math.round((lat-GRID.y0)/GRID.dy);
  if(i<0||j<0||i>=GRID.nx||j>=GRID.ny) return null;
  const v=gridArr[j*GRID.nx+i];
  if(v===65535) return null;
  const P=PARAMS[PARAM], out={v:v/P.scale-P.off};
  if(auxArr){const a=auxArr[j*GRID.nx+i]; if(a!==65535){out.dir=a/10;}}
  return out;
}
Promise.all([Promise.all(GRID_P.map(r=>Promise.all(r.map(inflate)))),
             Promise.all(Object.keys(GRID_AUX).map(p=>Promise.all(GRID_AUX[p].map(inflate)).then(a=>[p,a])))]).then(([a,x])=>{
  a.forEach((r,p)=>r.forEach((g,d)=>{gridsP[p][d]=g;}));
  x.forEach(([p,r])=>{gridsAux[p]=r;});
  gridArr=gridsP[PARAM][DAY-1]; auxArr=(gridsAux[PARAM]||[])[DAY-1]||null;
}).catch(()=>{});

// ---------- interaction ----------
const ctr=()=>{const r=rectOf();return [r.left+r.width/2,r.top+r.height/2];};
$('zin').addEventListener('click',()=>zoomAt(1.6,...ctr()));
$('zout').addEventListener('click',()=>zoomAt(1/1.6,...ctr()));
$('zhome').addEventListener('click',()=>go(st.c,st.s,st.w));
svg.addEventListener('wheel',e=>{
  if(e.deltaY>0&&cur[2]>=full[2]-1e-6) return;
  e.preventDefault(); zoomAt(Math.exp(-e.deltaY*0.0015),e.clientX,e.clientY);
},{passive:false});
const pts=()=>[...ptrs.values()];
svg.addEventListener('pointerdown',e=>{
  if(e.pointerType==='mouse'&&e.button!==0) return;
  ptrs.set(e.pointerId,{x:e.clientX,y:e.clientY}); moved=false;
  if(ptrs.size===2){const [a,b]=pts(); lastDist=Math.hypot(a.x-b.x,a.y-b.y);}
});
addEventListener('pointermove',e=>{
  const p=ptrs.get(e.pointerId); if(!p) return;
  if(ptrs.size===1){
    const dx=e.clientX-p.x, dy=e.clientY-p.y;
    if(!moved&&Math.hypot(dx,dy)<5) return;
    moved=true; cancelAnim(); svg.classList.add('busy'); svg.style.cursor='grabbing'; tip.style.display='none';
    const r=rectOf(); setVB(clampVB(cur[0]-dx/r.width*cur[2],cur[1]-dy/r.height*cur[3],cur[2])); settleSoon();
    p.x=e.clientX; p.y=e.clientY;
  }else if(ptrs.size===2){
    p.x=e.clientX; p.y=e.clientY;
    const [a,b]=pts(), d=Math.hypot(a.x-b.x,a.y-b.y);
    if(lastDist) zoomAt(d/lastDist,(a.x+b.x)/2,(a.y+b.y)/2);
    lastDist=d; moved=true;
  }
});
const endPtr=e=>{ptrs.delete(e.pointerId);lastDist=0;if(!ptrs.size)svg.classList.remove('busy');updTouch();};
addEventListener('pointerup',endPtr); addEventListener('pointercancel',endPtr);
svg.addEventListener('pointermove',e=>{
  if(ptrs.size&&moved){tip.style.display='none';return;}
  const only=svg.classList.contains('only'), tt=e.target._o?tipText(e.target._o):null;
  if(only&&!tt){tip.style.display='none';return;}
  const [x,y]=toSvg(e.clientX,e.clientY), r=valueAt(x,-y), P=PARAMS[PARAM];
  const dirTxt=r&&r.dir!=null?` (from ${Math.round(r.dir)}° ${COMPASS[Math.round(r.dir/22.5)%16]})`:'';
  const html=(tt?esc(tt)+'<br>':'')+(r==null?'':`${P.here}: ${U(r.v,P)}${dirTxt}`);
  if(!html){tip.style.display='none';return;}
  tip.innerHTML=html; tip.style.display='block'; tip.style.left=(e.clientX+14)+'px'; tip.style.top=(e.clientY+14)+'px';
});
svg.addEventListener('pointerleave',()=>{tip.style.display='none';});
selC.addEventListener('change',()=>go(selC.value,'',''));
selW.addEventListener('change',()=>{
  if(!selW.value){go(st.c,'','');return;}
  const [a,b]=selW.value.split('|'); go(st.c,a,b);
});
resetBtn.addEventListener('click',()=>go('','',''));
addEventListener('resize',sizeLabelsSoon);
addEventListener('keydown',e=>{
  const isInput=['INPUT','SELECT','TEXTAREA','BUTTON'].includes(document.activeElement?.tagName);
  if(e.key===' '&&!isInput){
    e.preventDefault();
    setPlaying(!playing);
  }else if(e.key==='ArrowLeft'&&!isInput){
    e.preventDefault();
    setDay((DAY+NDAYS-2)%NDAYS+1);
    if(playing)restartTimer();else updatePBar(DAY,0);
  }else if(e.key==='ArrowRight'&&!isInput){
    e.preventDefault();
    setDay(DAY%NDAYS+1);
    if(playing)restartTimer();else updatePBar(DAY,0);
  }else if(e.key==='Escape'&&st.c){
    go('','','');
  }
});

(function initFx(){
  const x=META.x0-.5, y=META.y0-.5, w=META.w+1, h=META.h+1;
  [['rainrect',x,y,w,h],['glowrect',META.x0,META.y0,META.w,META.h]].forEach(([id,a,b,c,d])=>{
    const r=$(id); r.setAttribute('x',a); r.setAttribute('y',b); r.setAttribute('width',c); r.setAttribute('height',d);
  });
  const sw=$('sweeprect'); sw.setAttribute('x',META.x0-2); sw.setAttribute('y',META.y0); sw.setAttribute('width',2); sw.setAttribute('height',META.h);
  svg.style.setProperty('--sw',META.w+'px');
})();
applyReduce();
if(!REDUCE.matches){svg.classList.add('intro');setTimeout(()=>svg.classList.remove('intro'),2600);}
collectLabels(); sizeLabels(); updTouch(); setDay(1); firstPaint=false;
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
