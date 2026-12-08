#!/usr/bin/env python3
"""
kenya_meteorological_gif_visualizer.py
======================================
Creates animated GIF-based meteorological visualizations for Kenya from WRF NetCDF files.
Generates interactive HTML dashboard with GIF animations, county/ward navigation.

Output structure:
    gif_outputs/       - Animated GIF files per meteorological variable
    html_output/       - Interactive HTML dashboard
    cache/             - GADM boundary data cache

Usage:
    python kenya_meteorological_gif_visualizer.py --nc wrf_20261028T03Z.nc
    python kenya_meteorological_gif_visualizer.py --nc wrf_20261028T03Z.nc --out-dir ./my_output --fps 3
    python kenya_meteorological_gif_visualizer.py --nc wrf_weekly_20261104T06Z.nc --mode weekly
"""
import argparse, base64, io, json, math, re, sys, time, urllib.request, zipfile, zlib
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
import cartopy.crs as ccrs
from scipy.ndimage import zoom as ndzoom
from PIL import Image
import shapely
from shapely import STRtree
from shapely.geometry import shape, box, Polygon
from shapely.ops import unary_union

# ======================================================================
# SETTINGS & CONSTANTS
# ======================================================================
# GADM URLs for Kenya and neighboring countries (East Africa)
GADM_URL = "https://geodata.ucdavis.edu/gadm/gadm4.1/json/gadm41_{iso}_{lvl}.json.zip"

# East African countries bordering Kenya + Kenya itself
EAST_AFRICA_COUNTRIES = {
    "KEN": "Kenya",
    "TZA": "Tanzania",
    "UGA": "Uganda",
    "SSD": "South Sudan",
    "ETH": "Ethiopia",
    "SOM": "Somalia"
}

WATER = "#00A0FF"
UPSAMPLE = 8
RAIN_DPI, TEMP_DPI, NEW_DPI = 280, 240, 200

RAIN_LEVELS = [1, 5, 10, 15, 20, 25, 30, 35, 40, 50, 60, 70, 80, 100]
RAIN_COLORS = ["#40f300", "#36bf06", "#2baf2a", "#1b8f19", "#ccebff", "#b4dbff", "#8ec3e6",
               "#47a6e6", "#2582c1", "#ffc800", "#ffa500", "#ef7000", "#f00000"]
RAIN_OVER = "#570000"

TEMP_LEVELS = [5, 10, 15, 20, 25, 30, 35, 40, 45]
TEMP_COLORS = ["#a000c8", "#4a12cf", "#0973e8", "#00c8c8", "#00d55d",
               "#6be321", "#e6dc32", "#e9a02b", "#e34c31", "#ad005d"]

EAT_HOURS = 3

