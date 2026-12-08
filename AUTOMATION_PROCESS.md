# WRF Weather Map Automation Process

## Overview
This document describes the complete automation pipeline for converting WRF NetCDF forecast files into interactive animated weather maps (HTML + GIFs) on Windows.

---

## Architecture

```
┌─────────────────┐     ┌──────────────────┐     ┌────────────────────────┐
│  Source of .nc  │────▶│  Watch Folder    │────▶│  wrf_watcher.py        │
│  files          │     │  (D:/wrf/incoming)│     │  (The "Security Guard")│
└─────────────────┘     └──────────────────┘     └───────────┬────────────┘
                                                             │
                                                             ▼
                    ┌─────────────────────────────────────────────────┐
                    │         build_wrf_explorer_animated.py          │
                    │         (The "Map Maker" - 117 KB)              │
                    │  • Reads NetCDF via xarray                      │
                    │  • Detects variables (100+ aliases)             │
                    │  • Auto-detects temporal frequency              │
                    │  • Renders animated GIFs per parameter          │
                    │  • Generates interactive Leaflet HTML           │
                    └─────────────────────────────────────────────────┘
                                                             │
                                                             ▼
                    ┌─────────────────────────────────────────────────┐
                    │  Output: D:/wrf/explorer/                       │
                    │  ├── wrf_20261028T03Z/                          │
                    │  │   ├── kenya_wrf_explorer_animated.html       │
                    │  │   └── kenya_wrf_explorer_animated_files/    │
                    │  ├── wrf_20261028T09Z/                          │
                    │  │   └── ...                                    │
                    │  └── latest/  ───▶ (symlink/copy to newest)    │
                    └─────────────────────────────────────────────────┘
```

---

## Components

### 1. The Map Maker: `build_wrf_explorer_animated.py`
- **Location**: `NetCDF folder/build_wrf_explorer_animated.py`
- **Input**: Single `.nc` file (`--nc`)
- **Output**: Interactive HTML + animated GIFs (rain, tmax, tmin, t2, cloud, msl, wind, psfc, swdown, olr)
- **Features**:
  - Autoplays on load, loops, respects "reduced motion" OS setting
  - Python-side GIF generation (no JS decoder)
  - Hourly/daily/weekly/monthly auto-detection
  - Kenya counties/wards boundaries from GADM (cached)
  - International borders (Kenya + 5 neighbors) with distinct styling

### 2. The Watcher: `wrf_watcher.py`
- **Location**: `NetCDF folder/AUTOMATION/wrf_watcher.py`
- **Config**: `NetCDF folder/AUTOMATION/config.json`
- **Behavior per cycle**:
  1. **Lock** — prevents overlapping runs
  2. **Scan** — lists `watch_dir` for `*.nc` files
  3. **Classify** — new? changed? already done? (via `state.json` fingerprint: size + mtime + SHA-1 of first/last 1MB)
  4. **Age check** — skips files modified < 10 min ago
  5. **Stability check** — waits 30s, verifies file size unchanged
  6. **Readability check** — opens with xarray in subprocess
  7. **Build** — runs map maker in temp folder, atomic swap to output
  8. **Publish latest** — updates `output_dir/latest`
  9. **Retention** — keeps last 20 runs, deletes older
  10. **Log summary** — `cycle summary: seen=X new=Y ok=Z failed=W skipped=V`

### 3. Windows Scheduler Integration
| File | Purpose |
|------|---------|
| `run_wrf_watcher.bat` | Wrapper: sets Python path, runs watcher with config |
| `install_windows_task.bat` | Creates "WRF Watcher" scheduled task (runs every N hours) |

---

## Configuration (`config.json`)

