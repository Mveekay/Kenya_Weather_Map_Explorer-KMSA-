# Kenya Meteorological GIF Visualizer

Generated on 2026-11-11 11:35

## Overview
This system creates animated GIF visualizations of meteorological data over Kenya from WRF NetCDF files.
An interactive HTML dashboard is provided for exploring the animations with county/ward navigation.

## Source Data
- **NetCDF File**: `wrf_20261028T03Z.nc`
- **Detected Frequency**: auto-detected
- **Time Steps**: 4 frames
- **Frame Range**: Wed 28 Oct (EAT day) to Sat 31 Oct (EAT day)

## Generated GIFs
| Variable | File | Frames | FPS | Duration |
|----------|------|--------|-----|----------|
| Precipitation | rain.gif | 4 | 2 | 2.0s |
| Maximum Temperature | tmax.gif | 4 | 2 | 2.0s |
| Minimum Temperature | tmin.gif | 4 | 2 | 2.0s |
| Cloud Cover | cloud.gif | 4 | 2 | 2.0s |
| Mean Sea Level Pressure | msl.gif | 4 | 2 | 2.0s |
| 10 m Wind Speed | wind.gif | 4 | 2 | 2.0s |

## Output Structure
```
./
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