# Variable registry - matches original script's REGISTRY
REGISTRY = [
    dict(key="rain", col="rain", needs=["rain"], name="Precipitation", title="Precipitation Forecast",
         unit="mm", usfx=" mm", ltitle="Precipitation (mm)", ext="max", dec=1,
         levels=RAIN_LEVELS, colors=RAIN_COLORS, under=None, over=RAIN_OVER, legend="edges",
         landmask=False, fill=0.0, clip=(0, None), off=0, scale=10, dpi=RAIN_DPI, ncolors=64, fx="rain"),
    dict(key="tmax", col="tmax", needs=["tmax"], name="Maximum Temperature", title="Maximum Temperature Forecast",
         unit="C", usfx="°C", ltitle="Maximum temperature (°C)", ext="max", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="tmin", col="tmin", needs=["tmin"], name="Minimum Temperature", title="Minimum Temperature Forecast",
         unit="C", usfx="°C", ltitle="Minimum temperature (°C)", ext="min", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="t2", col="t2", needs=["t2"], name="2 m Air Temperature", title="2 m Air Temperature Forecast",
         unit="C", usfx="°C", ltitle="2 m air temperature (°C)", ext="max", dec=1,
         levels=TEMP_LEVELS, colors=TEMP_COLORS[1:-1], under=TEMP_COLORS[0], over=TEMP_COLORS[-1], legend="open",
         landmask=True, fill=20.0, clip=None, off=10, scale=10, dpi=TEMP_DPI, ncolors=64, fx="temp"),
    dict(key="cloud", col="cloud", needs=["cloud"], name="Cloud Cover", title="Cloud Cover Forecast",
         unit="%", usfx="%", ltitle="Cloud cover (%)", ext="max", dec=0,
         levels=[10, 20, 30, 40, 50, 60, 70, 80, 90], colors=None, under=None, over=None, legend="open",
         landmask=True, fill=None, clip=(0, 100), off=0, scale=100, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="msl", col="msl", needs=["msl"], name="Mean Sea Level Pressure", title="Mean Sea Level Pressure Forecast",
         unit="hPa", usfx=" hPa", ltitle="Mean sea level pressure (hPa)", ext="max", dec=0,
         levels=[1000, 1005, 1010, 1015, 1020, 1025, 1030, 1035], colors=None, under=None, over=None, legend="open",
         landmask=False, fill=None, clip=None, off=0, scale=50, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="wind", col="wspd", needs=["wspd"], name="10 m Wind Speed", title="10 m Wind Speed Forecast",
         unit="m/s", usfx=" m/s", ltitle="Wind speed at 10 m (m/s)", ext="max", dec=1,
         levels=[1, 2, 3, 4, 5, 6, 8, 10, 12, 15], colors=None, under=None, over=None, legend="open",
         landmask=True, fill=None, clip=(0, None), off=0, scale=100, dpi=NEW_DPI, ncolors=32, fx="", aux="wdir"),
    dict(key="psfc", col="psfc", needs=["psfc"], name="Surface Pressure", title="Surface Pressure Forecast",
         unit="hPa", usfx=" hPa", ltitle="Surface air pressure (hPa)", ext="max", dec=0,
         levels=[600, 650, 700, 750, 800, 850, 900, 950, 1000], colors=None, under=None, over=None, legend="open",
         landmask=False, fill=None, clip=None, off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="swdown", col="swdown", needs=["swdown"], name="Downward Shortwave Radiation", title="Downward Shortwave Radiation Forecast",
         unit="W/m2", usfx=" W/m²", ltitle="Downward shortwave radiation (W/m²)", ext="max", dec=0,
         levels=[50, 100, 150, 200, 250, 300, 350, 400, 500, 600], colors=None, under=None, over=None, legend="open",
         landmask=False, fill=None, clip=(0, None), off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="olr", col="olr", needs=["olr"], name="Outgoing Longwave Radiation", title="Outgoing Longwave Radiation Forecast",
         unit="W/m2", usfx=" W/m²", ltitle="Outgoing longwave radiation (W/m²)", ext="max", dec=0,
         levels=[180, 200, 220, 240, 260, 280, 300, 320], colors=None, under=None, over=None, legend="open",
         landmask=False, fill=None, clip=(0, None), off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
]

# Colormap ramp helper
def ramp(name, n, lo=0.0, hi=1.0):
    cm = plt.get_cmap(name)
    return [matplotlib.colors.to_hex(cm(v)) for v in np.linspace(lo, hi, n)]

# Pre-compute colors for parameters using ramp()
for P in REGISTRY:
    if P["colors"] is None:
        if P["key"] == "cloud":
            P["colors"] = ramp("Blues", 11, 0.0, 1.0)[1:-1]
            P["under"] = ramp("Blues", 11, 0.0, 1.0)[0]
            P["over"] = ramp("Blues", 11, 0.0, 1.0)[-1]
        elif P["key"] == "msl":
            P["colors"] = ramp("viridis", 9)
            P["under"] = ramp("viridis", 9)[0]
            P["over"] = ramp("viridis", 9)[-1]
        elif P["key"] == "wind":
            P["colors"] = ramp("PuRd", 11, 0.08, 1.0)[1:-1]
            P["under"] = ramp("PuRd", 11, 0.08, 1.0)[0]
            P["over"] = ramp("PuRd", 11, 0.08, 1.0)[-1]
        elif P["key"] == "psfc":
            P["colors"] = ramp("plasma", 10)
            P["under"] = ramp("plasma", 10)[0]
            P["over"] = ramp("plasma", 10)[-1]
        elif P["key"] == "swdown":
            P["colors"] = ramp("YlOrRd", 11, 0.05, 1.0)[1:-1]
            P["under"] = ramp("YlOrRd", 11, 0.05, 1.0)[0]
            P["over"] = ramp("YlOrRd", 11, 0.05, 1.0)[-1]
        elif P["key"] == "olr":
            P["colors"] = ramp("viridis", 9)
            P["under"] = ramp("viridis", 9)[0]
            P["over"] = ramp("viridis", 9)[-1]

RAIN_LEVELS_PERIOD = {"weekly": [2, 5, 10, 20, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300],
                      "monthly": [5, 10, 25, 50, 75, 100, 150, 200, 250, 300, 400, 500, 600, 800]}

# Variable aliases - matches original
ALIASES = {
    "rain":   ["rain", "tp", "precip", "precipitation", "prec", "pr", "prcp", "pcp", "apcp", "rainfall",
               "total_precipitation", "tot_precip"],
    "rainnc": ["rainnc"],
    "rainc":  ["rainc"],
    "t2":     ["t2", "t2m", "2t", "temp2", "temp2m", "temp_2m", "t_2m", "temperature_2m", "tas", "air_temperature"],
    "tmax":   ["tmax", "t2max", "tasmax", "mx2t", "tmax2m", "maxtemp"],
    "tmin":   ["tmin", "t2min", "tasmin", "mn2t", "tmin2m", "mintemp"],
    "cloud":  ["cloud", "tcc", "clouds", "cloudcover", "cloud_cover", "cldfra", "cldfrac", "clt", "total_cloud_cover"],
    "msl":    ["msl", "mslp", "slp", "psl", "pmsl", "mean_sea_level_pressure"],
    "psfc":   ["psfc", "sp", "ps", "surface_pressure", "sfcp"],
    "u10":    ["u10", "u10m", "10u", "uas", "u_10m"],
    "v10":    ["v10", "v10m", "10v", "vas", "v_10m"],
    "wspd":   ["ws10", "wspd10", "wspd", "ws", "wind_speed", "windspeed", "wind10", "sfcwind", "si10",
               "wind_speed_10m", "ws10m", "wspd_10m"],
    "swdown": ["swdown", "rsds", "swdnb", "sw_down", "swdown_sfc"],
    "olr":    ["olr", "rlut"],
    "d2m":    ["d2m", "2d", "td2", "dewpoint_2m", "dew_point"],
    "pblh":   ["pblh", "hpbl", "blh"],
    "vegfra": ["vegfra", "vegfrac"],
}
ALIAS_LOOKUP = {n: k for k, names in ALIASES.items() for n in names}
NOT_USED_LABEL = {"d2m": "2 m dew point", "pblh": "boundary-layer height", "vegfra": "vegetation fraction"}
AGG_NORM = {"mean": "mean", "avg": "mean", "average": "mean", "sum": "sum", "total": "sum",
            "max": "max", "maximum": "max", "min": "min", "minimum": "min"}
SUFFIX_RE = re.compile(r"^(?P<base>.+?)[_.\-]?(?P<agg>mean|avg|average|sum|total|maximum|minimum|max|min)$")
AGG_WORD = {"sum": "total", "max": "maximum", "min": "minimum", "mean": "mean"}

FREQ_RANK = {"hourly": 0, "daily": 1, "weekly": 2, "monthly": 3}
FREQ_NOMINAL_DAYS = {"hourly": 1 / 24, "daily": 1.0, "weekly": 7.0, "monthly": 30.4}
MODE_CHOICES = ["auto", "hourly", "daily", "weekly", "monthly"]
_HINTS = [("weekly", r"^(weekly|week|wk|1w|7d|7day|7days)$"),
          ("monthly", r"^(monthly|month|mon|mth|1m|1mon)$"),
          ("daily", r"^(daily|day|1d|1day)$"),
          ("hourly", r"^(hourly|hour|hr|hrly|\d+h|\d+hr|\d+hourly)$")]

_COORD_NAMES = {"time": ("time", "valid_time", "xtime"),
                "lat": ("lat", "latitude", "xlat", "nav_lat", "lats"),
                "lon": ("lon", "longitude", "xlong", "nav_lon", "lons", "long")}

NOUNS = {"rain": ("Precipitation", "precipitation"), "tmax": ("Temperature", "temperature"),
         "tmin": ("Temperature", "temperature"), "t2": ("2 m Air Temperature", "2 m air temperature"),
         "cloud": ("Cloud Cover", "cloud cover"), "msl": ("Mean Sea Level Pressure", "mean sea level pressure"),
         "wind": ("10 m Wind Speed", "10 m wind speed"), "psfc": ("Surface Pressure", "surface pressure"),
         "swdown": ("Downward Shortwave Radiation", "downward shortwave radiation"),
         "olr": ("Outgoing Longwave Radiation", "outgoing longwave radiation")}

NICE = lambda n: re.sub(r"(?<=[a-z\.])(?=[A-Z])", " ", n).strip()

# ======================================================================
# UTILITIES
# ======================================================================
def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

def parse_name(name):
    low = name.lower()
    if low in ALIAS_LOOKUP:
        return ALIAS_LOOKUP[low], None
    m = SUFFIX_RE.match(low)
    if m and m.group("base") in ALIAS_LOOKUP:
        return ALIAS_LOOKUP[m.group("base")], AGG_NORM[m.group("agg")]
    return None, None

def accepted_names(col):
    key = {"wspd": "wspd"}.get(col, col)
    names = ALIASES.get(key, [col])
    return ", ".join(names[:7]) + (", ..." if len(names) > 7 else "")

def classify_days(d):
    if d <= 0.5 + 1e-6: return "hourly"
    if d < 1.5: return "daily"
    if 5 <= d <= 9: return "weekly"
    if 25 <= d <= 35: return "monthly"
    return "custom"

def hint_from_text(text):
    for tok in re.split(r"[^a-z0-9]+", str(text).lower()):
        for freq, rx in _HINTS:
            if re.match(rx, tok): return freq
    return None

def _to_datetimes(values):
    v = np.asarray(values)
    if np.issubdtype(v.dtype, np.datetime64):
        return pd.DatetimeIndex(v.ravel())
    try:
        return pd.DatetimeIndex([pd.Timestamp(t.year, t.month, t.day, getattr(t, "hour", 0),
                                              getattr(t, "minute", 0), getattr(t, "second", 0)) for t in v.ravel()])
    except Exception:
        sys.exit("the time coordinate could not be decoded to calendar dates")

def _read_bounds(ds, n, notes):
    tv = ds["time"]
    name = tv.attrs.get("bounds") or tv.encoding.get("bounds")
    if not name or name not in ds.variables:
        name = next((v for v in ds.variables if str(v).lower() in ("time_bnds", "time_bounds", "time_bnd", "tbnds")), None)
    if not name: return None
    b = ds[name]
    if b.size != 2 * n: return None
    if not np.issubdtype(b.dtype, np.datetime64):
        units = tv.encoding.get("units") or tv.attrs.get("units")
        try:
            dec = xr.coding.times.decode_cf_datetime(np.asarray(b.values).ravel(), units,
                                                     tv.encoding.get("calendar") or tv.attrs.get("calendar", "standard"))
            b = xr.DataArray(np.asarray(dec).reshape(b.shape))
        except Exception:
            notes.append(f"{name} present but not decodable as dates - ignored")
            return None
    arr = _to_datetimes(b.values.ravel()).values.reshape(n, 2)
    notes.append(f"time bounds read from '{name}'")
    return pd.DatetimeIndex(arr[:, 0]), pd.DatetimeIndex(arr[:, 1])

def detect_frequency(ds, times, path, notes):
    n = len(times)
    bnds = _read_bounds(ds, n, notes)
    det = dict(bounds=bnds, reliable=True)
    name_hint = hint_from_text(path.stem)
    if bnds is not None:
        w = float(np.median((bnds[1] - bnds[0]) / pd.Timedelta(days=1)))
        if w > 0:
            det.update(days=w, freq=classify_days(w), source=f"time_bnds interval of {w:.3g} day(s)")
            return det
    if n >= 2:
        dt = np.diff(times.values).astype("timedelta64[s]").astype(float) / 86400.0
        dt = dt[dt > 0]
        if dt.size:
            d = float(np.median(dt))
            step = f"{d * 24:.3g} h" if d < 1 else f"{d:.3g} day(s)"
            det.update(days=d, freq=classify_days(d), source=f"time spacing of {step} over {n} steps")
            if name_hint and name_hint != det["freq"]:
                notes.append(f"file name suggests '{name_hint}' but time axis says '{det['freq']}'")
            return det
    det["reliable"] = False
    for key in ("frequency", "time_coverage_resolution", "time_resolution", "temporal_resolution",
                "time_aggregation", "aggregation", "title"):
        h = hint_from_text(ds.attrs.get(key, ""))
        if h:
            det.update(freq=h, days=FREQ_NOMINAL_DAYS[h], source=f"global attribute '{key}'")
            return det
    if name_hint:
        det.update(freq=name_hint, days=FREQ_NOMINAL_DAYS[name_hint], source=f"file name ('{name_hint}')")
        return det
    det.update(freq="daily", days=1.0, source="no time_bnds, one time step - assuming daily")
    return det

def _period_edges(i, times, bnds, freq, days):
    if bnds is not None:
        return bnds[0][i], bnds[1][i]
    t = times[i]
    if freq == "monthly":
        s = pd.Timestamp(t.year, t.month, 1)
        return s, s + pd.offsets.MonthBegin(1)
    return t, t + pd.Timedelta(days=days)

def _period_label(freq, s, e, days):
    span = (e - s) / pd.Timedelta(days=1)
    d0 = s.normalize()
    nd = int(round(span))
    d1 = d0 + pd.Timedelta(days=nd - 1) if nd >= 1 and abs(span - nd) < 0.15 else (e - pd.Timedelta(seconds=1)).normalize()
    if d1 < d0: d1 = d0
    if freq == "daily":
        return d0.strftime("%a %d %b") + " (EAT day)"
    if freq == "weekly":
        return f"Week {d0:%d %b} - {d1:%d %b %Y} (EAT)"
    if freq == "monthly":
        mid = s + (e - s) / 2
        return f"{mid:%B %Y} (monthly, EAT)"
    return f"{d0:%d %b} - {d1:%d %b %Y} ({span:.3g}-day, EAT)"

def _to_celsius(arr, units=""):
    a = np.asarray(arr, dtype=np.float64)
    u = str(units).strip().lower()
    if u in ("k", "kelvin"): return a - 273.15
    if u in ("c", "degc", "deg_c", "celsius", "degree_celsius", "degrees_celsius", "degrees_c"): return a
    return a - 273.15 if np.nanmedian(a) > 150 else a

def _to_hpa(arr, units=""):
    a = np.asarray(arr, dtype=np.float64)
    u = str(units).strip().lower()
    if u in ("hpa", "mb", "mbar", "millibar", "millibars"): return a
    if u == "pa": return a / 100.0
    return a / 100.0 if np.nanmedian(a) > 2000 else a

def _cloud_pct(arr):
    a = np.asarray(arr, dtype=np.float64)
    return np.clip(a * (100.0 if np.nanmax(a) <= 1.5 else 1.0), 0, 100)

def _frame_df(lons, lats, fields):
    LON, LAT = np.meshgrid(lons, lats)
    data = {"lon": LON.ravel(order="C"), "lat": LAT.ravel(order="C")}
    for k, z in fields.items():
        data[k] = np.asarray(z, dtype=np.float64).ravel(order="C")
    return pd.DataFrame(data)

def _normalise_coords(ds, path):
    for target, names in _COORD_NAMES.items():
        if target in ds.variables: continue
        found = next((v for v in ds.variables if str(v).lower() in names), None)
        if found is None:
            if target == "time" and not any(d.lower() == "time" for d in ds.dims):
                sys.exit(f"{path}: missing coordinate 'time'")
            if target != "time":
                sys.exit(f"{path}: missing coordinate '{target}'")
            found = next(d for d in ds.dims if d.lower() == "time")
        if found in ds.variables and ds[found].ndim > 1:
            sys.exit(f"{path}: '{found}' is {ds[found].ndim}-D (curvilinear grid not supported)")
        if found in ds.dims or found not in ds.variables:
            ds = ds.rename({found: target})
        else:
            dim = ds[found].dims[0]
            ds = ds.set_coords(found).swap_dims({dim: found}).rename({found: target})
    return ds.sortby("lat")

def _std(ds, name):
    da = ds[name]
    for d in [d for d in da.dims if d not in ("time", "lat", "lon")]:
        da = da.isel({d: 0})
    if "time" not in da.dims:
        da = da.expand_dims("time")
    return da.transpose("time", "lat", "lon").astype("float64")

def _units(ds, spec):
    v = spec if isinstance(spec, str) else spec[0]
    return str(ds[v].attrs.get("units", ""))

def _pick(cands, canon, order, exclude=()):
    best = None
    for v, a in cands.get(canon, []):
        if a in exclude: continue
        r = order.index(a) if a in order else len(order)
        if best is None or r < best[0]:
            best = (r, v, a)
    return None if best is None else (best[1], best[2])

def resolve_variables(ds, sub_daily, notes):
    cands, unmatched = {}, []
    for v in ds.data_vars:
        da = ds[v]
        if not {"lat", "lon"} <= set(da.dims): continue
        if "time" not in da.dims and ds.sizes.get("time", 1) != 1: continue
        canon, agg = parse_name(str(v))
        if canon:
            cands.setdefault(canon, []).append((str(v), agg))
        else:
            unmatched.append(str(v))
    gen = [None, "mean"] if sub_daily else ["mean", None]
    res = {}

    def put(col, canon, order, exclude=()):
        p = _pick(cands, canon, order, exclude)
        if p:
            res[col] = dict(var=p[0], agg=p[1], canon=canon)

    put("rain", "rain", [None, "sum"] if sub_daily else ["sum", None])
    if "rain" not in res and "rainnc" in cands:
        names = tuple([cands["rainnc"][0][0]] + ([cands["rainc"][0][0]] if "rainc" in cands else []))
        res["rain"] = dict(var=names, agg=None, canon="rainnc", cumulative=True)
    put("t2", "t2", gen, exclude=("max", "min", "sum"))
    put("tmax", "tmax", ["max", None, "mean"])
    if "tmax" not in res: put("tmax", "t2", ["max"], exclude=(None, "mean", "min", "sum"))
    put("tmin", "tmin", ["min", None, "mean"])
    if "tmin" not in res: put("tmin", "t2", ["min"], exclude=(None, "mean", "max", "sum"))
    for col in ("cloud", "msl", "psfc", "swdown", "olr"):
        put(col, col, gen)
    put("u10", "u10", gen, exclude=("max", "min", "sum"))
    put("v10", "v10", gen, exclude=("max", "min", "sum"))
    put("wspd", "wspd", gen)

    used = set()
    for r in res.values():
        used.update([r["var"]] if isinstance(r["var"], str) else r["var"])
    unused = []
    for canon, lst in cands.items():
        for v, a in lst:
            if v not in used:
                why = NOT_USED_LABEL.get(canon)
                unused.append(f"{v} ({why + ': no parameter defined' if why else 'another variable was preferred for ' + canon})")
    unused += [f"{v} (name not recognised)" for v in unmatched]
    return res, unused

def _is_cumulative(da):
    if da.sizes["time"] < 2: return None
    m = np.asarray(da.mean(dim=("lat", "lon")).values, dtype=np.float64)
    d = np.diff(m)
    tol = 1e-6 + 1e-3 * np.nanmax(np.abs(m))
    return bool(np.all(d >= -tol) and m[-1] > m[0] + tol)

def _wind_dir(uu, vv):
    return (270.0 - np.degrees(np.arctan2(vv, uu))) % 360.0

# ======================================================================
# CORE DATA LOADING
# ======================================================================
def load_wrf_frames(nc_path, hourly=False, stride=3, mode="auto"):
    """Load NetCDF and return per-frame data tables."""
    notes = []
    path = Path(nc_path)
    if not path.exists():
        sys.exit(f"NetCDF not found: {path}")
    ds = xr.open_dataset(path)
    ds = _normalise_coords(ds, path)
    lats = np.asarray(ds["lat"].values, dtype=np.float64)
    lons = np.asarray(ds["lon"].values, dtype=np.float64)
    times = _to_datetimes(np.atleast_1d(ds["time"].values))
    nt = len(times)
    eat = times + pd.Timedelta(hours=EAT_HOURS)
    notes.append(f"opened {path.name}: time={nt} lat={len(lats)} lon={len(lons)}")
    notes.append(f"variables: {', '.join(sorted(map(str, ds.data_vars)))}")
    if "forecast_reference_time" in ds.variables:
        try:
            frt = _to_datetimes(np.atleast_1d(ds["forecast_reference_time"].values))[0]
            notes.append(f"forecast reference time: {frt:%Y-%m-%d %H:%M} UTC")
        except Exception:
            pass

    det = detect_frequency(ds, times, path, notes)
    notes.append(f"detected frequency: {det['freq']} ({det['source']})")
    in_freq, step_days, bnds = det["freq"], det["days"], det["bounds"]
    ov = (mode or "auto").lower()
    if ov != "auto":
        if not det["reliable"]:
            in_freq, step_days = ov, FREQ_NOMINAL_DAYS[ov]
            det["source"] = "--mode override"
            notes.append(f"--mode {ov}: from command line")
        elif ov != in_freq:
            notes.append(f"--mode {ov}: requested; file has {in_freq}")
    sub_daily = in_freq == "hourly"
    if sub_daily:
        out_freq = ov if ov != "auto" else ("hourly" if hourly else "daily")
        if hourly and ov in ("daily", "weekly", "monthly"):
            notes.append(f"--hourly ignored because --mode {ov} given")
    else:
        out_freq = in_freq
        if hourly:
            notes.append(f"--hourly ignored: file is {in_freq}, not sub-daily")
        if ov != "auto" and ov != in_freq and det["reliable"]:
            notes.append(f"showing one frame per {in_freq} step")

    res, unused = resolve_variables(ds, sub_daily, notes)
    agg = {}

    def describe(col):
        r = res[col]
        v = r["var"] if isinstance(r["var"], str) else "'+'".join(r["var"])
        return f"'{v}'" + (f" ({r['agg']} over period)" if r["agg"] else "")

    have_uv, have_ws = "u10" in res and "v10" in res, "wspd" in res
    wind = ("uv" if have_uv else "ws" if have_ws else None) if sub_daily else ("ws" if have_ws else "uv" if have_uv else None)
    cache = {}

    def A(col):
        if col not in cache:
            v = res[col]["var"]
            cache[col] = _std(ds, v) if isinstance(v, str) else sum(_std(ds, x) for x in v)
        return cache[col]

    def at(col, i): return A(col).isel(time=i).values
    def block(col, ii): return A(col).isel(time=list(ii)).values
    def temp(col, vals): return _to_celsius(vals, _units(ds, res[col]["var"]))
    def rain_mm(col, vals):
        u = _units(ds, res[col]["var"]).strip().lower()
        return vals * 1000.0 if u in ("m", "metre", "metres", "meter", "meters") else vals

    cum = {}
    if "rain" in res:
        cum["rain"] = res["rain"].get("cumulative") or res["rain"]["agg"] in ("sum", "mean", "max", "min") or _is_cumulative(A("rain"))
        what = "accumulated since model start" if cum["rain"] else ("per time step" if sub_daily else "per period")
        notes.append(f"rain <- {describe('rain')}: {what}")
        agg["rain"] = "sum" if (cum["rain"] or res["rain"]["agg"] in (None, "sum")) else res["rain"]["agg"]

    def wind_fields(i=None, ii=None):
        out = {}
        if wind == "uv":
            uu = np.nanmean(block("u10", ii), axis=0) if ii is not None else at("u10", i)
            vv = np.nanmean(block("v10", ii), axis=0) if ii is not None else at("v10", i)
            out.update(u10=uu, v10=vv, wspd=np.hypot(uu, vv), wdir=_wind_dir(uu, vv))
        elif wind == "ws":
            ws = np.nanmean(block("wspd", ii), axis=0) if ii is not None else at("wspd", i)
            out["wspd"] = ws
            if have_uv:
                uu = np.nanmean(block("u10", ii), axis=0) if ii is not None else at("u10", i)
                vv = np.nanmean(block("v10", ii), axis=0) if ii is not None else at("v10", i)
                out["wdir"] = _wind_dir(uu, vv)
        return out

    days, labels, dropped = [], [], []

    # A. Sub-daily hourly animation
    if sub_daily and out_freq == "hourly":
        idx = list(range(0, nt, max(1, int(stride))))
        if idx[-1] != nt - 1: idx.append(nt - 1)
        notes.append(f"hourly mode: {len(idx)} frames (stride={stride})")
        prev_i, prev_tp = None, None
        for i in idx:
            fields = {}
            if "rain" in res:
                if cum["rain"]:
                    cur = rain_mm("rain", at("rain", i))
                    fields["rain"] = np.zeros_like(cur) if prev_tp is None else np.maximum(cur - prev_tp, 0.0)
                    prev_tp = cur
                else:
                    lo = i if prev_i is None else prev_i + 1
                    fields["rain"] = np.nansum(rain_mm("rain", block("rain", range(lo, i + 1))), axis=0)
                prev_i = i
            if "t2" in res:
                tc = temp("t2", at("t2", i))
                fields["t2"] = tc; fields["tmax"] = tc; fields["tmin"] = tc
            for col in ("tmax", "tmin"):
                if col in res: fields[col] = temp(col, at(col, i))
            if "cloud" in res: fields["cloud"] = _cloud_pct(at("cloud", i))
            for col in ("msl", "psfc"):
                if col in res: fields[col] = _to_hpa(at(col, i), _units(ds, res[col]["var"]))
            for col in ("swdown", "olr"):
                if col in res: fields[col] = at(col, i)
            fields.update(wind_fields(i=i))
            days.append(_frame_df(lons, lats, fields))
            labels.append(eat[i].strftime("%a %d %b %H:%M EAT"))
        out_adj = None

    # B. Sub-daily aggregated to EAT days/weeks/months
    elif sub_daily:
        def key_of(t):
            if out_freq == "daily": return t.strftime("%Y-%m-%d")
            if out_freq == "weekly": return (t.normalize() - pd.Timedelta(days=t.weekday())).strftime("%Y-%m-%d")
            return t.strftime("%Y-%m-01")
        groups = {}
        for i, t in enumerate(eat):
            groups.setdefault(key_of(t), []).append(i)
        keys = sorted(groups)
        notes.append(f"{out_freq} mode (EAT): {len(keys)} periods")
        last_tp = None
        for key in keys:
            ii = groups[key]
            if out_freq == "daily" and len(keys) > 1 and len(ii) < 3 and key == keys[-1]:
                notes.append(f"skipped short trailing day {key} ({len(ii)} hours)")
                continue
            fields = {}
            if "rain" in res:
                if cum["rain"]:
                    end = rain_mm("rain", at("rain", ii[-1]))
                    fields["rain"] = end if last_tp is None else np.maximum(end - last_tp, 0.0)
                    last_tp = end
                else:
                    fields["rain"] = np.nansum(rain_mm("rain", block("rain", ii)), axis=0)
            if "t2" in res or "tmax" in res or "tmin" in res:
                if "t2" in res: fields["t2"] = np.nanmean(temp("t2", block("t2", ii)), axis=0)
                smax = "tmax" if "tmax" in res else "t2" if "t2" in res else None
                smin = "tmin" if "tmin" in res else "t2" if "t2" in res else None
                if smax: fields["tmax"] = np.nanmax(temp(smax, block(smax, ii)), axis=0)
                if smin: fields["tmin"] = np.nanmin(temp(smin, block(smin, ii)), axis=0)
            if "cloud" in res: fields["cloud"] = _cloud_pct(np.nanmean(block("cloud", ii), axis=0))
            for col in ("msl", "psfc"):
                if col in res: fields[col] = np.nanmean(_to_hpa(block(col, ii), _units(ds, res[col]["var"])), axis=0)
            for col in ("swdown", "olr"):
                if col in res: fields[col] = np.nanmean(block(col, ii), axis=0)
            fields.update(wind_fields(ii=ii))
            days.append(_frame_df(lons, lats, fields))
            d0 = pd.Timestamp(key)
            if out_freq == "daily":
                labels.append(d0.strftime("%a %d %b") + " (EAT day)")
            elif out_freq == "weekly":
                labels.append(f"Week {d0:%d %b} - {d0 + pd.Timedelta(days=6):%d %b %Y} (EAT)")
            else:
                labels.append(f"{d0:%B %Y} (EAT month)")
            if out_freq != "daily":
                span = (eat[ii[-1]] - eat[ii[0]]) / pd.Timedelta(days=1) + step_days
                want = 7 if out_freq == "weekly" else d0.days_in_month
                if span < 0.9 * want:
                    notes.append(f"{labels[-1]} partial: {span:.1f} of {want} days")
        if all({"tmax", "tmin", "t2"} <= set(d.columns) for d in days):
            dropped.append("t2")
        days = [(d.drop(columns=["t2"]) if {"tmax", "tmin", "t2"} <= set(d.columns) else d) for d in days]
        agg.update(tmax="max", tmin="min", t2="mean", cloud="mean", msl="mean", psfc="mean", swdown="mean", olr="mean", wspd="mean")
        out_adj = out_freq if out_freq in ("weekly", "monthly") else None

    # C. Daily/weekly/monthly - one frame per time step
    else:
        if det["bounds"] is None:
            notes.append("no time_bnds: each time value = start of period" if in_freq != "monthly"
                         else "no time_bnds: each time value = date in month")
        prev_tp = None
        for i in range(nt):
            s, e = _period_edges(i, times, bnds, in_freq, step_days)
            s, e = s + pd.Timedelta(hours=EAT_HOURS), e + pd.Timedelta(hours=EAT_HOURS)
            fields = {}
            if "rain" in res:
                cur = rain_mm("rain", at("rain", i))
                if cum["rain"]:
                    fields["rain"] = cur if prev_tp is None else np.maximum(cur - prev_tp, 0.0)
                    prev_tp = cur
                else:
                    fields["rain"] = cur
            for col in ("t2", "tmax", "tmin"):
                if col in res: fields[col] = temp(col, at(col, i))
            if "cloud" in res: fields["cloud"] = _cloud_pct(at("cloud", i))
            for col in ("msl", "psfc"):
                if col in res: fields[col] = _to_hpa(at(col, i), _units(ds, res[col]["var"]))
            for col in ("swdown", "olr"):
                if col in res: fields[col] = at(col, i)
            fields.update(wind_fields(i=i))
            days.append(_frame_df(lons, lats, fields))
            labels.append(_period_label(in_freq, s, e, step_days))
        for col in ("t2", "cloud", "msl", "psfc", "swdown", "olr"):
            if col in res: agg[col] = res[col]["agg"]
        if "tmax" in res: agg["tmax"] = "max"
        if "tmin" in res: agg["tmin"] = "min"
        if wind == "ws": agg["wspd"] = res["wspd"]["agg"]
        elif wind == "uv": agg["wspd"] = "mean"
        notes.append(f"{in_freq} data: one frame per step ({nt}); no re-aggregation")
        out_adj = in_freq if in_freq in ("weekly", "monthly", "custom") else None

    for col in ("rain", "tmax", "tmin", "t2", "cloud", "msl", "psfc", "swdown", "olr"):
        if col in res and col != "rain": notes.append(f"{col} <- {describe(col)}")
    if wind == "uv":
        notes.append(f"wspd <- hypot({describe('u10')}, {describe('v10')})" +
                     (" - speed of mean wind vector" if out_freq != "hourly" else ""))
    elif wind == "ws":
        notes.append(f"wspd <- {describe('wspd')} (ready-made)")
    elif wind is None:
        notes.append("wind speed: neither u10+v10 nor wspd found")
    if unused:
        notes.append("unused variables: " + "; ".join(unused))

    if not days:
        sys.exit("no frames could be built from NetCDF")
    start_ms = int(pd.Timestamp(eat[0].strftime("%Y-%m-%d"), tz="UTC").timestamp() * 1000)
    ds.close()
    info = dict(in_freq=in_freq, out_freq=out_freq, step_days=step_days, source=det["source"],
                adj=out_adj, agg=agg, dropped=dropped)
    return days, labels, notes, start_ms, lons, lats, info

def to_grid(d, col, lons, lats):
    expected = len(lats) * len(lons)
    if len(d) == expected:
        return d[col].values.reshape(len(lats), len(lons))
    return d.pivot_table(index="lat", columns="lon", values=col, dropna=False).reindex(index=lats, columns=lons).values

# ======================================================================
# BOUNDARIES
# ======================================================================
def fetch_gadm(cache):
    """Fetch GADM boundaries for Kenya and neighboring East African countries."""
    out = {"kenya": {}, "neighbors": {}}

    # Fetch Kenya admin levels (1=counties, 2=constituencies, 3=wards)
    for lvl in (1, 2, 3):
        js = cache / f"gadm41_KEN_{lvl}.json"
        if not js.exists():
            z = cache / f"gadm41_KEN_{lvl}.json.zip"
            log("downloading", GADM_URL.format(iso="KEN", lvl=lvl))
            urllib.request.urlretrieve(GADM_URL.format(iso="KEN", lvl=lvl), z)
            with zipfile.ZipFile(z) as zf:
                zf.extract(js.name, cache)
        out["kenya"][lvl] = json.load(open(js))["features"]

    # Fetch neighboring countries (admin level 0 = national boundaries)
    for iso, name in EAST_AFRICA_COUNTRIES.items():
        if iso == "KEN":
            continue
        js = cache / f"gadm41_{iso}_0.json"
        if not js.exists():
            z = cache / f"gadm41_{iso}_0.json.zip"
            log("downloading", GADM_URL.format(iso=iso, lvl=0))
            try:
                urllib.request.urlretrieve(GADM_URL.format(iso=iso, lvl=0), z)
                with zipfile.ZipFile(z) as zf:
                    zf.extract(js.name, cache)
            except Exception as e:
                log(f"  warning: could not fetch {name} ({iso}): {e}")
                continue
        out["neighbors"][iso] = json.load(open(js))["features"]

    return out


def vector_lines(extent, gadm):
    """Generate boundary lines from GADM data instead of NaturalEarth."""
    X0, X1, Y0, Y1 = extent
    clip = box(X0 - 0.2, Y0 - 0.2, X1 + 0.2, Y1 + 0.2)

    def paths(geoms, tol=0.003):
        out = []
        for g in geoms:
            g = g.intersection(clip)
            if g.is_empty:
                continue
            g = g.simplify(tol)
            parts = [g] if g.geom_type in ("LineString", "Polygon") else list(getattr(g, "geoms", []))
            for p in parts:
                if p.geom_type == "Polygon":
                    for r in [p.exterior] + list(p.interiors):
                        out.append("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in r.coords))
                elif p.geom_type == "LineString":
                    out.append("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in p.coords))
        return "".join(out)

    # International borders from neighboring countries (level 0)
    intl_borders = []
    for iso, features in gadm["neighbors"].items():
        for f in features:
            g = shape(f["geometry"])
            intl_borders.append(g)
    intl_borders = unary_union(intl_borders) if intl_borders else None

    # Kenya coast from Kenya level 1 (counties) - union of all county boundaries
    kenya_polys = [shape(f["geometry"]) for f in gadm["kenya"][1]]
    kenya_union = unary_union(kenya_polys)

    # Lakes from Kenya level 1 (inland water bodies)
    lakes = []
    # Note: GADM doesn't have separate lake layers; we'll skip for now

    return dict(
        coast=paths([kenya_union.boundary]) if not kenya_union.is_empty else "",
        border=paths([intl_borders.boundary]) if intl_borders and not intl_borders.is_empty else "",
        lake="",
        intl_borders=paths([intl_borders.boundary]) if intl_borders and not intl_borders.is_empty else "",
        intl_borders_geom=intl_borders,  # Keep geometry for rendering
        kenya_union=kenya_union
    )

def build_admin(gadm, days, plist):
    n = len(days)
    tree = STRtree(shapely.points(days[0].lon.values, days[0].lat.values))
    vals = {(p, k): days[k][P["col"]].values for p, P in enumerate(plist) for k in range(n)}
    rnd = lambda v: None if not np.isfinite(v) else round(float(v), 1)

    def rec(feature, name, tol_cap):
        g = shape(feature["geometry"])
        idx = tree.query(g, predicate="intersects"); near = 0
        if len(idx) == 0:
            idx = np.array([tree.nearest(g.representative_point())]); near = 1
        mm = []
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

    def outline(g):
        polys = [g] if g.geom_type == "Polygon" else [p for p in g.geoms if p.geom_type == "Polygon"]
        return "".join("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in r.coords) + "Z"
                       for p in polys for r in [p.exterior] + list(p.interiors))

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

# ======================================================================
# RENDERING - PNG FRAMES
# ======================================================================
def render_png_frame(Z, extent, P, gadm_bounds=None):
    """Render a single PNG frame using GADM boundaries instead of NaturalEarth."""
    X0, X1, Y0, Y1 = extent
    W, H = X1 - X0, Y1 - Y0
    fig = plt.figure(figsize=(W * 0.8, H * 0.8), dpi=P["dpi"])
    ax = fig.add_axes([0, 0, 1, 1], projection=ccrs.PlateCarree())
    ax.set_extent([X0, X1, Y0, Y1], crs=ccrs.PlateCarree())
    ax.set_aspect("auto")
    ax.set_axis_off()
    ax.patch.set_visible(False)

    # Use GADM boundaries for ocean/land instead of NaturalEarth
    if gadm_bounds and "kenya_union" in gadm_bounds:
        kenya_union = gadm_bounds["kenya_union"]
        # Create ocean as inverse of Kenya union (simplified)
        from shapely.geometry import box as shapely_box
        extent_box = shapely_box(X0 - 0.5, Y0 - 0.5, X1 + 0.5, Y1 + 0.5)
        ocean_geom = extent_box.difference(kenya_union)
        if not ocean_geom.is_empty:
            ax.add_geometries([ocean_geom], crs=ccrs.PlateCarree(),
                             facecolor=WATER, edgecolor="none", zorder=0)
        # Add Kenya land
        if not kenya_union.is_empty:
            ax.add_geometries([kenya_union], crs=ccrs.PlateCarree(),
                             facecolor="white", edgecolor="none", zorder=0.5)
    else:
        # Fallback: simple white background
        ax.set_facecolor("white")

    cmap = ListedColormap(P["colors"])
    cmap.set_under(P["under"] if P["under"] else (1, 1, 1, 0))
    if P["over"]: cmap.set_over(P["over"])
    cmap.set_bad((1, 1, 1, 0))
    norm = BoundaryNorm(P["levels"], cmap.N)

    fill = P["fill"] if P["fill"] is not None else (float(np.nanmean(Z)) if np.isfinite(Z).any() else 0.0)
    Zin = np.nan_to_num(Z, nan=fill)
    if P["fill"] is None and 0.02 < np.isnan(Z).mean() < 1:
        from scipy.ndimage import distance_transform_edt
        ii = distance_transform_edt(np.isnan(Z), return_distances=False, return_indices=True)
        Zin = Z[tuple(ii)]
    Zf = ndzoom(Zin, UPSAMPLE, order=3, mode="nearest")
    if P["clip"]:
        lo, hi = P["clip"]; Zf = np.clip(Zf, lo, hi)
    valid = ndzoom((~np.isnan(Z)).astype(np.float32), UPSAMPLE, order=1, mode="nearest") >= 0.5
    Zf = np.where(valid, Zf, np.nan)

    ax.imshow(Zf, origin="lower", extent=[X0, X1, Y0, Y1], cmap=cmap, norm=norm,
              interpolation="nearest", zorder=1, transform=ccrs.PlateCarree(), aspect="auto")

    # Add international borders on top (thicker lines)
    if gadm_bounds and "intl_borders_geom" in gadm_bounds and gadm_bounds["intl_borders_geom"] is not None:
        intl_borders = gadm_bounds["intl_borders_geom"]
        if not intl_borders.is_empty:
            ax.add_geometries([intl_borders.boundary], crs=ccrs.PlateCarree(),
                             facecolor="none", edgecolor="#222", linewidth=2.5, zorder=3)

    # Add Kenya county boundaries (thinner)
    if gadm_bounds and "kenya" in gadm_bounds:
        for lvl in [1]:  # Level 1 = counties
            for f in gadm_bounds["kenya"][lvl]:
                g = shape(f["geometry"])
                if not g.is_empty:
                    ax.add_geometries([g.boundary], crs=ccrs.PlateCarree(),
                                     facecolor="none", edgecolor="#6b6b6b", linewidth=0.8, zorder=2)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white", bbox_inches="tight", pad_inches=0)
    plt.close(fig)
    return Image.open(buf).convert("RGBA")

# ======================================================================
# LOCALISATION & PARAMETER SELECTION
# ======================================================================
def localise(P, info, days):
    P = dict(P)
    if P.get("aux") and P["aux"] not in days[0].columns:
        P["aux"] = ""
    adj = info.get("adj")
    if adj in ("weekly", "monthly"):
        adjw = adj.capitalize()
    elif adj == "custom":
        adjw = f"{info['step_days']:.3g}-day"
    else:
        return P
    word = AGG_WORD.get(info["agg"].get(P["col"]))
    nt, nl = NOUNS[P["key"]]
    skip = word == "mean" and nl.startswith("mean")
    w_t = (word.capitalize() + " ") if word and not skip else ""
    w_l = (word + " ") if word and not skip else ""
    unit = (re.search(r"\(([^)]*)\)$", P["ltitle"]) or [None, P["unit"]])[1]
    P["title"] = f"{adjw} {w_t}{nt} Forecast"
    P["ltitle"] = f"{adjw} {w_l}{nl} ({unit})"
    if P["key"] == "rain":
        P["levels"] = RAIN_LEVELS_PERIOD["weekly" if (adj == "weekly" or info["step_days"] <= 10) and adj != "monthly" else "monthly"]
    return P

def resolve_registry(days, only=None):
    have = set.intersection(*[set(d.columns) for d in days])
    out = []
    for key in dict.fromkeys(P["key"] for P in REGISTRY):
        if only and key not in only: continue
        variants = [P for P in REGISTRY if P["key"] == key]
        ok = [P for P in variants if all(c in have for c in P["needs"])
              and P["col"] in days[0].columns and any(d[P["col"]].notna().any() for d in days)]
        if ok: out.append(ok[0])
    return out

# ======================================================================
# GIF GENERATION
# ======================================================================
def generate_gif(frames, output_path, fps=2, loop=0):
    """Save list of PIL frames as animated GIF."""
    if not frames:
        return False
    duration = int(1000 / fps)
    # Convert RGBA to RGB with white background, then quantize
    optimized = []
    for f in frames:
        # Create white background
        bg = Image.new("RGB", f.size, (255, 255, 255))
        # Paste RGBA onto white background
        bg.paste(f, mask=f.split()[3] if f.mode == 'RGBA' else None)
        # Quantize to 256 colors for smaller GIF
        opt = bg.quantize(colors=256, method=Image.MEDIANCUT, dither=Image.NONE)
        optimized.append(opt)
    optimized[0].save(
        output_path,
        format="GIF",
        append_images=optimized[1:],
        save_all=True,
        duration=duration,
        loop=loop,
        optimize=True,
        disposal=2
    )
    return True

def create_gif_for_parameter(P, days, frame_labels, lons, lats, extent, gadm_bounds, out_dir, fps, max_frames):
    """Generate animated GIF for a single meteorological parameter."""
    log(f"Generating GIF for {P['name']}...")
    frames = []
    max_f = min(len(days), max_frames)
    frame_indices = list(range(max_f)) if max_f == len(days) else np.linspace(0, len(days)-1, max_f, dtype=int)

    for idx, k in enumerate(frame_indices):
        d = days[k]
        if not d[P["col"]].notna().any():
            log(f"  Frame {k+1}: NO DATA")
            continue
        Z = to_grid(d, P["col"], lons, lats)
        img = render_png_frame(Z, extent, P, gadm_bounds=gadm_bounds)
        # Add timestamp text overlay
        img_with_text = add_timestamp_overlay(img, frame_labels[k], P)
        frames.append(img_with_text)
        log(f"  Frame {idx+1}/{max_f}: {frame_labels[k]}")

    if not frames:
        log(f"  No valid frames for {P['name']}")
        return None

    safe_name = P["key"]
    gif_path = out_dir / f"{safe_name}.gif"
    generate_gif(frames, gif_path, fps=fps)
    log(f"  Saved: {gif_path} ({len(frames)} frames, {fps} fps)")
    return gif_path

def add_timestamp_overlay(img, timestamp, P):
    """Add timestamp and parameter info overlay to frame."""
    from PIL import ImageDraw, ImageFont
    img = img.copy()
    draw = ImageDraw.Draw(img)
    # Try to load a font, fallback to default
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 24)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 18)
    except:
        font = ImageFont.load_default()
        font_small = ImageFont.load_default()

    # Semi-transparent background for text
    w, h = img.size
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)

    # Timestamp at top-left
    text = str(timestamp)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    odraw.rectangle([10, 10, 10 + tw + 20, 10 + th + 10], fill=(0, 0, 0, 180))
    draw.text((20, 15), text, fill=(255, 255, 255, 255), font=font)

    # Parameter name at top-right
    ptext = str(P['title'])
    bbox = draw.textbbox((0, 0), ptext, font=font_small)
    ptw, pth = bbox[2] - bbox[0], bbox[3] - bbox[1]
    odraw.rectangle([w - ptw - 30, 10, w - 10, 10 + pth + 10], fill=(0, 0, 0, 180))
    draw.text((w - ptw - 20, 15), ptext, fill=(255, 255, 255, 255), font=font_small)

    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGBA")

