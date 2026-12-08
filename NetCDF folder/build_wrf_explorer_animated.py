#!/usr/bin/env python3
"""
build_wrf_explorer_animated.py
==============================
Animated variant of build_wrf_explorer.py: the weather layers PLAY BY THEMSELVES, one animated GIF per
parameter (rain, max / min / 2 m temperature, cloud, sea-level and surface pressure, wind, shortwave
radiation, OLR - whatever the NetCDF file holds), and the borders follow a fixed style:

    SOLID  lines = international borders (Kenya and its neighbours)
    DOTTED lines = counties, constituencies and wards

Why the earlier GIF page showed no animation (diagnosed and reproduced in headless Chromium)
  1. It started PAUSED: nothing moved until the Play button was pressed.
  2. When the operating system asks for "reduced motion" (Windows: Settings > Accessibility > Visual effects >
     Animation effects off; also common on remote desktops and battery saver), the Play button was DISABLED and
     the map effects were switched off, so the page could never animate.
  3. Sub-daily files were collapsed to one frame per EAT day: a 1-2 day forecast gave 1-2 frames.
  4. (Not the cause in my tests, but the most fragile part:) the GIF was decoded in the browser by a hand-written
     JavaScript decoder. It worked for 4-7 frames, but nothing can be shown if it fails and its time grows with
     frame size x frame count, so it is gone.
What this version does
  * AUTOPLAYS on load and loops (Pause button, Space key, speed menu, slider, step buttons, frame / time stamp
    on the map and a progress bar). The loop also runs under "reduced motion" (only the decorative effects are
    switched off); add ?autoplay=0 to the address to start paused.
  * Nothing is decoded in JavaScript. Python writes every parameter as an animated .gif (download / view links)
    AND as one palette-PNG per frame cut from exactly the same indexed pixels. The page plays those frames in
    ONE image overlay with a cross-fade, so the slider / label / frame always agree and it works from file://
    (plain <image href>, no fetch, no canvas, no workers).
  * "Preparing animation n/N" progress is shown while the other frames load; the first frame is visible at once.
  * Sub-daily files that would give fewer than --min-frames daily frames are animated hourly automatically;
    the frame count is capped by --max-frames.
  * Playback freezes during zoom / pan and resumes afterwards; the map stays ONE image overlay.
  * Warns (log + page) when a parameter has identical frames, or the file has a single time step.

Builds one self-contained interactive HTML explorer from a WRF CF NetCDF file
(e.g. wrf_20261028T03Z.nc): East Africa domain, Kenya counties & wards, animated
frames, thick international borders.

See PROMPT_WRF_HTML_EXPLORER.md for the design prompt this script follows.

Accepted inputs: hourly (or 3/6-hourly), daily, weekly, monthly (or other N-day) files. The temporal
resolution is detected from time_bnds, the spacing of the time steps, global attributes or the file name;
use --mode to override. Variables are matched case-insensitively through an alias table, with optional
_mean/_sum/_max/_min suffixes (tp_sum -> rain, t2_max -> tmax, t2_min -> tmin, t2_mean -> t2,
tcc_mean -> cloud, msl_mean -> msl, psfc_mean -> psfc, ws10 / wspd10 or u10+v10 -> wind speed, ...).
Weekly / monthly files are labelled accordingly (e.g. "Weekly Total Precipitation Forecast").

Usage
    python build_wrf_explorer_animated.py --nc wrf_20261028T03Z.nc
    python build_wrf_explorer_animated.py --nc wrf_....nc --out kenya_wrf_explorer_animated.html
    python build_wrf_explorer_animated.py --nc wrf_....nc --hourly --stride 3
    python build_wrf_explorer_animated.py --nc wrf_weekly_20261104T06Z.nc        # frequency auto-detected
    python build_wrf_explorer_animated.py --nc some_file.nc --mode weekly        # override / declare the frequency
    python build_wrf_explorer_animated.py --nc wrf_....nc --gif-width 1200 --gif-ms 400   # smaller files / faster GIF loop
    python build_wrf_explorer_animated.py --nc wrf_....nc --inline               # ONE self-contained (large) HTML file
Output (default)
    kenya_wrf_explorer_animated.html                   the page (keep it together with the folder below)
    kenya_wrf_explorer_animated_files/gif/<key>.gif    one animated GIF per parameter ("Download GIF" / "View GIF")
    kenya_wrf_explorer_animated_files/frames/<key>_NN.png   the frames the page animates
Open the HTML by double-click (file://) - or, if a browser blocks local images, run
    python -m http.server 8000     (in the output folder)   and open http://localhost:8000/kenya_wrf_explorer_animated.html

Requirements
    pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
    (Pillow writes the GIFs; no extra package is needed)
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
GIF_FRAME_MS = 500                # frame delay stored in each GIF (stand-alone GIF speed; the page uses its own Speed control)
GIF_MAX_WIDTH = 1600              # a GIF frame is never wider than this many pixels (lower = smaller files); --gif-width
MAX_FRAMES = 48                   # at most this many animation frames (sub-daily files get a larger stride); --max-frames
MIN_FRAMES = 5                    # fewer daily frames than this -> animate hourly instead (sub-daily files); --min-frames
GIF_ALPHA_CUT = 128               # pixels with alpha below this are fully transparent in the GIF (GIF has 1-bit transparency)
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
    dict(key="wind", col="wspd", needs=["wspd"], name="Wind speed", title="10 m Wind Speed Forecast",
         unit="m/s", usfx=" m/s", here="Wind speed here", ltitle="Wind speed at 10 m (m/s)", ext="max", dec=1,
         **_open([1, 2, 3, 4, 5, 6, 8, 10, 12, 15], "PuRd", 0.08, 1.0),
         landmask=True, fill=None, clip=(0, None), off=0, scale=100, dpi=NEW_DPI, ncolors=32, fx="", aux="wdir"),
    dict(key="psfc", col="psfc", needs=["psfc"], name="Surface air pressure", title="Surface Pressure Forecast",
         unit="hPa", usfx=" hPa", here="Surface pressure here", ltitle="Surface air pressure (hPa)", ext="max", dec=0,
         **_open([600, 650, 700, 750, 800, 850, 900, 950, 1000], "plasma"),
         landmask=False, fill=None, clip=None, off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="swdown", col="swdown", needs=["swdown"], name="Shortwave radiation (down)",
         title="Downward Shortwave Radiation Forecast", unit="W/m2", usfx=" W/m²", here="Shortwave radiation here",
         ltitle="Downward shortwave radiation at the surface (W/m²)", ext="max", dec=0,
         **_open([50, 100, 150, 200, 250, 300, 350, 400, 500, 600], "YlOrRd", 0.05, 1.0),
         landmask=False, fill=None, clip=(0, None), off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
    dict(key="olr", col="olr", needs=["olr"], name="Outgoing longwave radiation", title="Outgoing Longwave Radiation Forecast",
         unit="W/m2", usfx=" W/m²", here="OLR here", ltitle="Outgoing longwave radiation (W/m²)", ext="max", dec=0,
         **_open([180, 200, 220, 240, 260, 280, 300, 320], "viridis"),
         landmask=False, fill=None, clip=(0, None), off=0, scale=20, dpi=NEW_DPI, ncolors=32, fx=""),
]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# --------------------------------------------------------------------------------------
# 1. Load WRF NetCDF -> per-frame flat tables (lon, lat, variables)
#
#    The loader is deliberately file-agnostic:
#      * variable names are resolved through the ALIASES table below (case-insensitive,
#        optional _mean/_sum/_max/_min suffixes),
#      * the temporal resolution (hourly / daily / weekly / monthly / custom N-day) is
#        detected from time_bnds, the spacing of the time steps, global attributes or the
#        file name (override with --mode),
#      * sub-daily data are aggregated to EAT days (default) or animated hourly;
#        daily / weekly / monthly files are shown one frame per time step.
# --------------------------------------------------------------------------------------
EAT_HOURS = 3                      # Africa/Nairobi = UTC+3, no daylight saving

# canonical key -> accepted base names (lower case). Suffixes are handled separately.
ALIASES = {
    "rain":   ["rain", "tp", "precip", "precipitation", "prec", "pr", "prcp", "pcp", "apcp", "rainfall",
               "total_precipitation", "tot_precip"],
    "rainnc": ["rainnc"],                          # WRF accumulated grid-scale rain (+ RAINC convective)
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
    # recognised so they are reported as "known but no parameter defined" instead of "unknown"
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


def parse_name(name):
    """file variable name -> (canonical key, aggregation) ; (None, None) if not recognised.
    'T2' -> ('t2', None) ; 'tp_sum' -> ('rain', 'sum') ; 't2_max' -> ('t2', 'max') ; 'WSPD10_mean' -> ('wspd', 'mean')"""
    low = name.lower()
    if low in ALIAS_LOOKUP:
        return ALIAS_LOOKUP[low], None
    m = SUFFIX_RE.match(low)
    if m and m.group("base") in ALIAS_LOOKUP:
        return ALIAS_LOOKUP[m.group("base")], AGG_NORM[m.group("agg")]
    return None, None


def accepted_names(col):
    """short, human readable list of the names accepted for a column (for 'skipped' messages)"""
    key = {"wspd": "wspd"}.get(col, col)
    names = ALIASES.get(key, [col])
    return ", ".join(names[:7]) + (", ..." if len(names) > 7 else "")


# --------------------------------------------------------------------------------------
# 1a. time handling and frequency detection
# --------------------------------------------------------------------------------------
FREQ_RANK = {"hourly": 0, "daily": 1, "weekly": 2, "monthly": 3}
FREQ_NOMINAL_DAYS = {"hourly": 1 / 24, "daily": 1.0, "weekly": 7.0, "monthly": 30.4}
MODE_CHOICES = ["auto", "hourly", "daily", "weekly", "monthly"]


def classify_days(d):
    """length of one time step / bounds interval in days -> frequency class"""
    if d <= 0.5 + 1e-6:
        return "hourly"                    # 1, 3, 6, 12 hourly: all 'sub-daily'
    if d < 1.5:
        return "daily"
    if 5 <= d <= 9:
        return "weekly"
    if 25 <= d <= 35:
        return "monthly"
    return "custom"


_HINTS = [("weekly", r"^(weekly|week|wk|1w|7d|7day|7days)$"),
          ("monthly", r"^(monthly|month|mon|mth|1m|1mon)$"),
          ("daily", r"^(daily|day|1d|1day)$"),
          ("hourly", r"^(hourly|hour|hr|hrly|\d+h|\d+hr|\d+hourly)$")]


def hint_from_text(text):
    """look for a frequency word in a file name or attribute ('wrf_weekly_2026...nc' -> 'weekly')"""
    for tok in re.split(r"[^a-z0-9]+", str(text).lower()):
        for freq, rx in _HINTS:
            if re.match(rx, tok):
                return freq
    return None


def _to_datetimes(values):
    """numpy datetime64 or cftime objects -> pandas DatetimeIndex"""
    v = np.asarray(values)
    if np.issubdtype(v.dtype, np.datetime64):
        return pd.DatetimeIndex(v.ravel())
    try:
        return pd.DatetimeIndex([pd.Timestamp(t.year, t.month, t.day, getattr(t, "hour", 0),
                                              getattr(t, "minute", 0), getattr(t, "second", 0)) for t in v.ravel()])
    except Exception:
        sys.exit("the time coordinate could not be decoded to calendar dates (check its units / calendar attributes)")


def _read_bounds(ds, n, notes):
    """(starts, ends) DatetimeIndex pair from time_bnds / time_bounds, or None"""
    tv = ds["time"]
    name = tv.attrs.get("bounds") or tv.encoding.get("bounds")
    if not name or name not in ds.variables:
        name = next((v for v in ds.variables if str(v).lower() in ("time_bnds", "time_bounds", "time_bnd", "tbnds")), None)
    if not name:
        return None
    b = ds[name]
    if b.size != 2 * n:
        return None
    if not np.issubdtype(b.dtype, np.datetime64):
        units = tv.encoding.get("units") or tv.attrs.get("units")      # bounds stored as numbers: reuse the time units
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
    """returns dict(freq, days, source, reliable, bounds). Order of evidence:
    time_bnds width > spacing of time steps > global attributes > file name > default (daily)."""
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
                notes.append(f"file name suggests '{name_hint}' but the time axis says '{det['freq']}' - using the time axis")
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
    det.update(freq="daily", days=1.0, source="no time_bnds, only one time step, no hint - assuming daily")
    return det


def _period_edges(i, times, bnds, freq, days):
    """(start, end) in UTC of the period represented by time step i"""
    if bnds is not None:
        return bnds[0][i], bnds[1][i]
    t = times[i]
    if freq == "monthly":
        s = pd.Timestamp(t.year, t.month, 1)
        return s, s + pd.offsets.MonthBegin(1)
    return t, t + pd.Timedelta(days=days)


def _period_label(freq, s, e, days):
    """frame label for a pre-aggregated period; s, e are already in EAT"""
    span = (e - s) / pd.Timedelta(days=1)
    d0 = s.normalize()
    nd = int(round(span))
    d1 = d0 + pd.Timedelta(days=nd - 1) if nd >= 1 and abs(span - nd) < 0.15 else (e - pd.Timedelta(seconds=1)).normalize()
    if d1 < d0:
        d1 = d0
    if freq == "daily":
        return d0.strftime("%a %d %b") + " (EAT day)"
    if freq == "weekly":
        return f"Week {d0:%d %b} - {d1:%d %b %Y} (EAT)"
    if freq == "monthly":
        mid = s + (e - s) / 2
        return f"{mid:%B %Y} (monthly, EAT)"
    return f"{d0:%d %b} - {d1:%d %b %Y} ({span:.3g}-day, EAT)"


# --------------------------------------------------------------------------------------
# 1b. unit helpers
# --------------------------------------------------------------------------------------
def _to_celsius(arr, units=""):
    a = np.asarray(arr, dtype=np.float64)
    u = str(units).strip().lower()
    if u in ("k", "kelvin"):
        return a - 273.15
    if u in ("c", "degc", "deg_c", "celsius", "degree_celsius", "degrees_celsius", "degrees_c"):
        return a
    return a - 273.15 if np.nanmedian(a) > 150 else a


def _to_hpa(arr, units=""):
    a = np.asarray(arr, dtype=np.float64)
    u = str(units).strip().lower()
    if u in ("hpa", "mb", "mbar", "millibar", "millibars"):
        return a
    if u == "pa":
        return a / 100.0
    return a / 100.0 if np.nanmedian(a) > 2000 else a


def _cloud_pct(arr):
    a = np.asarray(arr, dtype=np.float64)
    return np.clip(a * (100.0 if np.nanmax(a) <= 1.5 else 1.0), 0, 100)


def _frame_df(lons, lats, fields):
    """Build a sorted lon/lat table; fields are 2-D [lat, lon] arrays."""
    LON, LAT = np.meshgrid(lons, lats)
    data = {"lon": LON.ravel(order="C"), "lat": LAT.ravel(order="C")}
    for k, z in fields.items():
        data[k] = np.asarray(z, dtype=np.float64).ravel(order="C")
    return pd.DataFrame(data)


# --------------------------------------------------------------------------------------
# 1c. coordinates and variable resolution
# --------------------------------------------------------------------------------------
_COORD_NAMES = {"time": ("time", "valid_time", "xtime"),
                "lat": ("lat", "latitude", "xlat", "nav_lat", "lats"),
                "lon": ("lon", "longitude", "xlong", "nav_lon", "lons", "long")}


def _normalise_coords(ds, path):
    """accept Lat/LAT/latitude/XLAT, Lon/longitude/XLONG, valid_time ... (1-D regular grids only)"""
    for target, names in _COORD_NAMES.items():
        if target in ds.variables:
            continue
        found = next((v for v in ds.variables if str(v).lower() in names), None)
        if found is None:
            if target == "time" and not any(d.lower() == "time" for d in ds.dims):
                sys.exit(f"{path}: missing coordinate/variable 'time'")
            if target != "time":
                sys.exit(f"{path}: missing coordinate/variable '{target}' (looked for {', '.join(names)})")
            found = next(d for d in ds.dims if d.lower() == "time")
        if found in ds.variables and ds[found].ndim > 1:
            sys.exit(f"{path}: '{found}' is {ds[found].ndim}-D (curvilinear WRF grid); only regular lat/lon grids are supported "
                     "- regrid first (e.g. cdo remapbil)")
        if found in ds.dims or found not in ds.variables:
            ds = ds.rename({found: target})
        else:
            dim = ds[found].dims[0]
            ds = ds.set_coords(found).swap_dims({dim: found}).rename({found: target})
    return ds.sortby("lat")


def _std(ds, name):
    """lazy float64 DataArray with dims (time, lat, lon); singleton extras dropped, time added if missing"""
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
    """best (var, agg) among cands[canon]; `order` lists preferred aggregations (None = no suffix);
    anything else not excluded is accepted last."""
    best = None
    for v, a in cands.get(canon, []):
        if a in exclude:
            continue
        r = order.index(a) if a in order else len(order)
        if best is None or r < best[0]:
            best = (r, v, a)
    return None if best is None else (best[1], best[2])


def resolve_variables(ds, sub_daily, notes):
    """map file variables to internal columns. Returns (res, unused) ; res[col] = dict(var, agg, canon)"""
    cands, unmatched = {}, []
    for v in ds.data_vars:
        da = ds[v]
        if not {"lat", "lon"} <= set(da.dims):
            continue                                        # time_bnds, forecast_reference_time, ...
        if "time" not in da.dims and ds.sizes.get("time", 1) != 1:
            continue                                        # static field
        canon, agg = parse_name(str(v))
        if canon:
            cands.setdefault(canon, []).append((str(v), agg))
        else:
            unmatched.append(str(v))
    gen = [None, "mean"] if sub_daily else ["mean", None]   # raw first for hourly data, period means first otherwise
    res = {}

    def put(col, canon, order, exclude=()):
        p = _pick(cands, canon, order, exclude)
        if p:
            res[col] = dict(var=p[0], agg=p[1], canon=canon)

    put("rain", "rain", [None, "sum"] if sub_daily else ["sum", None])
    if "rain" not in res and "rainnc" in cands:             # WRF native accumulated rain
        names = tuple([cands["rainnc"][0][0]] + ([cands["rainc"][0][0]] if "rainc" in cands else []))
        res["rain"] = dict(var=names, agg=None, canon="rainnc", cumulative=True)
    put("t2", "t2", gen, exclude=("max", "min", "sum"))
    put("tmax", "tmax", ["max", None, "mean"])
    if "tmax" not in res:
        put("tmax", "t2", ["max"], exclude=(None, "mean", "min", "sum"))
    put("tmin", "tmin", ["min", None, "mean"])
    if "tmin" not in res:
        put("tmin", "t2", ["min"], exclude=(None, "mean", "max", "sum"))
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
    """True if a precipitation series is an accumulation since model start (monotonic rise of the domain mean)"""
    if da.sizes["time"] < 2:
        return None
    m = np.asarray(da.mean(dim=("lat", "lon")).values, dtype=np.float64)
    d = np.diff(m)
    tol = 1e-6 + 1e-3 * np.nanmax(np.abs(m))
    return bool(np.all(d >= -tol) and m[-1] > m[0] + tol)


def _wind_dir(uu, vv):
    return (270.0 - np.degrees(np.arctan2(vv, uu))) % 360.0


def load_wrf_frames(nc_path, hourly=False, stride=3, mode="auto"):
    """
    Return (days, frame_labels, notes, start_ms, lons, lats, info).
    Sub-daily files (steps <= 12 h): daily EAT aggregates by default, --hourly / --mode hourly animates
    the (strided) steps, --mode weekly|monthly aggregates to EAT weeks / months.
    Daily, weekly, monthly (or other N-day) files: one frame per time step, nothing is re-aggregated.
    info carries the detected frequency, the variable matches and the aggregation of each column.
    """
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
            notes.append(f"forecast reference time (init): {frt:%Y-%m-%d %H:%M} UTC")
        except Exception:
            pass

    # ---- temporal resolution --------------------------------------------------------
    det = detect_frequency(ds, times, path, notes)
    notes.append(f"detected frequency: {det['freq']} ({det['source']})")
    in_freq, step_days, bnds = det["freq"], det["days"], det["bounds"]
    ov = (mode or "auto").lower()
    if ov != "auto":
        if not det["reliable"]:                                    # nothing in the file to contradict the user
            in_freq, step_days = ov, FREQ_NOMINAL_DAYS[ov]
            det["source"] = "--mode override"
            notes.append(f"--mode {ov}: frequency taken from the command line (the file itself gave no reliable time information)")
        elif ov != in_freq:
            notes.append(f"--mode {ov}: requested; the file's own time axis is {in_freq}")
    sub_daily = in_freq == "hourly"
    if sub_daily:
        out_freq = ov if ov != "auto" else ("hourly" if hourly else "daily")
        if hourly and ov in ("daily", "weekly", "monthly"):
            notes.append(f"--hourly ignored because --mode {ov} was given")
    else:
        out_freq = in_freq
        if hourly:
            notes.append(f"--hourly ignored: the file's time steps are {in_freq}, not sub-daily")
        if ov != "auto" and ov != in_freq and det["reliable"]:
            if FREQ_RANK.get(ov, 9) < FREQ_RANK.get(in_freq, 9):
                notes.append(f"cannot refine {in_freq} data to {ov}; showing one frame per {in_freq} step")
            else:
                notes.append(f"aggregating {in_freq} data to {ov} is not supported; showing one frame per {in_freq} step")

    res, unused = resolve_variables(ds, sub_daily, notes)
    agg = {}

    def describe(col):
        r = res[col]
        v = r["var"] if isinstance(r["var"], str) else "'+'".join(r["var"])
        return f"'{v}'" + (f" ({r['agg']} over the period)" if r["agg"] else "")

    # ---- wind source ----------------------------------------------------------------
    have_uv, have_ws = "u10" in res and "v10" in res, "wspd" in res
    wind = ("uv" if have_uv else "ws" if have_ws else None) if sub_daily else ("ws" if have_ws else "uv" if have_uv else None)
    cache = {}

    def A(col):
        if col not in cache:
            v = res[col]["var"]
            cache[col] = _std(ds, v) if isinstance(v, str) else sum(_std(ds, x) for x in v)
        return cache[col]

    def at(col, i):
        return A(col).isel(time=i).values

    def block(col, ii):
        return A(col).isel(time=list(ii)).values

    def temp(col, vals):
        return _to_celsius(vals, _units(ds, res[col]["var"]))

    def rain_cum(col):
        r = res[col]
        if r.get("cumulative"):
            return True
        if r["agg"] in ("sum", "mean", "max", "min"):
            return False
        c = _is_cumulative(A(col))
        return (c if c is not None else sub_daily)           # lone plain step: total over the period (coarse) / legacy cumulative (hourly)

    def rain_mm(col, vals):
        u = _units(ds, res[col]["var"]).strip().lower()
        return vals * 1000.0 if u in ("m", "metre", "metres", "meter", "meters") else vals

    cum = {}
    if "rain" in res:
        cum["rain"] = rain_cum("rain")
        what = "accumulated since model start, differenced per frame" if cum["rain"] else (
            "amount per time step, summed per frame" if sub_daily else "total for each period, used as stored")
        notes.append(f"rain <- {describe('rain')}: {what}")
        agg["rain"] = "sum" if (cum["rain"] or res["rain"]["agg"] in (None, "sum")) else res["rain"]["agg"]

    def wind_fields(i=None, ii=None):
        out = {}
        if wind == "uv":
            if ii is not None:
                uu, vv = np.nanmean(block("u10", ii), axis=0), np.nanmean(block("v10", ii), axis=0)
            else:
                uu, vv = at("u10", i), at("v10", i)
            out.update(u10=uu, v10=vv, wspd=np.hypot(uu, vv), wdir=_wind_dir(uu, vv))
        elif wind == "ws":
            ws = np.nanmean(block("wspd", ii), axis=0) if ii is not None else at("wspd", i)
            out["wspd"] = ws
            if have_uv:                                         # direction from the (mean) components
                uu = np.nanmean(block("u10", ii), axis=0) if ii is not None else at("u10", i)
                vv = np.nanmean(block("v10", ii), axis=0) if ii is not None else at("v10", i)
                out["wdir"] = _wind_dir(uu, vv)
        return out

    days, labels, dropped = [], [], []
    # ================================ A. sub-daily file ================================
    if sub_daily and out_freq == "hourly":
        idx = list(range(0, nt, max(1, int(stride))))
        if idx[-1] != nt - 1:
            idx.append(nt - 1)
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
                if col in res:
                    fields[col] = temp(col, at(col, i))
            if "cloud" in res:
                fields["cloud"] = _cloud_pct(at("cloud", i))
            for col in ("msl", "psfc"):
                if col in res:
                    fields[col] = _to_hpa(at(col, i), _units(ds, res[col]["var"]))
            for col in ("swdown", "olr"):
                if col in res:
                    fields[col] = at(col, i)
            fields.update(wind_fields(i=i))
            days.append(_frame_df(lons, lats, fields))
            labels.append(eat[i].strftime("%a %d %b %H:%M EAT"))
        out_adj = None
    # ============ B. sub-daily file aggregated to EAT days / weeks / months ============
    elif sub_daily:
        def key_of(t):
            if out_freq == "daily":
                return t.strftime("%Y-%m-%d")
            if out_freq == "weekly":
                return (t.normalize() - pd.Timedelta(days=t.weekday())).strftime("%Y-%m-%d")      # Monday
            return t.strftime("%Y-%m-01")
        groups = {}
        for i, t in enumerate(eat):
            groups.setdefault(key_of(t), []).append(i)
        keys = sorted(groups)
        notes.append(f"{out_freq} mode (EAT): {', '.join(keys) if len(keys) <= 8 else keys[0] + ' ... ' + keys[-1] + f' ({len(keys)} periods)'}")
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
                if "t2" in res:
                    fields["t2"] = np.nanmean(temp("t2", block("t2", ii)), axis=0)
                smax = "tmax" if "tmax" in res else "t2" if "t2" in res else None
                smin = "tmin" if "tmin" in res else "t2" if "t2" in res else None
                if smax: fields["tmax"] = np.nanmax(temp(smax, block(smax, ii)), axis=0)
                if smin: fields["tmin"] = np.nanmin(temp(smin, block(smin, ii)), axis=0)
            if "cloud" in res:
                fields["cloud"] = _cloud_pct(np.nanmean(block("cloud", ii), axis=0))
            for col in ("msl", "psfc"):
                if col in res:
                    fields[col] = np.nanmean(_to_hpa(block(col, ii), _units(ds, res[col]["var"])), axis=0)
            for col in ("swdown", "olr"):
                if col in res:
                    fields[col] = np.nanmean(block(col, ii), axis=0)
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
                    notes.append(f"{labels[-1]} is partial: data cover {span:.1f} of {want} days")
        # legacy: the instantaneous 2 m temperature is redundant next to max / min in aggregated mode
        if all({"tmax", "tmin", "t2"} <= set(d.columns) for d in days):
            dropped.append("t2")
        days = [(d.drop(columns=["t2"]) if {"tmax", "tmin", "t2"} <= set(d.columns) else d) for d in days]
        agg.update(tmax="max", tmin="min", t2="mean", cloud="mean", msl="mean", psfc="mean", swdown="mean", olr="mean", wspd="mean")
        out_adj = out_freq if out_freq in ("weekly", "monthly") else None
    # ====================== C. daily / weekly / monthly / N-day file ======================
    else:
        if det["bounds"] is None:
            notes.append("no time_bnds: each time value is taken as the start of its period" if in_freq != "monthly"
                         else "no time_bnds: each time value is taken as a date inside its month")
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
                if col in res:
                    fields[col] = temp(col, at(col, i))
            if "cloud" in res:
                fields["cloud"] = _cloud_pct(at("cloud", i))
            for col in ("msl", "psfc"):
                if col in res:
                    fields[col] = _to_hpa(at(col, i), _units(ds, res[col]["var"]))
            for col in ("swdown", "olr"):
                if col in res:
                    fields[col] = at(col, i)
            fields.update(wind_fields(i=i))
            days.append(_frame_df(lons, lats, fields))
            labels.append(_period_label(in_freq, s, e, step_days))
        for col in ("t2", "cloud", "msl", "psfc", "swdown", "olr"):
            if col in res:
                agg[col] = res[col]["agg"]
        if "tmax" in res: agg["tmax"] = "max"
        if "tmin" in res: agg["tmin"] = "min"
        if wind == "ws": agg["wspd"] = res["wspd"]["agg"]
        elif wind == "uv": agg["wspd"] = "mean"
        notes.append(f"{in_freq} data: one frame per time step ({nt}); values are shown as stored (no re-aggregation)")
        out_adj = in_freq if in_freq in ("weekly", "monthly", "custom") else None

    # ---- diagnostics: which file variable fed which column ----------------------------
    for col in ("rain", "tmax", "tmin", "t2", "cloud", "msl", "psfc", "swdown", "olr"):
        if col in res and col != "rain":
            notes.append(f"{col} <- {describe(col)}")
    if wind == "uv":
        notes.append(f"wspd <- hypot({describe('u10')}, {describe('v10')})" +
                     (" - speed of the mean wind vector, lower than the mean of the speeds" if out_freq != "hourly" else ""))
    elif wind == "ws":
        notes.append(f"wspd <- {describe('wspd')} (ready-made wind speed)")
    elif wind is None:
        notes.append("wind speed: neither u10+v10 nor a ready-made wind speed (ws10, wspd10, ...) found")
    if unused:
        notes.append("file variables not used: " + "; ".join(unused))

    if not days:
        sys.exit("no frames could be built from the NetCDF")
    start_ms = int(pd.Timestamp(eat[0].strftime("%Y-%m-%d"), tz="UTC").timestamp() * 1000)
    ds.close()
    info = dict(in_freq=in_freq, out_freq=out_freq, step_days=step_days, source=det["source"], adj=out_adj, agg=agg, dropped=dropped)
    return days, labels, notes, start_ms, lons, lats, info


# --------------------------------------------------------------------------------------
# 1d. parameter selection and period-aware titles
# --------------------------------------------------------------------------------------
NOUNS = {"rain": ("Precipitation", "precipitation"), "tmax": ("Temperature", "temperature"),
         "tmin": ("Temperature", "temperature"), "t2": ("2 m Air Temperature", "2 m air temperature"),
         "cloud": ("Cloud Cover", "cloud cover"), "msl": ("Mean Sea Level Pressure", "mean sea level pressure"),
         "wind": ("10 m Wind Speed", "10 m wind speed"), "psfc": ("Surface Pressure", "surface pressure"),
         "swdown": ("Downward Shortwave Radiation", "downward shortwave radiation"),
         "olr": ("Outgoing Longwave Radiation", "outgoing longwave radiation")}
# colour-bar edges for period rainfall totals (the registry levels are daily totals)
RAIN_LEVELS_PERIOD = {"weekly": [2, 5, 10, 20, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300],
                      "monthly": [5, 10, 25, 50, 75, 100, 150, 200, 250, 300, 400, 500, 600, 800]}


def localise(P, info, days):
    """copy of a registry entry with period-aware wording (weekly total, monthly mean ...); daily and
    hourly keep the original wording. Also drops the wind-direction aux grid when it was not built."""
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
    P["here"] = f"{adjw} {w_l}{nl} here"
    P["name"] = P["name"] + " - " + adjw.lower() + ((" " + word) if word and not (P["key"] in ("tmax", "tmin")) else "")
    if P["key"] == "rain":
        P["levels"] = RAIN_LEVELS_PERIOD["weekly" if (adj == "weekly" or info["step_days"] <= 10) and adj != "monthly" else "monthly"]
    return P


def resolve_registry(days, only=None):
    """pick the parameters that can be built from the available columns (+ data present).
    skipped = [(name, missing columns, key)]"""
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
            skipped.append((variants[-1]["name"], [c for c in variants[-1]["needs"] if c not in have], key))
    return out, skipped


def why_skipped(key, missing, info=None):
    if missing and info and missing[0] in info.get("dropped", []):
        return ("matched in the file but hidden in aggregated mode because Maximum and Minimum temperature are shown "
                "(use --hourly for instantaneous 2 m temperature)")
    if not missing:
        return "no valid data in the file"
    if key == "wind":
        return "needs u10+v10 or a ready-made wind speed (ws10, wspd10, wspd, ... with or without _mean/_max suffix)"
    return f"no file variable for '{missing[0]}' (accepted names: {accepted_names(missing[0])}; optional _mean/_sum/_max/_min suffix)"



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
# 3. Rasters (smoothed; one animated GIF per parameter, frames = time steps, base64)
# --------------------------------------------------------------------------------------
def render_frame(Z, extent, P, water=None, max_width=None):
    """one time step -> RGBA uint8 array [h, w, 4] with a transparent background.
    water = None -> Natural Earth ocean/lakes; or (ocean_geoms, lake_geoms) for the offline stub"""
    X0, X1, Y0, Y1 = extent
    W, H = X1 - X0, Y1 - Y0
    dpi = P["dpi"]
    if max_width and W * 0.8 * dpi > max_width:
        dpi = max_width / (W * 0.8)                         # keep GIF frames (and files) a sensible size
    fig = plt.figure(figsize=(W * 0.8, H * 0.8), dpi=dpi)
    fig.patch.set_alpha(0)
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
    fig.canvas.draw()
    rgba = np.array(fig.canvas.buffer_rgba(), dtype=np.uint8)      # copy; background stays transparent (alpha 0)
    plt.close(fig)
    return rgba


def build_gif(frames, P):
    """list of RGBA frames (identical size) -> dict(gif=animated GIF bytes, pngs=[one palette PNG per frame],
    distinct=number of different frames, size=(w, h)).
    One palette is built from ALL frames and shared by every frame (colours stay consistent along the time axis,
    the file stays small); the last palette index is the transparent colour. Frames use disposal 2, so each frame
    replaces the previous one. Pillow may merge identical neighbouring frames of the GIF into one longer frame, which
    is harmless for the stand-alone GIF (its total duration is unchanged). The page does NOT read the GIF back: it
    animates the per-frame PNGs written here from exactly the same indexed pixels, so no frame is ever lost."""
    nmax = max(2, min(int(P["ncolors"]), 255))
    samples = []
    for f in frames:
        sub = f[::3, ::3]
        samples.append(sub[sub[..., 3] >= GIF_ALPHA_CUT][:, :3])
    pix = np.concatenate(samples) if samples else np.zeros((0, 3), np.uint8)
    if len(pix) == 0:
        pix = np.full((1, 3), 255, np.uint8)
    pad = (-len(pix)) % 1024 or 0
    if pad: pix = np.concatenate([pix, np.repeat(pix[-1:], pad, axis=0)])
    mosaic = Image.fromarray(pix.reshape(-1, 1024, 3), "RGB")
    pal = mosaic.quantize(colors=nmax, method=Image.MEDIANCUT, dither=Image.NONE)
    flat = (pal.getpalette() or [])[:nmax * 3]
    flat = flat + [0] * (768 - len(flat))
    T = nmax                                                      # transparent index (free palette slot)
    flat[T * 3:T * 3 + 3] = [255, 255, 255]
    pal.putpalette(flat)
    out_frames, pngs, hashes = [], [], set()
    for f in frames:
        q = Image.fromarray(np.ascontiguousarray(f[..., :3]), "RGB").quantize(palette=pal, dither=Image.NONE)
        idx = np.array(q, dtype=np.uint8)
        idx[f[..., 3] < GIF_ALPHA_CUT] = T
        hashes.add(zlib.crc32(idx.tobytes()))
        g = Image.fromarray(idx, "P"); g.putpalette(flat)
        out_frames.append(g)
        pb = io.BytesIO(); g.save(pb, format="PNG", transparency=T, optimize=True)   # same indexed pixels as the GIF frame
        pngs.append(pb.getvalue())
    buf = io.BytesIO()
    out_frames[0].save(buf, format="GIF", save_all=True, append_images=out_frames[1:], duration=GIF_FRAME_MS,
                       loop=0, transparency=T, disposal=2, optimize=False)
    return dict(gif=buf.getvalue(), pngs=pngs, distinct=len(hashes), size=out_frames[0].size)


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


def line_path(g):
    """(Multi)LineString -> SVG path data ('' for anything else / empty)"""
    if g is None or g.is_empty:
        return ""
    parts = [g] if g.geom_type == "LineString" else [p for p in getattr(g, "geoms", []) if p.geom_type == "LineString"]
    return "".join("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in p.coords) for p in parts if len(p.coords) > 1)


def inner_lines(children, parent, tol_cap):
    """Boundaries between the child areas of one parent (constituencies of a county, wards of a constituency) as ONE
    de-duplicated line path: each shared edge appears once, and the parent's own outline is left out (the page draws it
    separately). Dotted lines need this - two overlapping outlines would give a messy double dotted line. Returns None if
    anything fails, and the page then falls back to the plain per-area outlines."""
    try:
        u = unary_union([c.boundary for c in children])
        if len(children) > 1 and u.geom_type == "MultiLineString":
            u = shapely.line_merge(u)
        u = u.difference(parent.boundary.buffer(2e-5))
        tol = min(tol_cap, 0.03 * np.sqrt(parent.area))
        return line_path(u.simplify(tol))
    except Exception as e:                                      # never let a geometry oddity stop the build
        print(f"WARNING: could not de-duplicate area outlines ({e}); using per-area outlines", flush=True)
        return None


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
                    mm=mm, cells=int(len(idx)), near=near, _g=g)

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
    # de-duplicated dotted line-work (see inner_lines); the original geometries are dropped again afterwards
    for c in counties.values():
        c["ci"] = inner_lines([x["_g"] for x in c["cons"]], c["_g"], 0.004) if c["cons"] else None
        for x in c["cons"]:
            x["wl"] = inner_lines([w["_g"] for w in x["wards"]], x["_g"], 0.005) if x["wards"] else None
    for c in counties.values():
        for x in c["cons"]:
            for w in x["wards"]: w.pop("_g", None)
            x.pop("_g", None)
        c.pop("_g", None)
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


def county_lines(gadm, extent, tol=0.004):
    """ONE dotted line-work path for the county boundaries. Every shared boundary appears once (unary_union nodes the
    boundaries and drops the doubled edges); drawing each county outline separately would lay two dotted lines over the
    same edge, with different dash phases, and read as a messy double dotted line. The county polygons themselves
    stay in the page as invisible hover / click targets."""
    X0, X1, Y0, Y1 = extent
    clip = box(X0 - 0.2, Y0 - 0.2, X1 + 0.2, Y1 + 0.2)
    parts = [shape(f["geometry"]).boundary for f in gadm[1]]
    u = unary_union(parts)
    if u.geom_type == "MultiLineString":
        u = shapely.line_merge(u)
    u = u.intersection(clip).simplify(tol)
    out = []
    for g in ([u] if u.geom_type == "LineString" else list(getattr(u, "geoms", []))):
        if g.geom_type == "LineString" and len(g.coords) > 1:
            out.append("M" + "L".join(f"{x:.3f},{-y:.3f}" for x, y in g.coords))
    return "".join(out)


# --------------------------------------------------------------------------------------
# 6. Assemble the page
# --------------------------------------------------------------------------------------
J = lambda o: json.dumps(o, separators=(",", ":"))


def js_params(plist, days=None, distinct=None):
    """the registry as the JS PARAMS config (legend colours / ticks, units, labels)"""
    out = []
    for P in plist:
        cols = P["colors"] if P["legend"] == "edges" else [P["under"]] + P["colors"] + [P["over"]]
        out.append(dict(key=P["key"], name=P["name"], title=P["title"], usfx=P["usfx"], here=P["here"],
                        ext="lowest" if P["ext"] == "min" else "max", ltitle=P["ltitle"], colors=cols,
                        labels=P["levels"], center=(P["legend"] == "open"), dec=P["dec"], fx=P["fx"],
                        off=P["off"], scale=P["scale"], aux=P.get("aux", ""),
                        cov=[round(float(d[P["col"]].notna().mean()), 3) for d in days] if days else [],
                        distinct=(distinct[len(out)] if distinct else None)))
    return out


def count_time_steps(nc_path):
    """number of time steps of the file (None if it cannot be told); only used to choose the animation stride"""
    try:
        with xr.open_dataset(nc_path) as ds:
            dim = next((d for d in ds.dims if str(d).lower() in ("time", "valid_time", "xtime")), None)
            return int(ds.sizes[dim]) if dim else None
    except Exception:
        return None


def url_of(path, base):
    """relative URL (forward slashes, percent-encoded) of `path` as seen from the folder `base`"""
    import os
    from urllib.parse import quote
    return "/".join(quote(x) for x in Path(os.path.relpath(Path(path).resolve(), Path(base).resolve())).parts)


def main():
    global GIF_FRAME_MS
    ap = argparse.ArgumentParser(description="Build Kenya WRF NetCDF → interactive HTML weather explorer")
    ap.add_argument("--nc", required=True, help="WRF CF NetCDF path (e.g. wrf_20261028T03Z.nc)")
    ap.add_argument("--only", nargs="*", help="parameter keys only: rain tmax tmin t2 cloud msl wind psfc swdown olr")
    ap.add_argument("--out", default="kenya_wrf_explorer_animated.html")
    ap.add_argument("--assets-dir", default=None, help="folder for the GIFs and frame images (default: <out name>_files, "
                    "next to the HTML; keep it together with the HTML)")
    ap.add_argument("--gif-dir", default=None, help="folder for the stand-alone GIF files (default: <assets-dir>/gif)")
    ap.add_argument("--inline", action="store_true", help="embed every frame and GIF in the HTML (ONE self-contained file, but "
                    "large: roughly 100-300 KB per frame); default = separate files next to the HTML")
    ap.add_argument("--max-frames", type=int, default=MAX_FRAMES, help="maximum animation frames (sub-daily files get a larger "
                    "--stride automatically; default %d)" % MAX_FRAMES)
    ap.add_argument("--min-frames", type=int, default=MIN_FRAMES, help="a sub-daily file that would give fewer daily frames than this "
                    "is animated hourly instead, unless --mode daily is given (default %d; 0 = never)" % MIN_FRAMES)
    ap.add_argument("--gif-width", type=int, default=GIF_MAX_WIDTH, help="maximum GIF frame width in pixels (default %d)" % GIF_MAX_WIDTH)
    ap.add_argument("--gif-ms", type=int, default=GIF_FRAME_MS, help="frame delay inside the GIF files in ms (default %d)" % GIF_FRAME_MS)
    ap.add_argument("--cache", default="cache", help="folder for GADM / Natural Earth cache")
    ap.add_argument("--hourly", action="store_true", help="animate hourly (or strided) fields instead of daily aggregates "
                    "(sub-daily files only; same as --mode hourly)")
    ap.add_argument("--mode", "--freq", dest="mode", type=str.lower, default="auto", choices=MODE_CHOICES,
                    help="temporal resolution. auto (default) detects it from the file. Otherwise it overrides the "
                         "detection when the file cannot tell (e.g. a single time step with no time_bnds); for a "
                         "sub-daily file it chooses the output: hourly = animate steps, daily|weekly|monthly = aggregate "
                         "to EAT days / weeks / months")
    ap.add_argument("--stride", type=int, default=3, help="with --hourly, keep every Nth time step (default 3)")
    ap.add_argument("--offline-stub-from-html", metavar="OLD.html",
                    help="TEST ONLY: reuse boundaries from an earlier explorer HTML")
    a = ap.parse_args()
    GIF_FRAME_MS = max(10, int(round(a.gif_ms / 10.0)) * 10)      # GIF delays are in 1/100 s
    cache = Path(a.cache)
    cache.mkdir(parents=True, exist_ok=True)

    log("reading WRF NetCDF")
    nsteps = count_time_steps(a.nc)
    stride = max(1, int(a.stride))
    if nsteps and (a.hourly or a.mode == "hourly") and -(-nsteps // stride) > a.max_frames:
        stride = -(-nsteps // a.max_frames)
        log(f"  {nsteps} time steps would give more than --max-frames {a.max_frames} frames: using --stride {stride}")
    days, frame_labels, notes, start_ms, lons, lats, info = load_wrf_frames(a.nc, hourly=a.hourly, stride=stride, mode=a.mode)
    if (info["in_freq"] == "hourly" and info["out_freq"] == "daily" and len(days) < a.min_frames
            and not a.hourly and a.mode == "auto" and nsteps and nsteps > len(days)):
        stride = max(1, -(-nsteps // a.max_frames), min(int(a.stride), max(1, nsteps // max(a.min_frames, 4))))
        log(f"  daily aggregation gives only {len(days)} frame(s) - nothing to animate. Switching to hourly frames "
            f"(--stride {stride}). Use --mode daily to force daily frames.")
        days, frame_labels, notes, start_ms, lons, lats, info = load_wrf_frames(a.nc, hourly=True, stride=stride, mode="auto")
    for n in notes:
        log("  note:", n)
    log(f"frequency: input {info['in_freq']} -> output {info['out_freq']} frames ({info['source']})")
    plist, skipped = resolve_registry(days, a.only)
    have = [c for c in days[0].columns]
    log("columns found:", " ".join(have))
    for n, m, key in skipped:
        log(f"  parameter '{n}' not offered: " + why_skipped(key, m, info))
    if not plist:
        sys.exit("no parameter can be built from the NetCDF variables present (see the notes above for what was matched "
                 "and what was skipped); use --mode if the time resolution was detected wrongly")
    plist = [localise(P, info, days) for P in plist]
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

    log(f"rendering {len(plist) * len(days)} raster frames into {len(plist)} animated GIFs (this takes a few minutes)")
    out_html = Path(a.out)
    out_html.parent.mkdir(parents=True, exist_ok=True)
    assets = Path(a.assets_dir) if a.assets_dir else out_html.parent / (out_html.stem + "_files")
    gif_dir = Path(a.gif_dir) if a.gif_dir else assets / "gif"
    frames_dir = assets / "frames"
    gif_dir.mkdir(parents=True, exist_ok=True)
    if not a.inline:
        frames_dir.mkdir(parents=True, exist_ok=True)
    data_uri = lambda b, mime: f"data:{mime};base64," + base64.b64encode(b).decode()
    frame_urls, gif_urls, distinct = [], [], []
    for P in plist:
        row = []
        blank = None
        for k, d in enumerate(days):
            if not d[P["col"]].notna().any():
                if blank is None:
                    blank = render_frame(to_grid(d, P["col"], lons, lats), extent, P, water, a.gif_width)
                row.append(blank)
                log(f"  {P['key']} frame {k + 1}: NO DATA")
                continue
            row.append(render_frame(to_grid(d, P["col"], lons, lats), extent, P, water, a.gif_width))
            log(f"  {P['key']} frame {k + 1}/{len(days)} rendered")
        res = build_gif(row, P)
        del row, blank
        gpath = gif_dir / f"{P['key']}.gif"
        gpath.write_bytes(res["gif"])
        if a.inline:
            frame_urls.append([data_uri(b, "image/png") for b in res["pngs"]])
            gif_urls.append(data_uri(res["gif"], "image/gif"))
        else:
            fl = []
            for k, b in enumerate(res["pngs"]):
                fp = frames_dir / f"{P['key']}_{k + 1:02d}.png"
                fp.write_bytes(b)
                fl.append(url_of(fp, out_html.parent))
            frame_urls.append(fl)
            gif_urls.append(url_of(gpath, out_html.parent))
        distinct.append(res["distinct"])
        w_, h_ = res["size"]
        log(f"  {P['key']}: GIF {len(res['gif']) / 1e6:.2f} MB; {len(res['pngs'])} frames "
            f"({sum(map(len, res['pngs'])) / 1e6:.2f} MB as PNG), {w_}x{h_} px, {res['distinct']} distinct -> {gpath}")
        if res["distinct"] < 2 and len(days) > 1:
            log(f"  WARNING: every frame of '{P['key']}' is identical (the values do not change in time in this file), "
                "so this layer cannot visibly animate")
        del res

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
    lines["clines"] = county_lines(gadm, extent)
    log(f"  international borders: solid ({len(lines['border'])} chars of path); county lines: dotted, shared edges drawn once ({len(lines['clines'])} chars)")

    meta = dict(x0=round(X0, 4), y0=round(-Y1, 4), w=round(W, 4), h=round(H, 4))
    tokens = {
        "ASPECT": f"{W:.4f} / {H:.4f}", "VB": f"{meta['x0']} {meta['y0']} {meta['w']} {meta['h']}",
        "X0": meta["x0"], "Y0": meta["y0"], "W": meta["w"], "H": meta["h"],
        "LAKE": lines["lake"], "COAST": lines["coast"], "BORDER": lines["border"], "CLINES": lines["clines"],
        "DATA": J(admin).replace("</", "<\\/"), "META": J(meta), "GRID": J(gmeta), "GRID_P": J(grids),
        "GRID_AUX": J(aux), "FRAMES": J(frame_urls).replace("</", "<\\/"), "GIF_URLS": J(gif_urls).replace("</", "<\\/"),
        "GIF_MS": GIF_FRAME_MS, "INLINE": "true" if a.inline else "false", "ASSETS_NAME": json.dumps(url_of(assets, out_html.parent)),
        "PARAMS": J(js_params(plist, days, distinct)), "START_MS": start_ms,
        "NDAYS": len(days), "FRAME_LABELS": J(frame_labels),
    }
    html = TEMPLATE
    for k, v in tokens.items():
        html = html.replace(f"%%{k}%%", str(v))
    left = re.findall(r"%%[A-Z0-9_]+%%", html)
    if left:
        sys.exit(f"unreplaced template tokens: {set(left)}")
    out_html.write_text(html, encoding="utf-8")
    log(f"wrote {a.out} ({len(html) / 1e6:.1f} MB)" + ("" if a.inline else f"; keep the folder '{assets}' next to it"))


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
.ln.border{stroke:#111;stroke-width:3.0px;stroke-dasharray:none;stroke-linecap:butt}   /* INTERNATIONAL borders: SOLID */
/* LOCAL borders (counties, constituencies, wards): DOTTED = zero-length dashes with round caps = round dots */
.ln.clines{stroke:#3a3a3a;stroke-width:1.8px;stroke-dasharray:.1 4.6;stroke-linecap:round}
.county{fill:transparent;stroke:none;cursor:pointer;transition:fill .3s ease}          /* hover / click target only; its outline is the dotted .clines path */
.county:hover{fill:var(--hover)}
.only .county{pointer-events:none}
.only .ln.clines{display:none}
.inner{fill:none;stroke:#3a3a3a;stroke-width:1.8px;stroke-dasharray:.1 6;stroke-linecap:round;vector-effect:non-scaling-stroke;pointer-events:none;stroke-linejoin:round}
.inner2g path{fill:none;stroke:#555;stroke-width:1.2px;stroke-dasharray:.1 4;stroke-linecap:round;vector-effect:non-scaling-stroke;pointer-events:none;stroke-linejoin:round}
.inner2g{pointer-events:none}
.ctx{fill:none;stroke:#d9776e;stroke-width:1.8px;stroke-dasharray:.1 5;stroke-linecap:round;vector-effect:non-scaling-stroke;pointer-events:none}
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
.bkey{display:flex;flex-wrap:wrap;gap:4px 18px;margin-top:8px;padding-top:7px;border-top:1px solid #e3e8ec;font-size:.78rem;color:#14212b}
.bk{display:inline-flex;align-items:center;gap:7px}
.bk svg{width:38px;height:10px;flex:none;overflow:visible}
.bk .ks{stroke:#111;stroke-width:3;stroke-dasharray:none}
.bk .kd{stroke:#3a3a3a;stroke-width:1.8;stroke-dasharray:.1 4.6;stroke-linecap:round}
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
.gifstat{font-size:.8rem;color:var(--muted)}
.gifdl{font-size:.82rem;color:var(--accent);cursor:pointer;text-decoration:underline;white-space:nowrap}
.stamp{position:absolute;top:10px;right:10px;z-index:3;pointer-events:none;background:rgba(20,33,43,.86);color:#fff;font-weight:700;font-size:.86rem;line-height:1.25;padding:6px 11px;border-radius:7px;box-shadow:0 1px 4px rgba(0,0,0,.3);text-align:right;max-width:70%}
.stamp small{display:block;font-weight:600;opacity:.8;font-size:.74rem}
.loading{position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:4;display:flex;align-items:center;gap:9px;background:rgba(20,33,43,.9);color:#fff;font-size:.86rem;font-weight:600;padding:7px 14px;border-radius:999px;pointer-events:none;box-shadow:0 1px 6px rgba(0,0,0,.35)}
.loading[hidden]{display:none}
.spin{width:15px;height:15px;border:3px solid rgba(255,255,255,.35);border-top-color:#fff;border-radius:50%;animation:spin .8s linear infinite;flex:none}
@keyframes spin{to{transform:rotate(360deg)}}
.banner{position:absolute;left:10px;right:10px;top:54px;z-index:5;background:#fff3cd;color:#4a3b00;border:1px solid #e0c36a;border-radius:7px;padding:9px 12px;font-size:.86rem;line-height:1.35}
.banner[hidden]{display:none}
.note{color:var(--muted);font-size:.85rem;margin:6px 2px 0}
.note[hidden]{display:none}
.fx{transition:opacity .2s ease}
.fx-out{opacity:0}
.rl{will-change:opacity}
#fx{pointer-events:none}
#fx *{pointer-events:none}
#fx .fxr,#fx .fxt{display:none}
svg.nofx #fx{display:none!important}
svg.nofx .ln.clines,svg.nofx .county,svg.nofx .selp{animation:none!important}
/* calm: no decorative animation while playing or zoomed to a constituency / ward (keeps frames cheap) */
svg.calm #fx{display:none!important}
svg.calm .ln.clines,svg.calm .county,svg.calm .selp,svg.calm .fin,svg.calm .fxr,svg.calm .fxt,svg.calm.intro,svg.calm.intro .ln.clines{animation:none!important}
/* ward outlines are hidden while the view is animating */
svg.moving #inner2{display:none}
svg.zoomed #fx{opacity:0}
#fx{transition:opacity .4s}
@media (prefers-reduced-motion:no-preference){
  .mapbox svg.intro{animation:intro .95s cubic-bezier(.2,.7,.2,1) both;transform-origin:50% 50%}
  svg.intro .ln.clines{animation:fadein 1.4s ease .3s both}
  svg[data-fx="rain"] #fx .fxr{display:block}
  svg[data-fx="temp"] #fx .fxt{display:block}
  .fxr .streaks{animation:fall 1.15s linear infinite}
  .fxr .sweep{animation:sweep 7s ease-in-out infinite}
  .fxr.shim{animation:shim 4.5s ease-in-out infinite alternate}
  .fxt{animation:breathe 7s ease-in-out infinite alternate}
  .fin{animation:fadein .6s ease both}
  .selp.fin{animation:fadein .6s ease both,pulse 2.6s ease-in-out .6s infinite alternate}
  svg.busy *{animation-play-state:paused!important}
}
@media (prefers-reduced-motion:reduce){
  .fx,#fx,.anim button{transition:none}
}
@keyframes intro{from{opacity:0;transform:scale(.94)}to{opacity:1;transform:scale(1)}}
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
      <div class="stamp" id="stamp" aria-hidden="true"></div>
      <div class="loading" id="loading" hidden role="status"><span class="spin"></span><span id="loadtxt">Loading frames…</span></div>
      <div class="banner" id="banner" hidden role="alert"></div>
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
        <g id="lines" fill="none"><path d="%%LAKE%%" class="ln lake"/><path d="%%CLINES%%" class="ln clines"/><path d="%%COAST%%" class="ln coast"/><path d="%%BORDER%%" class="ln border"/></g>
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
        <button id="prev" type="button" aria-label="Previous time step (Left arrow)" title="Previous time step (Left arrow)">&#8249;</button>
        <button id="play" type="button" class="play" aria-label="Pause forecast loop (Space)" title="Play / Pause (Space)" aria-pressed="true">&#10074;&#10074; Pause</button>
        <button id="next" type="button" aria-label="Next time step (Right arrow)" title="Next time step (Right arrow)">&#8250;</button>
        <div class="track">
          <input id="dslide" type="range" min="1" max="7" step="1" value="1" aria-label="Forecast time scrubber">
          <div class="pbar" aria-hidden="true"><i id="pfill"></i></div>
          <div class="stk" id="stk" aria-hidden="true"></div>
        </div>
        <div class="dlab" id="dlab" aria-live="polite"></div>
        <div class="speed-wrap">
          <label for="speed" class="speed-lbl">Speed:</label>
          <select id="speed" aria-label="Playback speed">
            <option value="1200">0.5×</option>
            <option value="600" selected>1×</option>
            <option value="300">2×</option>
            <option value="150">4×</option>
          </select>
        </div>
        <button id="fxbtn" type="button" aria-pressed="true" title="Toggle map effects">Effects: On</button>
        <span id="gifstat" class="gifstat" role="status" aria-live="polite"></span>
        <a id="gifdl" class="gifdl" href="#" download="layer.gif" title="Download this layer as an animated GIF">Download GIF</a>
        <a id="gifview" class="gifdl" href="#" target="_blank" rel="noopener" title="Open the animated GIF of this layer in a new tab">View GIF</a>
      </div>
      <div class="legend">
        <p class="ttl" id="ltitle"></p>
        <div class="ramp" id="ramp"></div>
        <div class="ticks" id="ticks"></div>
        <div class="bkey" role="group" aria-label="Border key">
          <span class="bk"><svg viewBox="0 0 38 10" aria-hidden="true"><line class="ks" x1="1" y1="5" x2="37" y2="5"/></svg>International border (solid)</span>
          <span class="bk"><svg viewBox="0 0 38 10" aria-hidden="true"><line class="kd" x1="1" y1="5" x2="37" y2="5"/></svg>Counties, constituencies &amp; wards (dotted)</span>
        </div>
      </div>
    </div>
    <p class="note" id="motionNote" hidden>Your system asks for reduced motion: decorative map effects are off, but the weather loop still plays. Press Pause (or Space) to stop it.</p>
    <p class="hint">Choose a county, then a ward, or click a county on the map. Press Space to Play/Pause, &larr;/&rarr; to step through time.</p>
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
const FRAMES=%%FRAMES%%;      // [parameter][day] -> URL of the frame image (relative file, or a data: URI with --inline); palette PNG cut from the GIF's own pixels
const GIF_URLS=%%GIF_URLS%%;  // [parameter] -> URL of the animated GIF of that parameter (download / view link)
const GIF_MS=%%GIF_MS%%;      // frame delay stored in the GIF files
const INLINE=%%INLINE%%, ASSETS=%%ASSETS_NAME%%;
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
let playing=false, tStart=0, raf=0, zraf=0, settleT=0, lastLS=0, lblRaf=0, lastNow=0, freezeUntil=0, userPaused=false;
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
  freezeUntil=performance.now()+350;                // the loop holds its frame while the view changes and resumes right after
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
  innerEl.setAttribute('d', w ? '' : s ? (s.wl!=null ? s.wl : s.wards.map(x=>x.d).join('')) : (c.ci!=null ? c.ci : c.cons.map(x=>x.d).join('')));   // de-duplicated dotted line-work when the builder made it
  if(!w&&!s){                                    // county: wards, one path per constituency, culled to the view
    const fr=document.createDocumentFragment();
    c.cons.forEach(x=>{const p=document.createElementNS(NS,'path'); p.setAttribute('d',x.wl!=null?x.wl:x.wards.map(y=>y.d).join('')); p._bb=x.bbox; p._vis=true; fr.appendChild(p);});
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
// ---------- animated GIF layers, shown frame by frame ----------
// Python wrote every parameter as an animated GIF AND as one palette-PNG per frame cut from the very same pixels.
// The page plays those frames in ONE map overlay (two stacked <image> elements: the bottom one holds the frame that is
// on screen, the top one fades the next frame in). Nothing is decoded in JS, nothing is fetched or drawn on a canvas,
// so it works when the HTML is opened straight from disk (file://).
const frameImgs=PARAMS.map(()=>[]);                              // [param][k] -> Image object, kept alive so the decoded bitmap stays cached
const frameState=PARAMS.map(()=>new Array(NDAYS).fill(0));       // 0 idle, 1 loading, 2 ready, 3 failed
const loadedCount=p=>frameState[p].reduce((n,x)=>n+(x===2),0);
const loadingEl=$('loading'), loadTxt=$('loadtxt'), bannerEl=$('banner'), stampEl=$('stamp'), gifStat=$('gifstat'), gifDl=$('gifdl'), gifView=$('gifview');
function updLoading(){
  const n=loadedCount(PARAM);
  const bad=frameState[PARAM].some(x=>x===3);
  if(bad){
    bannerEl.hidden=false;
    bannerEl.textContent=INLINE?'Some frame images could not be decoded by this browser.'
      :'The frame images could not be loaded from the folder "'+ASSETS+'" . Keep that folder next to this HTML file (same place, same name), or serve the pair with "python -m http.server" and open it at http://localhost:8000/ - or rebuild with --inline.';
  }
  if(n<NDAYS&&!bad){ loadingEl.hidden=false; loadTxt.textContent='Preparing animation '+n+'/'+NDAYS+' \u00b7 '+PARAMS[PARAM].name; }
  else loadingEl.hidden=true;
  gifStat.textContent=n<NDAYS&&!bad?n+'/'+NDAYS+' frames loaded':'';
}
function loadFrame(p,k){
  const i=k-1;
  if(frameState[p][i]===2||frameState[p][i]===3) return Promise.resolve(frameState[p][i]===2);
  if(frameImgs[p][i]) return frameImgs[p][i]._pr;
  frameState[p][i]=1;
  const im=new Image(); frameImgs[p][i]=im;
  im._pr=new Promise(res=>{
    let tries=0;
    const fin=ok=>{frameState[p][i]=ok?2:3; if(p===PARAM) updLoading(); res(ok);};
    im.onload=()=>{ (im.decode?im.decode().catch(()=>{}):Promise.resolve()).then(()=>fin(true)); };
    im.onerror=()=>{ if(++tries<3) setTimeout(()=>{im.src=FRAMES[p][i]+(INLINE?'':(FRAMES[p][i].indexOf('?')<0?'?':'&')+'r='+tries);},300*tries); else fin(false); };
    im.src=FRAMES[p][i];
  });
  return im._pr;
}
const prep=(p,k)=>loadFrame(p,k);
// background loading: the shown parameter first (starting at the current frame), the other parameters afterwards
const loadQ=[]; let loadActive=0;
function pumpQ(){
  while(loadActive<4&&loadQ.length){
    const [p,k]=loadQ.shift(); if(frameState[p][k-1]!==0) continue;
    loadActive++; loadFrame(p,k).then(()=>{loadActive--;pumpQ();});
  }
}
function enqueueParam(p,from,front){
  const it=[]; for(let j=0;j<NDAYS;j++) it.push([p,(from-1+j)%NDAYS+1]);
  if(front) loadQ.unshift(...it); else loadQ.push(...it);
  pumpQ();
}
function enqueueAll(first,from){
  enqueueParam(first,from,true);
  for(let j=1;j<PARAMS.length;j++) enqueueParam((first+j)%PARAMS.length,1,false);
}
// two stacked overlays. IMG_B (bottom) always carries the frame that is visible; IMG_T (top) loads the next one at
// opacity 0 and then appears (fades in, or switches instantly when the loop is fast or the view is zoomed). The images
// are never re-inserted into the DOM, so a swap can not flash an empty map.
const IMG_B=$('base'), IMG_T=$('base2'); let rtok=0, shownUri='';
function whenLoaded(el,uri){
  return new Promise(res=>{
    if(el.getAttribute('href')===uri) return res();
    let t=0; const fin=()=>{clearTimeout(t); el.removeEventListener('load',fin); el.removeEventListener('error',fin); res();};
    t=setTimeout(fin,600); el.addEventListener('load',fin); el.addEventListener('error',fin);
    el.setAttribute('href',uri);
  });
}
async function showRaster(p,k){
  const tok=++rtok;
  const ok=await prep(p,k);
  if(tok!==rtok||!ok) return;
  const uri=FRAMES[p][k-1];
  if(uri===shownUri) return;
  if(shownUri){ await whenLoaded(IMG_B,shownUri); if(tok!==rtok) return; }
  IMG_T.style.transition='none'; IMG_T.style.opacity='0';
  await whenLoaded(IMG_T,uri);
  if(tok!==rtok) return;
  const iv=+speedSel.value||600, fade=!!shownUri&&!st.c&&!REDUCE.matches&&!(playing&&iv<300);
  if(fade){
    void IMG_T.getBoundingClientRect();
    IMG_T.style.transition='opacity '+Math.min(260,Math.max(80,Math.round(iv*0.35)))+'ms ease'; IMG_T.style.opacity='1';
  } else IMG_T.style.opacity='1';
  shownUri=uri;
  const nxt=k%NDAYS+1; if(frameState[p][nxt-1]===0) loadFrame(p,nxt);
}
function updStamp(){
  const P=PARAMS[PARAM];
  stampEl.innerHTML=(NDAYS>1?(playing?'&#9654; ':'&#10074;&#10074; '):'')+esc(frameLabel(DAY))+'<small>'+esc(P.name)+(NDAYS>1?' &middot; frame '+DAY+'/'+NDAYS:'')+'</small>';
}

// Day change: raster, legend, text and value-grid lookups only. No DOM rebuilds, no per-area stat rewrites
// (tip text is computed on hover from the packed stats; hit areas are rebuilt only when the selection changes).
function setDay(k){
  DAY=k; daySel.value=k; parSel.value=PARAM;
  const P=PARAMS[PARAM];
  showRaster(PARAM,k);
  gifDl.href=GIF_URLS[PARAM]; gifDl.download=(P.key||'layer')+'.gif'; gifView.href=GIF_URLS[PARAM];
  updLoading(); updStamp();
  svg.dataset.fx=P.fx;
  const cv=(P.cov||[])[k-1]; let cn='';
  if(cv!=null&&cv<0.001) cn=' · No data for this frame';
  else if(cv!=null&&cv<0.97) cn=` · Data covers only ${Math.round(cv*100)}% of the map`;
  if(NDAYS<2) cn+=' · single time step: nothing to animate';
  else if(P.distinct===1) cn+=' · this layer has identical values at every time step, so it will not change';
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
parSel.addEventListener('change',()=>{PARAM=+parSel.value;enqueueParam(PARAM,DAY,true);setDay(DAY);updatePBar(DAY,0);if(playing)restartTimer();});
dslide.addEventListener('input',()=>{setDay(+dslide.value);if(playing)restartTimer();else updatePBar(+dslide.value,0);});
$('prev').addEventListener('click',()=>{setDay((DAY+NDAYS-2)%NDAYS+1);if(playing)restartTimer();else updatePBar(DAY,0);});
$('next').addEventListener('click',()=>{setDay(DAY%NDAYS+1);if(playing)restartTimer();else updatePBar(DAY,0);});
speedSel.addEventListener('change',()=>{if(playing)tStart=performance.now();});

// ---------- play / pause loop ----------
function restartTimer(){tStart=lastNow=performance.now();updatePBar(DAY,0);}
function tick(now){
  if(!playing) return;
  const dt=now-lastNow; lastNow=now;
  const iv=+speedSel.value||600;
  if(now<freezeUntil||svg.classList.contains('busy')||svg.classList.contains('moving')){   // zooming / panning: hold the frame
    tStart+=dt; raf=requestAnimationFrame(tick); return;
  }
  const k=(now-tStart)/iv;
  if(k>=1){
    const nextDay=DAY%NDAYS+1;
    if(frameState[PARAM][nextDay-1]===2){                      // advance only when the next frame is ready (no skipping)
      setDay(nextDay); tStart=now; updatePBar(nextDay,0);
    } else { loadFrame(PARAM,nextDay); updLoading(); updatePBar(DAY,1); }
  } else {
    updatePBar(DAY,k);
  }
  raf=requestAnimationFrame(tick);
}
function setPlaying(on){
  if(on&&NDAYS<2) on=false;
  playing=on; cancelAnimationFrame(raf); updCalm();
  playBtn.innerHTML=on?'&#10074;&#10074; Pause':'&#9654; Play';
  playBtn.setAttribute('aria-label',on?'Pause forecast loop (Space)':'Play forecast loop (Space)');
  playBtn.setAttribute('aria-pressed',on?'true':'false');
  if(on){
    svg.classList.remove('intro');
    enqueueParam(PARAM,DAY,true);
    restartTimer();
    raf=requestAnimationFrame(tick);
  } else {
    updatePBar(DAY,0);
  }
  updStamp();
}
playBtn.addEventListener('click',()=>{userPaused=playing; setPlaying(!playing);});
document.addEventListener('visibilitychange',()=>{if(playing)restartTimer();});
// "reduce motion" switches the decorative effects off, but the weather loop itself stays available and autoplays:
// the animation of the forecast is the content of this page, and Pause / the slider are always there.
function applyReduce(){
  $('motionNote').hidden=!REDUCE.matches;
  if(REDUCE.matches){ setFx(false); fxBtn.disabled=true; } else fxBtn.disabled=false;
  playBtn.disabled=NDAYS<2; if(NDAYS<2) playBtn.title='Only one time step in this file: nothing to animate';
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
    userPaused=playing; setPlaying(!playing);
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
enqueueAll(PARAM,1);
setPlaying(false);                                    // sets the button / stamp to their idle look; autoplay below flips them
// AUTOPLAY: starts as soon as the first frame of the shown parameter is on screen (add ?autoplay=0 to the address to start paused)
if(NDAYS>1&&!/[?&]autoplay=0/.test(location.search)){
  prep(PARAM,1).then(ok=>{ if(!userPaused&&!playing) setPlaying(true); });
}
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
