# Kenya Rainfall and Weather Explorer

This repository contains two Python builders and a ready-to-open HTML page for viewing Kenya forecast data. The builders use different input formats:

- `build_wrf_explorer.py` (recommended for the new workflow) reads a WRF NetCDF file and creates an interactive explorer for the variables available in that file.
- `new_parameter.py` reads seven daily text files and creates the older seven-day rainfall and temperature explorer.
- `index.html` is the existing pre-built seven-day page. Its data is embedded and does not refresh by itself.

## Build an explorer from a WRF NetCDF file

### 1. Install Python packages

Use Python 3.10 or newer. From the repository folder, create and activate a virtual environment, then install the packages:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
```

In Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`.

### 2. Prepare the input

The NetCDF file must include `time`, `lat`, and `lon` coordinates. Latitude and longitude must be one-dimensional. The script recognizes common WRF variable names for precipitation, temperature, cloud cover, pressure, and 10-metre wind; it builds layers only for variables it finds.

Raw sub-daily WRF data is grouped into daily frames by default. Dates shown in the explorer use East Africa Time (UTC+3). Pre-aggregated daily fields, such as `tp_sum`, `t2_max`, and `t2_min`, are used as supplied and are not aggregated again.

### 3. Generate the HTML explorer

```bash
python build_wrf_explorer.py --nc path/to/forecast.nc --out kenya_wrf_explorer.html
```

Replace `path/to/forecast.nc` with your WRF NetCDF file. The builder reports the variables and frames it found, then writes the standalone HTML file named after `--out`.

For raw sub-daily input, you can make more frequent frames by selecting every third time step:

```bash
python build_wrf_explorer.py --nc path/to/forecast.nc --hourly --stride 3 --out hourly_explorer.html
```

To include only selected available layers:

```bash
python build_wrf_explorer.py --nc path/to/forecast.nc --only rain tmax tmin wind --out rainfall.html
```

Available layer keys are `rain`, `tmax`, `tmin`, `t2`, `cloud`, `msl`, and `wind`. The builder skips a requested layer if the input does not contain the data it needs.

### Options

- `--nc FILE` — required input WRF NetCDF file.
- `--out FILE` — output HTML filename; defaults to `kenya_wrf_explorer.html`.
- `--only KEY [KEY ...]` — build only the listed available layers.
- `--hourly` — keep sub-daily frames instead of grouping raw input by day. Pre-aggregated daily input remains daily.
- `--stride N` — with `--hourly`, keep every Nth time step and include the final step; defaults to `3`.
- `--cache DIR` — boundary-data cache directory; defaults to `cache`.

### Open the result

Run a small local web server from the folder containing the generated file:

```bash
python -m http.server 8000
```

Open <http://localhost:8000/kenya_wrf_explorer.html> in a browser. The generated page includes its map, forecast data, and interactive controls. It provides parameter and time navigation, play/pause and speed controls, map zoom and pan, county/constituency/ward selection, and forecast values when pointing at the map.

The first build downloads Kenya administrative boundaries from GADM and map features from Natural Earth/Cartopy. An internet connection is needed for those first downloads; the files are cached for later runs. Rendering can take a few minutes, and the generated HTML can be large because it contains the map and forecast data.

## Build the seven-day explorer from text files

`new_parameter.py` is the earlier workflow. It expects seven daily files, one per forecast day. Each file must be whitespace-separated with five columns and no header:

```text
longitude  latitude  rainfall_mm  minimum_temperature_C  maximum_temperature_C
```

All seven files must use the same grid. Run the script with the files in day order and set the date for day one:

```bash
python new_parameter.py \
  --files day1.txt day2.txt day3.txt day4.txt day5.txt day6.txt day7.txt \
  --start-date YYYY-MM-DD \
  --out rainfall_county_explorer.html
```

`--start-date` is optional in the script, but should be set to the actual first forecast date. Its default is an example date. Install its required packages with `python -m pip install numpy pandas scipy matplotlib cartopy shapely pillow`. It downloads and caches boundary data on its first run.

## How the WRF builder works

1. It opens the NetCDF file with xarray and looks for recognized variable names and units. It converts supported temperature, precipitation, cloud, and pressure values where needed.
2. For raw sub-daily input, it derives rainfall intervals and groups the fields into daily frames in East Africa Time by default. With `--hourly`, it keeps a stride of sub-daily frames. Recognized pre-aggregated daily fields are used as supplied.
3. It loads Kenya county, constituency, and ward boundaries, then calculates forecast summaries for those areas from the grid cells.
4. It renders the map layers and embeds the forecast frames, area summaries, and browser controls in one HTML file at the path given by `--out`.

## What the explorer shows

The generated WRF page creates forecast layers from the variables present in the input, which can include precipitation, maximum/minimum or 2-metre temperature, cloud cover, mean sea-level pressure, and wind speed/direction. It calculates summary values for Kenya counties, constituencies, and wards from the forecast grid. It does not create or update `index.html`; use the `--out` filename for the new page.

The checked-in `index.html` is a separate pre-built page made from the seven-day text-file workflow. Its embedded forecast values do not update automatically. Check the data source and forecast issue time before relying on any generated or published page. This project is not an official Kenya Meteorological Department service unless that status has been explicitly approved.

## Publish with GitHub Pages

The repository's `index.html` is the default page when the repository is published from the `main` branch and root folder. To publish a generated WRF explorer too, commit the generated HTML file to the repository and open it at `https://YOUR-USERNAME.github.io/rainfall-explorer/FILE-NAME.html`. Replace the placeholders with your GitHub username and HTML filename. Large generated pages contain the forecast data and map layers, so consider their size before committing them.

To enable Pages, open the repository's **Settings → Pages**, select **Deploy from a branch**, choose `main` and `/(root)`, then save.

## Repository files

- `build_wrf_explorer.py` — WRF NetCDF to interactive HTML builder.
- `new_parameter.py` — seven daily text files to interactive HTML builder.
- `index.html` — pre-built seven-day explorer page.
- `README.md` — setup and usage guide.
- `.gitignore` — ignores common local/editor files.

## License

No license is included. Confirm that you have permission to publish and license the code, forecast data, and map assets before reusing or redistributing them.