# ======================================================================
# HTML DASHBOARD GENERATION
# ======================================================================
# ======================================================================
# HTML DASHBOARD GENERATION
# ======================================================================
def generate_html_dashboard(gif_info, admin_data, extent, lines, meta, frame_labels, params, output_path, start_ms):
    """Generate interactive HTML dashboard with Leaflet.js for map navigation."""
    J = lambda o: json.dumps(o, separators=(",", ":"))
    js_params = []
    for i, P in enumerate(params):
        cols = P["colors"] if P["legend"] == "edges" else [P["under"]] + P["colors"] + [P["over"]]
        js_params.append(dict(
            key=P["key"], name=P["name"], title=P["title"], usfx=P["usfx"],
            ltitle=P["ltitle"], colors=cols, labels=P["levels"],
            center=(P["legend"] == "open"), dec=P["dec"], fx=P["fx"],
            gif_url=gif_info[P["key"]]["url"] if P["key"] in gif_info else None,
            nframes=gif_info[P["key"]]["nframes"] if P["key"] in gif_info else 0,
            frame_labels=frame_labels
        ))

    X0, X1, Y0, Y1 = meta["x0"], meta["x0"]+meta["w"], meta["y0"], meta["y0"]+meta["h"]
    bounds = [[Y0, X0], [Y1, X1]]

    admin_json = J(admin_data).replace("</", "<\\/")

    # Use a template with placeholders - much cleaner than string concatenation
    html_template = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Kenya Meteorological GIF Dashboard</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin=""/>