```json
{
  "watch_dir": "D:/wrf/incoming",
  "output_dir": "D:/wrf/explorer",
  "cache_dir": "cache",
  "log_dir": "logs",
  "file_glob": "*.nc",
  "python": null,
  "builder_script": null,
  "extra_args": [],
  "check_interval_hours": 3,
  "min_file_age_minutes": 10,
  "keep_last_n_runs": 20,
  "publish_latest": true,
  "stability_wait_seconds": 30,
  "max_failures": 3,
  "builder_timeout_minutes": 240,
  "html_name": "kenya_wrf_explorer_animated.html",
  "post_command": [],
  "state_file": "state.json"
}
```

**Key settings:**
- `watch_dir` — where `.nc` files arrive (local folder or Google Drive sync folder)
- `output_dir` — where finished maps are stored
- `check_interval_hours` — must match Task Scheduler interval (3–6)
- `extra_args` — pass `--inline` for single-file HTML, or `--gif-width 720` for smaller GIFs

---

## Setup on Windows (Step-by-Step)

### Prerequisites
```cmd
# 1. Install Python 3.9+ from python.org (CHECK "Add to PATH")
# 2. Verify
python --version

# 3. Find Python path (needed for bat file)
python -c "import sys; print(sys.executable)"
# Example: C:\Users\mveekay\AppData\Local\Programs\Python\Python312\python.exe

# 4. Install packages
python -m pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow

# 5. Verify
python -c "import xarray, netCDF4, numpy, pandas, scipy, matplotlib, cartopy, shapely, PIL; print('all good')"
```

### Configure
1. Edit `NetCDF folder/AUTOMATION/config.json` — set `watch_dir` and `output_dir`
2. Edit `NetCDF folder/AUTOMATION/run_wrf_watcher.bat` — set `WRF_PYTHON` to your Python path from step 3

### Test
```cmd
cd /d "C:\Users\mveekay\Desktop\weather-project\NetCDF folder\AUTOMATION"

# Self-test (no files touched)
python wrf_watcher.py --self-test

# Dry-run (shows what would happen)
python wrf_watcher.py --dry-run

# Test with one real file (copy a .nc to watch_dir first)
python wrf_watcher.py --once-file "D:\wrf\incoming\wrf_20261028T03Z.nc"
```

### Install Scheduler
```cmd
# Creates task "WRF Watcher" running every 3 hours
# Prompts for Windows password (required for "run whether logged on or not")
install_windows_task.bat 3

# Or every 6 hours (also update config.json to 6)
install_windows_task.bat 6
```

### Verify It's Running
```cmd
# Manual run now
schtasks /run /tn "WRF Watcher"

# Check logs
powershell -c "Get-Content logs\watcher.log -Tail 30"

# View in Task Scheduler → Task Scheduler Library → WRF Watcher
```

---

## Google Drive Integration (Two Options)

### Option A: Google Drive for Desktop (Recommended — Simpler)
1. Install **Google Drive for Desktop** on Windows
2. Add shared folder to "My Drive" → syncs to `G:\My Drive\SharedFolder\`
3. Point watcher to synced path:
   ```json
   "watch_dir": "G:/My Drive/SharedFolder"
   ```
4. Watcher handles sync delays (stability checks)

### Option B: Drive API Watcher (Headless/Server)
- **File**: `Videos/Google drive automation.py` (renamed to `wrf_drive_watcher.py`)
- **Requires**: Google Cloud project, OAuth credentials, Drive API enabled
- **Config**: `drive_folder_id`, `credentials.json`, `token.json`
- **Setup**: `python wrf_drive_watcher.py --test-connection` (opens browser once)
- **Advantage**: No sync client needed, watches Drive directly

---

## Monitoring & Troubleshooting

### Log Files
```
logs/
├── watcher.log              # Main diary (rotating, 1MB × 5)
├── wrf_20261028T03Z.log     # Builder output for each file
└── wrf_watcher.lock         # Lock file (ignore)
```

### Healthy Log Output
```
2026-12-08 15:05:31 +0300 [INFO] cycle summary: seen=3 new=1 ok=1 failed=0 skipped=0 duration=412.7s
```
- `seen=3` — 3 files in watch folder
- `new=1` — 1 new/changed file processed
- `ok=1` — 1 map built successfully
- `skipped=0` — none deferred

### Common Issues

| Symptom | Fix |
|---------|-----|
| Task runs, nothing happens | Check Task Scheduler → "Last Run Result". Usually wrong `WRF_PYTHON` path or expired Windows password. |
| File keeps skipping | Check `watcher.log` for `skip`: too young? size changing? unreadable by xarray? |
| "Another instance holds the lock" | Normal — previous run still building. Auto-resolves. |
| File marked "failed" | Read `logs/<filename>.log`, fix cause, retry with `--once-file` |
| "No module named xarray" | Scheduled task uses different Python. Fix `WRF_PYTHON` in bat file. |
| Disk full | Lower `keep_last_n_runs` in config.json (e.g., 5) |

### Retry a Failed File
```cmd
# Option 1: Force rebuild (ignores state)
python wrf_watcher.py --once-file "D:\wrf\incoming\file.nc"

