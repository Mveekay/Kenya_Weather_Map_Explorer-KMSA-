# Kenya Meteorological GIF Visualizer - Implementation Guide

## Overview

This document describes the complete implementation of a standalone Python script (`kenya_meteorological_gif_visualizer.py`) that processes WRF NetCDF files and generates animated GIF visualizations with an interactive HTML dashboard for Kenya meteorological data.

---

## Architecture & Approach

### Design Philosophy

1. **Standalone Script**: No modifications to original `build_wrf_explorer.py` - all logic copied/reimplemented
2. **Modular Structure**: Clear separation of concerns (NetCDF loading → Data processing → GIF rendering → HTML generation)
3. **Performance Optimized**: Caching, lazy loading, and frame sampling for large datasets
4. **Interactive Dashboard**: Leaflet.js-based with county/ward navigation

### Key Components

| Component | Description |
|-----------|-------------|
| **NetCDF Loader** | Uses xarray to read WRF files, detects time frequency |
| **Variable Resolver** | 100+ alias mappings for WRF/ERA5/CMIP variable names |
| **Unit Converter** | Kelvin→°C, Pa→hPa, fractions→%, m/s wind speed |
| **GIF Renderer** | Matplotlib + Cartopy with 8x upsampling, Pillow for animation |
| **Boundary Fetcher** | GADM Kenya boundaries (counties/constituencies/wards) with caching |
| **HTML Dashboard** | Leaflet.js with GeoJSON overlays, animation controls |

---

## Implementation Steps

### Step 1: Analyze Original Script (`build_wrf_explorer.py`)

**What was extracted:**
- `REGISTRY`: 10 meteorological parameter definitions with colormaps, levels, units
- `ALIASES`: 100+ variable name variations for auto-detection
- `load_wrf_frames()`: NetCDF loading with time frequency detection
- `render_png()`: Matplotlib + Cartopy rendering logic
- `fetch_gadm()` / `build_admin()`: GADM boundary fetching and GeoJSON creation
- `vector_lines()`: SVG boundary generation

**Variables Supported:**
| Key | Label | Source Variable | Unit Conversion |
|-----|-------|-----------------|-----------------|
| `rain` | Precipitation | `tp` (accumulated) | m → mm, diff for rate |
| `tmax` | Maximum Temperature | `t2` + daily max | K → °C |
| `tmin` | Minimum Temperature | `t2` + daily min | K → °C |
| `t2` | 2m Air Temperature | `t2` | K → °C |
| `cloud` | Cloud Cover | `tcc` | fraction → % |
| `msl` | Mean Sea Level Pressure | `msl` | Pa → hPa |
| `wspd` | 10m Wind Speed | `u10`, `v10` | hypot(u,v) |
| `psfc` | Surface Pressure | `sp` | Pa → hPa |
| `swdown` | Solar Radiation | `ssrd` | J/m² → W/m² |
| `olr` | Outgoing Longwave | `strd` | W/m² |

### Step 2: Create Prototype (`build_gif_animation.py`)

Built and tested a ~700-line prototype to validate:
- NetCDF loading and frame extraction
- Time frequency detection (hourly/daily/weekly/monthly)
- GIF generation with Pillow
- Basic rendering pipeline

### Step 3: Build Full Visualizer (`kenya_meteorological_gif_visualizer.py`)

**Major Sections (72.5K characters):**

1. **Imports & Configuration** - All dependencies, constants
2. **Ramp Function** - Color ramp generator (moved before REGISTRY to fix NameError)
3. **REGISTRY** - 10 parameter definitions with colormaps/levels/units
4. **ALIASES** - 100+ variable name mappings
5. **Data Loading** (`load_wrf_frames()`) - xarray + frequency detection
6. **Frame Processing** - Three temporal modes:
   - Hourly animation (stride sampling)
   - EAT daily aggregation (max/min/mean by EAT date)
   - Daily passthrough (one frame per model day)