<style>
:root {{
  --bg:#f4f6f8; --surface:#ffffff; --ink:#14212b; --muted:#566673;
  --line:#d5dde3; --accent:#0a5fa8; --sel:#d4261c; --hover:rgba(10,95,168,.10);
  box-sizing:border-box; padding-top:env(safe-area-inset-top,0px); padding-bottom:env(safe-area-inset-bottom,0px);
}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{--bg:#10171d; --surface:#18222b; --ink:#e7eef3; --muted:#9db0bd; --line:#2c3a45; --accent:#58b0ff; --sel:#ff6b5e; --hover:rgba(88,176,255,.14);}}
}}
:root[data-theme="dark"] {{--bg:#10171d; --surface:#18222b; --ink:#e7eef3; --muted:#9db0bd; --line:#2c3a45; --accent:#58b0ff; --sel:#ff6b5e; --hover:rgba(88,176,255,.14);}}
*,*::before,*::after{{box-sizing:inherit}}
html{{scroll-padding-top:env(safe-area-inset-top,0px)}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:"Source Sans 3","Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:16px;line-height:1.45}}
.wrap{{max-width:1400px;margin:0 auto;padding:20px 16px 32px;display:grid;grid-template-columns:320px 1fr;gap:20px}}
@media (max-width:1000px){{.wrap{{grid-template-columns:1fr}}}}
h1{{font-size:1.35rem;line-height:1.25;margin:0 0 2px;font-weight:700}}
.sub{{margin:0 0 16px;color:var(--muted);font-size:.95rem;font-weight:700}}
.panel{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:16px}}
.panel h3{{margin:0 0 12px;font-size:1rem;font-weight:700;color:var(--ink)}}
.field{{display:flex;flex-direction:column;gap:6px;margin-bottom:16px}}
.field label{{font-weight:600;font-size:.85rem;color:var(--muted)}}
select,input[type=range]{{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:9px 12px;width:100%}}
select:focus-visible,input:focus-visible,button:focus-visible{{outline:3px solid var(--accent);outline-offset:2px}}
select:disabled{{opacity:.55}}
button{{font:inherit;color:var(--ink);background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:9px 12px;cursor:pointer;transition:background .2s,transform .15s}}
button:hover:not(:disabled){{background:var(--hover)}}
button:active:not(:disabled){{transform:scale(.97)}}
button:disabled{{opacity:.5;cursor:not-allowed}}
button.primary{{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700}}
button.primary:hover:not(:disabled){{filter:brightness(1.12)}}
.controls{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:8px}}
.speed-wrap{{display:flex;align-items:center;gap:6px}}
.speed-lbl{{font-size:.82rem;font-weight:600;color:var(--muted)}}
#map{{width:100%;height:70vh;min-height:500px;border:1px solid var(--line);border-radius:8px;background:#fff}}
.legend{{margin-top:12px;padding:12px;background:var(--surface);border:1px solid var(--line);border-radius:8px}}
.legend .ttl{{font-size:.82rem;margin:0 0 8px;font-weight:600}}
.ramp{{display:flex;height:18px;border:1px solid #888;border-radius:4px;overflow:hidden}}
.ramp i{{flex:1}}
.ticks{{display:flex;justify-content:space-between;font-size:.7rem;color:var(--muted);margin-top:4px}}
.loading{{display:flex;align-items:center;justify-content:center;height:70vh;min-height:500px;color:var(--muted);font-size:1.1rem}}
.spinner{{width:32px;height:32px;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin 1s linear infinite;margin-right:12px}}
@keyframes spin{{to{{transform:rotate(360deg)}}}}
.county-layer{{fill-opacity:0;stroke:#6b6b6b;stroke-width:1.5px;vector-effect:non-scaling-stroke;transition:fill-opacity .2s,stroke .2s}}
.county-layer:hover{{fill-opacity:0.15;stroke:#555}}
.county-selected{{fill-opacity:0.15;stroke:var(--sel);stroke-width:2.5px}}
.ward-layer{{fill-opacity:0;stroke:#4a4a4a;stroke-width:1px;stroke-dasharray:4 3;vector-effect:non-scaling-stroke}}
.ward-layer:hover{{fill-opacity:0.1;stroke:#333}}
.tooltip{{position:fixed;pointer-events:none;background:#14212b;color:#fff;font-size:.82rem;line-height:1.35;padding:8px 12px;border-radius:6px;z-index:1000;display:none;max-width:280px;box-shadow:0 4px 16px rgba(0,0,0,.3)}}
@media (prefers-color-scheme: dark){{.tooltip{{background:#e7eef3;color:#14212b}}}}
.leaflet-container{{font-family:inherit}}
.leaflet-popup-content-wrapper{{border-radius:8px;box-shadow:0 4px 16px rgba(0,0,0,.2)}}
.leaflet-popup-content{{margin:12px;line-height:1.5}}
.leaflet-control-attribution{{font-size:.7rem}}
.sr{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}}
</style>
</head>
<body>
<div class="wrap">
  <div class="panel" style="height:fit-content">
    <h1 id="h1"></h1>
    <p class="sub" id="sub"></p>

    <div class="field">
      <label for="param">Meteorological Variable</label>
      <select id="param" aria-label="Select meteorological variable"></select>
    </div>

    <div class="field">
      <label for="county">County</label>
      <select id="county" aria-label="Select county"><option value="">All Kenya</option></select>
    </div>

    <div class="field">
      <label for="ward">Ward</label>
      <select id="ward" disabled aria-label="Select ward"><option value="">Select county first</option></select>
    </div>

    <button class="reset" id="reset" hidden>Show All Kenya</button>

    <div class="field">
      <label for="gif-frame">Animation Frame</label>
      <div class="controls">
        <button id="prev" type="button" aria-label="Previous frame" title="Previous frame">&#x276E;</button>
        <button id="play" type="button" class="primary" aria-label="Play animation" title="Play/Pause (Space)" aria-pressed="false">&#x25B6; Play</button>
        <button id="next" type="button" aria-label="Next frame" title="Next frame">&#x276F;</button>
      </div>
      <input type="range" id="gif-frame" min="1" max="1" step="1" value="1" aria-label="Animation frame slider">
      <div class="speed-wrap">
        <label for="speed" class="speed-lbl">Speed:</label>
        <select id="speed" aria-label="Animation speed">
          <option value="2000">0.5x</option>
          <option value="1000" selected>1x</option>
          <option value="500">2x</option>
          <option value="250">4x</option>
        </select>
      </div>
    </div>

    <div class="legend">
      <p class="ttl" id="ltitle"></p>
      <div class="ramp" id="ramp"></div>
      <div class="ticks" id="ticks"></div>
    </div>
  </div>

  <div>
    <div id="map" aria-label="Kenya meteorological map"></div>
    <p class="hint" style="margin-top:10px;color:var(--muted);font-size:.9rem">Click a county to zoom. Use dropdowns or map click to navigate. Space to play/pause, arrows to step.</p>
  </div>
</div>
<div id="tooltip" class="tooltip" aria-live="polite"></div>

<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<script>
'use strict';

// --- Configuration injected by Python ---
const ADMIN_DATA = {admin_json};
const PARAMS = {js_params};
const FRAME_LABELS = {frame_labels};
const BOUNDS = {bounds};
const LINES = {lines};
const META = {meta};
const START_MS = {start_ms};
const NS = 'http://www.w3.org/2000/svg';

// --- DOM References ---
const $ = id => document.getElementById(id);
const map = L.map('map', {{zoomControl: true, attributionControl: true}}).fitBounds(BOUNDS);
const tooltip = $('tooltip');
const paramSel = $('param');
const countySel = $('county');
const wardSel = $('ward');
const resetBtn = $('reset');
const playBtn = $('play');
const prevBtn = $('prev');
const nextBtn = $('next');
const frameSlider = $('gif-frame');
const speedSel = $('speed');
const h1 = $('h1');
const sub = $('sub');
const ltitle = $('ltitle');
const ramp = $('ramp');
const ticks = $('ticks');

// --- State ---
let currentParam = 0;
let currentFrame = 1;
let playing = false;
let playTimer = null;
let gifImage = null;
let gifLoaded = false;
let currentCounty = '';
let currentWard = '';
let countyLayer = null;
let wardLayer = null;
let boundaryLines = {{}};
let selectedFeature = null;

// --- Initialize Map ---
L.tileLayer('https://{{s}}.basemaps.cartocdn.com/light_all/{{z}}/{{x}}/{{y}}{{r}}.png', {{
  attribution: '&copy; OpenStreetMap contributors, &copy; CARTO',
  subdomains: 'abcd',
  maxZoom: 12
}}).addTo(map);

// Add boundary lines as GeoJSON (from GADM data)
function addBoundaryLines() {{
  // International borders - thicker, darker
  if (LINES.intl_borders) {{
    const intlStyle = {{color: '#111', weight: 3, opacity: 0.9, fill: false}};
    boundaryLines.intl = L.geoJSON(svgPathToGeoJSON(LINES.intl_borders), {{style: intlStyle}}).addTo(map);
  }}
  // Coastline
  if (LINES.coast) {{
    const coastStyle = {{color: '#00355c', weight: 2, opacity: 0.8, fill: false}};
    boundaryLines.coast = L.geoJSON(svgPathToGeoJSON(LINES.coast), {{style: coastStyle}}).addTo(map);
  }}
  // Lakes
  if (LINES.lake) {{
    const lakeStyle = {{color: '#00355c', weight: 1, opacity: 0.7, fill: false}};
    boundaryLines.lake = L.geoJSON(svgPathToGeoJSON(LINES.lake), {{style: lakeStyle}}).addTo(map);
  }}
}}

// Convert SVG path string to GeoJSON LineString (simplified)
function svgPathToGeoJSON(pathStr) {{
  const coords = [];
  const parts = pathStr.split(/[ML]/).filter(Boolean);
  for (const part of parts) {{
    const points = part.trim().split('L').map(p => {{
      const [x, y] = p.split(',').map(parseFloat);
      return [x, -y];
    }});
    if (points.length >= 2) coords.push(points);
  }}
  return {{
    type: 'FeatureCollection',
    features: coords.map(c => ({{
      type: 'Feature',
      geometry: {{type: 'LineString', coordinates: c}},
      properties: {{}}
    }}))
  }};
}}

// --- County/Ward Layers ---
function buildCountyLayer() {{
  if (countyLayer) map.removeLayer(countyLayer);
  const features = ADMIN_DATA.map((c, idx) => ({{
    type: 'Feature',
    geometry: svgPathToGeometry(c.d),
    properties: {{name: c.n, gid: c.GID_1 || 'C' + idx}}
  }}));
  countyLayer = L.geoJSON({{type: 'FeatureCollection', features}}, {{
    style: f => ({{className: 'county-layer', fillColor: 'transparent', color: '#6b6b6b', weight: 1.5, fillOpacity: 0}}),
    onEachFeature: (feature, layer) => {{
      layer.on({{
        click: () => selectCounty(feature.properties.name),
        mouseover: e => showTooltip(e, feature.properties.name, null),
        mouseout: hideTooltip
      }});
    }}
  }}).addTo(map);
}}

function svgPathToGeometry(pathStr) {{
  const rings = [];
  for (const part of pathStr.split('Z').filter(Boolean)) {{
    const pts = part.trim().split('L').map(p => {{
      const [x, y] = p.replace('M','').split(',').map(parseFloat);
      return [x, -y];
    }});
    if (pts.length >= 4) rings.push(pts);
  }}
  if (rings.length === 1) return {{type: 'Polygon', coordinates: rings}};
  return {{type: 'MultiPolygon', coordinates: [rings]}};
}}

function buildWardLayer(countyName) {{
  if (wardLayer) map.removeLayer(wardLayer);
  const county = ADMIN_DATA.find(c => c.n === countyName);
  if (!county) return;
  const features = [];
  county.cons.forEach(cons => {{
    cons.wards.forEach(ward => {{
      features.push({{
        type: 'Feature',
        geometry: svgPathToGeometry(ward.d),
        properties: {{name: ward.n, county: countyName, constituency: cons.n}}
      }});
    }});
  }});
  if (!features.length) return;
  wardLayer = L.geoJSON({{type: 'FeatureCollection', features}}, {{
    style: () => ({{className: 'ward-layer', fillColor: 'transparent', color: '#4a4a4a', weight: 1, dashArray: '4,3', fillOpacity: 0}}),
    onEachFeature: (feature, layer) => {{
      layer.on({{
        click: () => selectWard(countyName, feature.properties.name),
        mouseover: e => showTooltip(e, feature.properties.name, feature.properties.constituency),
        mouseout: hideTooltip
      }});
    }}
  }}).addTo(map);
}}

function selectCounty(name) {{
  currentCounty = name; currentWard = '';
  countySel.value = name;
  wardSel.innerHTML = '<option value="">All wards</option>';
  county.cons.forEach(cons => {{
    cons.wards.forEach(w => {{
      const opt = document.createElement('option');
      opt.value = w.n; opt.textContent = w.n + ' (' + cons.n + ')';
      wardSel.appendChild(opt);
    }});
  }});
  wardSel.disabled = false;
  resetBtn.hidden = false;
  buildWardLayer(name);
  updateCountyStyle();
  zoomToFeature(name);
}}

function selectWard(countyName, wardName) {{
  currentWard = wardName;
  wardSel.value = wardName;
  updateWardStyle(countyName, wardName);
  zoomToFeature(countyName + '|' + wardName);
}}

function updateCountyStyle() {{
  if (!countyLayer) return;
  countyLayer.eachLayer(layer => {{
    const isSel = layer.feature.properties.name === currentCounty;
    layer.setStyle({{
      className: 'county-layer' + (isSel ? ' county-selected' : ''),
      fillOpacity: isSel ? 0.15 : 0,
      color: isSel ? '#d4261c' : '#6b6b6b',
      weight: isSel ? 2.5 : 1.5
    }});
  }});
}}

function updateWardStyle(countyName, wardName) {{
  if (!wardLayer) return;
  wardLayer.eachLayer(layer => {{
    const isSel = layer.feature.properties.name === wardName;
    layer.setStyle({{
      fillOpacity: isSel ? 0.2 : 0,
      color: isSel ? '#d4261c' : '#4a4a4a',
      weight: isSel ? 2 : 1
    }});
  }});
}}

function zoomToFeature(key) {{
  let feature = null;
  if (key.includes('|')) {{
    const [c, w] = key.split('|');
    feature = ADMIN_DATA.find(x => x.n === c)?.cons.find(x => x.n === c)?.wards.find(x => x.n === w);
  }} else {{
    feature = ADMIN_DATA.find(x => x.n === key);
  }}
  if (!feature || !feature.bbox) return;
  const [x0, y0, x1, y1] = feature.bbox;
  const bounds = L.latLngBounds([[y0, x0], [y1, x1]]);
  map.fitBounds(bounds.pad(0.2), {{animate: true, duration: 0.5}});
}}

// --- Tooltip ---
function showTooltip(e, name, constituency) {{
  const P = PARAMS[currentParam];
  if (!P.gif_url) return;
  tooltip.innerHTML = '<strong>' + name + '</strong>' + (constituency ? '<br><small>' + constituency + '</small>' : '');
  tooltip.style.left = (e.originalEvent.clientX + 14) + 'px';
  tooltip.style.top = (e.originalEvent.clientY + 14) + 'px';
  tooltip.style.display = 'block';
}}
function hideTooltip() {{ tooltip.style.display = 'none'; }}

// --- GIF Animation ---
function loadGif(paramIdx) {{
  const P = PARAMS[paramIdx];
  if (!P.gif_url) {{
    showLoading(false, 'No animation available for this parameter');
    return;
  }}
  showLoading(true);
  if (gifImage) {{
    gifImage.onload = null;
    gifImage.onerror = null;
  }}
  gifImage = new Image();
  gifImage.onload = () => {{
    gifLoaded = true;
    currentFrame = 1;
    frameSlider.max = P.nframes || 1;
    frameSlider.value = 1;
    frameSlider.setAttribute('max', P.nframes || 1);
    updateFrameDisplay();
    showLoading(false);
    $('stk').innerHTML = Array.from({{length: P.nframes}}, (_, i) => '<span>' + (i+1) + '</span>').join('');
  }};
  gifImage.onerror = () => {{
    showLoading(false, 'Failed to load animation');
  }};
  gifImage.src = P.gif_url;
  h1.textContent = P.title;
  sub.textContent = FRAME_LABELS[0] + ' - Kenya Meteorological Forecast';
  document.title = P.title + ' - Kenya Met';
  renderLegend(P);
}}

function showLoading(show, msg) {{
  if (msg === undefined) msg = 'Loading animation...';
  const existing = document.querySelector('.loading-overlay');
  if (show) {{
    if (!existing) {{
      const div = document.createElement('div');
      div.className = 'loading-overlay';
      div.style.cssText = 'position:absolute;top:0;left:0;right:0;bottom:0;background:rgba(255,255,255,0.9);display:flex;align-items:center;justify-content:center;z-index:100;border-radius:8px';
      div.innerHTML = '<div class="spinner"></div><span>' + msg + '</span>';
      document.getElementById('map').parentElement.style.position = 'relative';
      document.getElementById('map').parentElement.appendChild(div);
    }}
  }} else if (existing) {{
    existing.remove();
  }}
}}

function updateFrameDisplay() {{
  if (!gifLoaded || !gifImage) return;
  const P = PARAMS[currentParam];
  const frameLabel = FRAME_LABELS[currentFrame - 1] || 'Frame ' + currentFrame;
  sub.textContent = frameLabel + ' - Kenya Meteorological Forecast';
  frameSlider.value = currentFrame;
  const den = Math.max(1, (P.nframes || 1) - 1);
  const pos = (currentFrame - 1) / den;
}}

function setFrame(k) {{
  const P = PARAMS[currentParam];
  if (k < 1 || k > (P.nframes || 1)) return;
  currentFrame = k;
  updateFrameDisplay();
}}

function playPause() {{
  const P = PARAMS[currentParam];
  if (!P.gif_url) return;
  playing = !playing;
  playBtn.textContent = playing ? '|| Pause' : '> Play';
  playBtn.setAttribute('aria-pressed', playing);
  if (playing) {{
    const speed = parseInt(speedSel.value) || 1000;
    playTimer = setInterval(() => {{
      currentFrame = currentFrame % (P.nframes || 1) + 1;
      updateFrameDisplay();
    }}, speed);
  }} else {{
    clearInterval(playTimer);
  }}
}}

function prevFrame() {{
  const P = PARAMS[currentParam];
  currentFrame = currentFrame > 1 ? currentFrame - 1 : (P.nframes || 1);
  updateFrameDisplay();
  if (playing) {{ clearInterval(playTimer); playTimer = setInterval(() => {{ currentFrame = currentFrame % (P.nframes || 1) + 1; updateFrameDisplay(); }}, parseInt(speedSel.value) || 1000); }}
}}

function nextFrame() {{
  const P = PARAMS[currentParam];
  currentFrame = currentFrame < (P.nframes || 1) ? currentFrame + 1 : 1;
  updateFrameDisplay();
  if (playing) {{ clearInterval(playTimer); playTimer = setInterval(() => {{ currentFrame = currentFrame % (P.nframes || 1) + 1; updateFrameDisplay(); }}, parseInt(speedSel.value) || 1000); }}
}}

function renderLegend(P) {{
  ltitle.textContent = P.ltitle;
  ramp.innerHTML = P.colors.map(c => '<i style="background:' + c + '"></i>').join('');
  ticks.innerHTML = P.labels.map((v, j) => '<span style="left:' + (P.center ? (j+1)/P.colors.length*100 : j/(P.labels.length-1)*100) + '%' + (P.center?'transform:translateX(-50%)':'') + '">' + v + '</span>').join('');
}}

// --- Event Listeners ---
paramSel.addEventListener('change', () => {{
  currentParam = +paramSel.value;
  loadGif(currentParam);
  if (playing) playPause();
}});
countySel.addEventListener('change', () => {{
  if (countySel.value) selectCounty(countySel.value);
  else {{ currentCounty = ''; currentWard = ''; wardSel.value = ''; wardSel.disabled = true; resetBtn.hidden = true; if (wardLayer) map.removeLayer(wardLayer); updateCountyStyle(); map.fitBounds(BOUNDS, {{animate: true}}); }}
}});
wardSel.addEventListener('change', () => {{
  if (wardSel.value && currentCounty) selectWard(currentCounty, wardSel.value);
}});
resetBtn.addEventListener('click', () => {{ countySel.value = ''; countySel.dispatchEvent(new Event('change')); }});
playBtn.addEventListener('click', playPause);
prevBtn.addEventListener('click', prevFrame);
nextBtn.addEventListener('click', nextFrame);
frameSlider.addEventListener('input', () => {{ setFrame(+frameSlider.value); }});
speedSel.addEventListener('change', () => {{
  if (playing) {{ playPause(); playPause(); }}
}});

document.addEventListener('keydown', e => {{
  const isInput = ['INPUT','SELECT','TEXTAREA','BUTTON'].includes(document.activeElement?.tagName);
  if (e.key === ' ' && !isInput) {{ e.preventDefault(); playPause(); }}
  else if (e.key === 'ArrowLeft' && !isInput) {{ e.preventDefault(); prevFrame(); }}
  else if (e.key === 'ArrowRight' && !isInput) {{ e.preventDefault(); nextFrame(); }}
  else if (e.key === 'Escape' && currentCounty) {{ countySel.value = ''; countySel.dispatchEvent(new Event('change')); }}
}});

// --- Initialize ---
function init() {{
  addBoundaryLines();
  buildCountyLayer();

  PARAMS.forEach((P, i) => {{
    const o = document.createElement('option');
    o.value = i; o.textContent = P.name; paramSel.appendChild(o);
  }});
  ADMIN_DATA.forEach(c => {{
    const o = document.createElement('option'); o.value = c.n; o.textContent = c.n; countySel.appendChild(o);
  }});

  loadGif(0);
}}

init();
</script>
</body>
</html>"""

    # Now format the template with JSON-serialized data
    html = html_template.format(
        admin_json=admin_json,
        js_params=J(js_params),
        frame_labels=J(frame_labels),
        bounds=J(bounds),
        lines=json.dumps({
            'coast': lines['coast'],
            'border': lines['border'],
            'lake': lines['lake'],
            'intl_borders': lines.get('intl_borders', ''),
        }),
        meta=json.dumps(meta),
        start_ms=start_ms
    )

    Path(output_path).write_text(html, encoding="utf-8")
    log(f"Dashboard written: {output_path}")
# ======================================================================
# MAIN
# ======================================================================
def main():
    ap = argparse.ArgumentParser(description="Kenya Meteorological GIF Visualizer")
    ap.add_argument("--nc", required=True, help="WRF NetCDF file path")
    ap.add_argument("--out-dir", default=".", help="Base output directory")
    ap.add_argument("--only", nargs="*", help="Parameters to process (rain tmax tmin t2 cloud msl wind psfc swdown olr)")
    ap.add_argument("--fps", type=int, default=2, help="GIF frames per second")
    ap.add_argument("--stride", type=int, default=3, help="Stride for hourly data")
    ap.add_argument("--mode", default="auto", choices=MODE_CHOICES, help="Temporal resolution override")
    ap.add_argument("--hourly", action="store_true", help="Animate hourly (sub-daily files)")
    ap.add_argument("--cache", default="cache", help="GADM cache directory")
    ap.add_argument("--max-frames", type=int, default=50, help="Max frames per GIF")
    a = ap.parse_args()

    base_out = Path(a.out_dir)
    gif_dir = base_out / "gif_outputs"
    html_dir = base_out / "html_output"
    cache_dir = Path(a.cache)
    gif_dir.mkdir(parents=True, exist_ok=True)
    html_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    log("Loading NetCDF data...")
    days, frame_labels, notes, start_ms, lons, lats, info = load_wrf_frames(
        a.nc, hourly=a.hourly, stride=a.stride, mode=a.mode
    )
    for n in notes: log("  ", n)
    log(f"Frequency: {info['in_freq']} -> {info['out_freq']} ({len(days)} frames)")
    log(f"Grid: {len(lons)}x{len(lats)}")

    plist = resolve_registry(days, a.only)
    if not plist:
        sys.exit("No parameters can be rendered from available data")
    plist = [localise(P, info, days) for P in plist]
    log(f"Parameters: {[P['name'] for P in plist]}")

    # Boundaries
    log("Fetching boundaries...")
    gadm = fetch_gadm(cache_dir)
    X0, X1, Y0, Y1 = float(lons.min()), float(lons.max()), float(lats.min()), float(lats.max())
    extent = (X0, X1, Y0, Y1)
    lines = vector_lines(extent, gadm)

    # Admin statistics for tooltips
    log("Computing admin statistics...")
    admin = build_admin(gadm["kenya"], days, plist)

    # Generate GIFs
    log("Generating GIF animations...")
    gif_info = {}
    for P in plist:
        gif_path = create_gif_for_parameter(P, days, frame_labels, lons, lats, extent, lines, gif_dir, a.fps, a.max_frames)
        if gif_path:
            # Count frames
            with Image.open(gif_path) as im:
                nframes = im.n_frames
            gif_info[P["key"]] = {"url": gif_path.name, "nframes": nframes}

    # Copy GIFs to html_output directory so dashboard can load them with relative paths
    import shutil
    for gif_file in gif_dir.glob("*.gif"):
        dest = html_dir / gif_file.name
        shutil.copy2(gif_file, dest)
        log(f"  Copied {gif_file.name} to html_output/")

    # Generate HTML dashboard
    log("Generating HTML dashboard...")
    meta = dict(x0=round(X0, 4), y0=round(-Y1, 4), w=round(X1 - X0, 4), h=round(Y1 - Y0, 4))
    html_path = html_dir / "kenya_meteorological_dashboard.html"
    generate_html_dashboard(gif_info, admin, extent, lines, meta, frame_labels, plist, html_path, start_ms)

    # README
    readme_path = base_out / "README_GIF_VISUALIZER.md"
    generate_readme(readme_path, gif_info, plist, frame_labels, a)
    log("Done!")

def generate_readme(path, gif_info, plist, frame_labels, args):
    content = f"""# Kenya Meteorological GIF Visualizer

Generated on {datetime.now().strftime('%Y-%m-%d %H:%M')}

## Overview
This system creates animated GIF visualizations of meteorological data over Kenya from WRF NetCDF files.
An interactive HTML dashboard is provided for exploring the animations with county/ward navigation.

## Source Data
- **NetCDF File**: `{args.nc}`
- **Detected Frequency**: {args.mode if args.mode != 'auto' else 'auto-detected'}
- **Time Steps**: {len(frame_labels)} frames
- **Frame Range**: {frame_labels[0]} to {frame_labels[-1]}

## Generated GIFs
| Variable | File | Frames | FPS | Duration |
|----------|------|--------|-----|----------|
"""
    for P in plist:
        k = P["key"]
        if k in gif_info:
            info = gif_info[k]
            dur = info["nframes"] / args.fps
            content += f"| {P['name']} | {k}.gif | {info['nframes']} | {args.fps} | {dur:.1f}s |\n"

    content += f"""
## Output Structure
```
{args.out_dir}/
├── gif_outputs/
│   ├── rain.gif
│   ├── tmax.gif
│   ├── tmin.gif
│   ├── t2.gif
│   ├── cloud.gif
│   ├── msl.gif
│   ├── wind.gif
│   ├── psfc.gif
│   ├── swdown.gif
│   └── olr.gif
├── html_output/
│   └── kenya_meteorological_dashboard.html
└── cache/           # GADM boundary data (auto-downloaded)
```

## Running the Dashboard
Open `html_output/kenya_meteorological_dashboard.html` in a web browser.

### Features
- **Variable Selection**: Choose meteorological parameter from dropdown
- **County Navigation**: Select county from dropdown or click on map
- **Ward Navigation**: After selecting county, choose ward
- **Animation Controls**: Play/pause, previous/next frame, speed control
- **Timeline Slider**: Jump to specific time step
- **Color Legend**: Shows intensity scale with units
- **Hover Tooltips**: Shows county/ward name on hover
- **Keyboard Shortcuts**: Space=play/pause, <-/->=step, Escape=reset view

## Requirements
```
pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
```

## GADM Boundaries
County/ward boundaries from GADM (gadm4.1) are downloaded automatically on first run
and cached in the `cache/` directory.

## Adding New Variables
1. Add entry to `REGISTRY` with appropriate colormap, levels, units
2. Add aliases to `ALIASES` for variable name matching
3. The system auto-detects available variables in NetCDF files

## Limitations
- GIF format doesn't support frame-accurate seeking; animation plays continuously
- For frame-accurate control, consider converting to WebP or MP4
- Large GIFs (>10MB) may load slowly in browsers
- Maximum frames limited by `--max-frames` (default 50)

## Troubleshooting
- **No GIF generated**: Check that the variable exists in NetCDF (see logs for matched variables)
- **Missing boundaries**: Ensure internet access for GADM download, or check cache/ directory
- **Dashboard not loading**: Open via HTTP server (e.g., `python -m http.server`) due to CORS
- **Memory issues**: Reduce `--max-frames` or `--fps`
"""
    Path(path).write_text(content, encoding="utf-8")

if __name__ == "__main__":
    main()