# Option 2: Clear state entry
# Edit state.json, delete the file's entry, next cycle picks it up

# Option 3: Re-copy file (changed file = new)
```

---

## Output Structure

```
D:/wrf/explorer/
├── wrf_20261028T03Z/
│   ├── kenya_wrf_explorer_animated.html
│   └── kenya_wrf_explorer_animated_files/
│       ├── gif/
│       │   ├── rain.gif
│       │   ├── tmax.gif
│       │   ├── tmin.gif
│       │   ├── t2.gif
│       │   ├── cloud.gif
│       │   ├── msl.gif
│       │   ├── wind.gif
│       │   ├── psfc.gif
│       │   ├── swdown.gif
│       │   └── olr.gif
│       └── frames/
│           ├── rain_00.png, rain_01.png, ...
│           └── ...
├── wrf_20261028T09Z/
│   └── ...
└── latest/  ───▶ (copy of newest run on Windows)
    ├── kenya_wrf_explorer_animated.html
    └── kenya_wrf_explorer_animated_files/
```

**Bookmark**: `D:/wrf/explorer/latest/kenya_wrf_explorer_animated.html` — always shows latest forecast.

---

## Quick Reference

```cmd
# Testing
python wrf_watcher.py --self-test
python wrf_watcher.py --dry-run
python wrf_watcher.py --once-file "D:\wrf\incoming\file.nc"
python wrf_watcher.py                    # One normal cycle

# Scheduling
install_windows_task.bat 3               # Every 3 hours (or 4, 5, 6)
schtasks /run /tn "WRF Watcher"          # Run now
schtasks /delete /tn "WRF Watcher" /f    # Remove task

# Logs
powershell -c "Get-Content logs\watcher.log -Tail 30"
notepad logs\watcher.log

# Verify packages (use the SAME Python as in run_wrf_watcher.bat)
"C:\Path\To\Python\python.exe" -c "import xarray, netCDF4, numpy, pandas, scipy, matplotlib, cartopy, shapely, PIL; print('all good')"
```

---

## File Locations in Repo

```
rainfall-explorer/
├── NetCDF folder/
│   ├── build_wrf_explorer_animated.py      # Map maker
│   ├── AUTOMATION/
│   │   ├── wrf_watcher.py                  # Watcher
│   │   ├── config.json                     # Settings (EDIT)
│   │   ├── run_wrf_watcher.bat             # Windows wrapper (EDIT Python path)
│   │   ├── install_windows_task.bat        # Creates scheduled task
│   │   ├── BEGINNER_GUIDE.md               # Detailed guide
│   │   └── README.md                       # Technical reference
│   └── IMPLEMENTATION_GUIDE.md             # Map maker docs
└── Videos/
    └── Google drive automation.py          # Drive API watcher (alternative)
```

---

## Version History

| Date | Change |
|------|--------|
| 2026-12-08 | Initial automation setup, config.json updated for Windows paths |

---

*Generated for rainfall-explorer repo — Mveekay*