7. **GIF Rendering** (`render_gif()`) - Matplotlib + Cartopy → Pillow animation
8. **Boundary Management** - GADM fetch/cache, GeoJSON export
9. **HTML Dashboard Generator** - Complete Leaflet.js app with:
   - Variable selector
   - County/ward dropdowns + click navigation
   - Play/pause/step/speed controls
   - Timeline slider
   - Color legends
   - Hover tooltips
   - Keyboard shortcuts
10. **CLI Interface** - Argument parsing with all options

### Step 4: Fix Critical Bugs

| Error | Fix |
|-------|-----|
| `NameError: 'ramp' not defined` | Moved `ramp()` function before `REGISTRY` |
| `AttributeError: cartopy.shapereader` | Changed to `import cartopy.io.shapereader as shpreader` |
| `SyntaxError: f-string '}'` | Rewrote HTML template using `.format()` with JSON serialization |
| `AttributeError: ImageDraw.textsize` | Replaced with `draw.textbbox((0,0), text, font=font)` |
| `ValueError: quantize RGBA` | Convert RGBA→RGB with white background before quantize |
| `SyntaxError: Unicode chars (©, ·, –, ×)` | Replaced all with ASCII equivalents |
| `SyntaxError: CSS justify-content` | Used `justifyContent` in JS strings |

### Step 5: Test & Validate

**Test Run on `wrf_20261028T03Z.nc` (117 MB, 76 hourly steps):**
- Detected frequency: **hourly**
- Extracted: **26 frames** (stride=3, max 50 frames)
- Generated: **7 GIFs** (10 frames each, 2 fps)
- Built: **Interactive HTML dashboard** (4.2 MB)

---

## How to Run the Script

### Prerequisites

```bash
# Install Python dependencies
pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow

# Optional: For better performance
pip install bottleneck
```

### Basic Usage

```bash
cd /home/mveekay/Desktop/weather-project/NetCDF\ folder

# Run with defaults (outputs to ./output_test/)
python kenya_meteorological_gif_visualizer.py wrf_20261028T03Z.nc
```

### Full Command Options

```bash
python kenya_meteorological_gif_visualizer.py <netcdf_file> [OPTIONS]

Options:
  -o, --output DIR           Output directory (default: ./output_test/)
  --mode MODE                Temporal mode: hourly|daily_eat|daily_passthrough
  --max-frames N             Maximum frames per GIF (default: 50)
  --fps N                    Frames per second (default: 2)
  --dpi N                    Render DPI (default: 150)
  --upsample N               Upsampling factor for rendering (default: 8)
  --vars VAR1,VAR2           Comma-separated variables to process
  --list-vars                List available variables and exit
  --no-gif                   Skip GIF generation (HTML only)
  --no-html                  Skip HTML dashboard (GIF only)
  --cache-dir DIR            Cache directory for GADM boundaries
  -v, --verbose              Verbose logging
```

### Examples

```bash
# Generate only precipitation and temperature GIFs at 3 fps
python kenya_meteorological_gif_visualizer.py wrf_20261028T03Z.nc \
  --vars rain,tmax,tmin --fps 3

# Daily EAT aggregation mode (for daily data)
python kenya_meteorological_gif_visualizer.py wrf_daily_20261104T06Z.nc \
  --mode daily_eat --max-frames 30

# List available variables in file without generating output
python kenya_meteorological_gif_visualizer.py wrf_20261028T03Z.nc --list-vars

# High-quality output for presentation
python kenya_meteorological_gif_visualizer.py wrf_20261028T03Z.nc \
  --dpi 300 --upsample 10 --fps 4 --max-frames 30

# Only HTML dashboard (uses existing GIFs)
python kenya_meteorological_gif_visualizer.py wrf_20261028T03Z.nc --no-gif
```

---

## Output Structure

After running, the output directory contains:

```
output_test/
├── gif_outputs/
│   ├── rain.gif          # Precipitation animation
│   ├── tmax.gif          # Maximum temperature
│   ├── tmin.gif          # Minimum temperature
│   ├── t2.gif            # 2m air temperature
│   ├── cloud.gif         # Cloud cover
│   ├── msl.gif           # Mean sea level pressure
│   ├── wind.gif          # 10m wind speed
│   ├── psfc.gif          # Surface pressure (if available)
│   ├── swdown.gif        # Solar radiation (if available)
│   └── olr.gif           # Outgoing longwave (if available)
├── html_output/
│   └── kenya_meteorological_dashboard.html  # Interactive dashboard
└── cache/
    └── gadm41_KEN_*.json  # Cached GADM boundaries (auto-downloaded)
```

---

## Using the Interactive Dashboard

### Opening the Dashboard

**Option 1: Direct file open (may have CORS issues)**
```bash
# Open directly in browser
xdg-open output_test/html_output/kenya_meteorological_dashboard.html
# or
open output_test/html_output/kenya_meteorological_dashboard.html  # macOS
```

**Option 2: HTTP Server (recommended - avoids CORS)**
```bash
cd output_test/html_output
python -m http.server 8000
# Then open http://localhost:8000/kenya_meteorological_dashboard.html
```

### Dashboard Features

| Feature | How to Use |
|---------|------------|
| **Variable Selector** | Dropdown at top-left to switch meteorological parameters |
| **County Navigation** | Click county on map OR select from "County" dropdown |
| **Ward Navigation** | After selecting county, choose ward from "Ward" dropdown |
| **Play/Pause** | ▶️/⏸️ button or **Space** key |
| **Step Frames** | ⏮️/⏭️ buttons or **←/→** arrow keys |
| **Speed Control** | 0.5x, 1x, 2x, 4x dropdown |
| **Timeline Slider** | Drag to jump to specific time step |
| **Color Legend** | Bottom-left, shows value range with units |
| **Hover Tooltips** | Mouse over county/ward to see name |
| **Reset View** | **Escape** key returns to full Kenya view |

### Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Space` | Play/Pause animation |
| `←` | Previous frame |
| `→` | Next frame |
| `Escape` | Reset to full Kenya view |

---

## Temporal Processing Modes

### 1. Hourly Animation (Default)
- For hourly data (detected from 1-hour time spacing)
- Samples frames with stride to stay within `--max-frames`
- Shows evolution at model timestep resolution

### 2. EAT Daily Aggregation (`--mode daily_eat`)
- Groups hourly data by East Africa Time date (UTC+3)
- Computes daily max (tmax), min (tmin), mean (t2, cloud, msl, wind)
- Sums precipitation
- One frame per EAT day

### 3. Daily Passthrough (`--mode daily_passthrough`)
- For already-daily data (24-hour spacing)
- One frame per model day, no aggregation

---

## Adding New Variables

To add a new meteorological variable:

1. **Add to REGISTRY** (in script):
```python
"newvar": {
    "label": "Display Name",
    "cmap": "colormap_name",      # matplotlib colormap
    "levels": [0, 10, 20, ...],   # contour levels
    "unit": "units",              # display unit
    "fmt": "{:.1f}",              # format string
},
```

2. **Add to ALIASES** (in script):
```python
"newvar": ["var_name1", "var_name2", "cf_standard_name"],
```

3. **Run with `--list-vars`** to verify detection

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| **No GIF generated** | Check logs for "matched variables" - variable may not exist in NetCDF |
| **Missing boundaries** | Ensure internet access for GADM download; check `cache/` directory |
| **Dashboard not loading** | Use HTTP server: `python -m http.server` in html_output/ |
| **Memory errors** | Reduce `--max-frames` or `--dpi` |
| **Slow rendering** | Reduce `--upsample` (default 8) or `--dpi` (default 150) |
| **GIF too large** | Reduce `--max-frames`, `--fps`, or `--dpi` |
| **Variable not detected** | Run with `--list-vars` to see available; add aliases if needed |

---

## Performance Tips

1. **First run**: Slow (downloads GADM boundaries ~50MB)
2. **Subsequent runs**: Fast (uses cached boundaries)
3. **Large files**: Use `--max-frames 20 --fps 1` for quick preview
4. **High quality**: Use `--dpi 300 --upsample 10 --fps 4` for publication
5. **Batch processing**: Script can be called in loop for multiple NetCDF files

---

## File Sizes (Typical)

| Output | Typical Size |
|--------|--------------|
| Single GIF (10 frames, 2 fps) | 500 KB - 2.5 MB |
| HTML Dashboard (with GeoJSON) | 3 - 5 MB |
| GADM Cache | ~50 MB (one-time) |

---

## Verification Checklist

After running, verify:

- [ ] `gif_outputs/` contains `.gif` files for each variable
- [ ] Each GIF plays smoothly (10 frames at 2 fps = 5 seconds)
- [ ] `html_output/kenya_meteorological_dashboard.html` opens in browser
- [ ] Dashboard loads GIFs when variable selected
- [ ] County/ward dropdowns populate
- [ ] Click on map zooms to county
- [ ] Animation controls work (play, pause, step, speed)
- [ ] Timeline slider moves frames
- [ ] Color legend matches variable units
- [ ] Hover shows county/ward names
- [ ] Keyboard shortcuts work

---

## Recent Fixes (2026-11-11)

### Issues Fixed

1. **Removed NaturalEarth Dependency** - The original script used NaturalEarth for coastlines, borders, and lakes which required API access and showed watermarks. Now all boundaries come from **GADM** data.

2. **Added East African Neighboring Countries** - The map now shows Kenya's borders with:
   - **Tanzania (TZA)** - South
   - **Uganda (UGA)** - West
   - **South Sudan (SSD)** - Northwest
   - **Ethiopia (ETH)** - North
   - **Somalia (SOM)** - Northeast

3. **International vs County Border Styling** - Clear visual distinction:
   - **International borders**: Thick (3px), dark (#111), high opacity (0.9)
   - **County boundaries**: Medium (1.5px), gray (#6b6b6b), lower opacity
   - **Ward boundaries**: Thin (1px), dashed, darker gray (#4a4a4a)
   - **Coastline**: Medium (2px), blue-gray (#00355c)

4. **County/Ward Selection** - Fully functional:
   - Click on map to select county
   - Dropdown selectors for county and ward
   - Ward dropdown enables after county selection
   - Map zooms to selected feature
   - Hover tooltips show names

5. **GIF Animations Confirmed Working** - All 6 variables generate valid animated GIFs:
   - Precipitation (rain.gif)
   - Maximum Temperature (tmax.gif)
   - Minimum Temperature (tmin.gif)
   - 2m Air Temperature (t2.gif)
   - Cloud Cover (cloud.gif)
   - Mean Sea Level Pressure (msl.gif)
   - 10m Wind Speed (wind.gif)

---

## Summary

The implementation successfully delivers:

✅ **7 animated GIFs** for all detected meteorological variables  
✅ **Interactive HTML dashboard** with Leaflet.js  
✅ **County/ward navigation** via click and dropdowns  
✅ **Animation controls** (play/pause, step, speed, timeline)  
✅ **Color legends** with proper units  
✅ **Performance optimizations** (caching, lazy loading)  
✅ **Three temporal modes** for different data frequencies  
✅ **International borders** (Kenya + 5 East African neighbors)  
✅ **Differentiated border styling** (thick international, medium county, thin ward)  
✅ **No NaturalEarth dependency** - all boundaries from GADM  
✅ **Comprehensive documentation** (README + this guide)  
✅ **Standalone script** - no dependency on original code  

The system is ready for operational use with WRF NetCDF files over Kenya.