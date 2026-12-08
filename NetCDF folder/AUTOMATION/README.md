# WRF watcher

Builds the interactive WRF explorer (`build_wrf_explorer_animated.py`, included unmodified in this folder) for every new NetCDF file that lands in a watched folder. Windows and Linux, Python 3.9+, watcher uses the standard library only.

The builder itself needs what it always needed (xarray, netCDF4, numpy, pandas, matplotlib, Pillow ... whatever it imports). Install those into the Python you will schedule.

```
wrf_watcher/
  wrf_watcher.py                    the watcher
  build_wrf_explorer_animated.py    your builder (untouched)
  config.json                       settings (edit watch_dir and output_dir first)
  windows/run_wrf_watcher.bat       wrapper used by Task Scheduler
  windows/install_windows_task.bat  creates the scheduled task (3-6 h)
  linux/wrf-watcher.service         systemd user service
  linux/wrf-watcher.timer           systemd timer
  linux/install_linux.sh            copies the units and enables the timer
  linux/crontab.example             cron alternative
```

## How it behaves

One run = one cycle: list `watch_dir`, find new or changed files, build each one oldest to newest, exit. A file counts as new when it is not in `state.json` or its size, mtime or SHA-1 (first + last 1 MB) changed. It is marked done only if the builder exits 0 and the HTML exists.

Before building, a file must be older than `min_file_age_minutes`, keep the same size across a `stability_wait_seconds` (30 s) wait, and open with xarray. Otherwise it is skipped, the reason is logged, and it is tried again next cycle (this is not counted as a failure). The xarray open check runs in a child process with the configured `python`.

Output goes to a temporary folder inside `output_dir` and is then renamed into `output_dir/<netcdf-stem>/` (the HTML plus its `..._files` folder). If the run folder already exists it is swapped by two renames, so the gap in which the folder is missing is a few milliseconds. `output_dir/latest` points at the newest run (symlink on Linux, copy on Windows; it is never moved back to an older file). Run folders beyond `keep_last_n_runs` are deleted, oldest first, never `latest`.

Failures: a failed build adds 1 to that file's failure counter in `state.json`. After `max_failures` (default 3) failed attempts, on three separate cycles, the file is marked `failed` and left alone until it changes. Exit code: 0 nothing failed, 1 something failed this cycle (or the run was interrupted, or `post_command` failed), 2 configuration error. If another run holds the lock, the new run logs it and exits 0 at once.

Files written: `log_dir/watcher.log` (rotating, 1 MB x 5, Africa/Nairobi time, one `cycle summary` line per cycle), `log_dir/<stem>.log` (builder stdout/stderr, appended per attempt), `state.json`, `log_dir/wrf_watcher.lock`.

## config.json keys

Relative paths are relative to the folder containing config.json. On Windows write paths with forward slashes (`D:/wrf/incoming`) or doubled backslashes. Unknown keys are rejected (typo protection). JSON has no comments, so they are here.

| key | default | meaning |
|---|---|---|
| `watch_dir` | required | folder where new `.nc` files arrive |
| `output_dir` | required | per-run folders and `latest` are created here |
| `cache_dir` | `cache` | passed to the builder as `--cache` (GADM / Natural Earth) |
| `log_dir` | `logs` | watcher.log, per-file logs, lock file |
| `file_glob` | `*.nc` | which files in `watch_dir` (not recursive) |
| `python` | `null` = the interpreter running the watcher | Python used to run the builder |
| `builder_script` | `null` = `build_wrf_explorer_animated.py` next to `wrf_watcher.py` | |
| `extra_args` | `[]` | extra builder flags, e.g. `["--mode","daily","--gif-width","720"]`. `--nc`, `--out`, `--cache`, `--assets-dir` are set by the watcher and rejected here |
| `check_interval_hours` | `3` | 3 to 6 only, else exit code 2. Drives the sleep of `--loop`; with Task Scheduler/systemd/cron the schedule itself sets the real interval, keep the two equal |
| `min_file_age_minutes` | `10` | skip files modified more recently than this |
| `keep_last_n_runs` | `20` | run folders kept |
| `publish_latest` | `true` | maintain `output_dir/latest` |
| `stability_wait_seconds` | `30` | gap between the two size checks (0 disables the wait; for tests) |
| `max_failures` | `3` | failed attempts before a file is marked `failed` |
| `builder_timeout_minutes` | `240` | kill a hung builder; 0 = no limit |
| `html_name` | `kenya_wrf_explorer_animated.html` | output HTML name |
| `post_command` | `[]` | argument list run after each success, no shell. Placeholders: `{nc}` `{stem}` `{html}` `{run_dir}` `{output_dir}` `{latest}`. Example: `["rsync","-a","{run_dir}/","user@web:/var/www/wrf/{stem}/"]` or `["robocopy","{run_dir}","D:/web/wrf/{stem}","/E"]` (robocopy returns 1-7 on success; wrap it in a small .bat that normalises that). A failing post_command makes the run exit 1 but the file stays done |
| `state_file` | `state.json` | |

## Command-line options

`--config PATH`, `--loop`, `--jitter-minutes N`, `--dry-run`, `--once-file PATH`, `--stability-wait-seconds N`, `--self-test`.

## Install: Windows

1. Install Python 3.9+ and the builder's packages. Edit `windows\run_wrf_watcher.bat` and set `WRF_PYTHON` to the full path of that python.exe.
2. Edit `config.json` (`watch_dir`, `output_dir`).
3. Test by hand (see "Test it" below).
4. Open Command Prompt as the account that should run the job and run:

```
windows\install_windows_task.bat 3
```

This executes (path quoting for folders with spaces is handled by the `\"...\"` around the wrapper path):

```
schtasks /create /tn "WRF Watcher" /tr "\"C:\path\to\wrf_watcher\windows\run_wrf_watcher.bat\"" /sc HOURLY /mo 3 /st 00:05 /ru "%USERDOMAIN%\%USERNAME%" /rp * /rl LIMITED /f
```

`/ru` plus `/rp *` makes the task run whether the user is logged on or not: schtasks prompts for that Windows account's password and stores it with the task. The account needs the "Log on as a batch job" right (normally already true for a standard local account; a blank password is not allowed). If you change the account password, re-run the installer.

Change the interval: run the installer again with the new number (`/f` overwrites). `windows\install_windows_task.bat 6`. Also set `"check_interval_hours": 6` in config.json to match.

Run now: `schtasks /run /tn "WRF Watcher"`. Remove: `schtasks /delete /tn "WRF Watcher" /f`.

## Install: Linux (systemd user units, runs as you, no root)

```
mkdir -p ~/wrf_watcher && cp -r . ~/wrf_watcher/      # if you are not already there
~/wrf_watcher/linux/install_linux.sh 3
```

The units assume the folder is `~/wrf_watcher` and python is `/usr/bin/python3`; edit `ExecStart` / `WorkingDirectory` in `~/.config/systemd/user/wrf-watcher.service` otherwise (a venv python path is fine). The script also runs `loginctl enable-linger` so the timer keeps running when you log out.

Change to 6 hours: `~/wrf_watcher/linux/install_linux.sh 6` (or by hand: `sed -i 's/^OnUnitInactiveSec=.*/OnUnitInactiveSec=6h/' ~/.config/systemd/user/wrf-watcher.timer && systemctl --user daemon-reload && systemctl --user restart wrf-watcher.timer`), and set `check_interval_hours` to 6 in config.json.

Status: `systemctl --user list-timers wrf-watcher.timer`; logs: `journalctl --user -u wrf-watcher.service` and `~/wrf_watcher/logs/watcher.log`. Run now: `systemctl --user start wrf-watcher.service`.

Cron instead: `crontab -e` and paste the one line from `linux/crontab.example` (after replacing `/home/USER`).

No scheduler at all: `python3 wrf_watcher.py --loop` (Ctrl+C or SIGTERM stops it cleanly; a running build is stopped and its temp output removed).

## Test it

```
python wrf_watcher.py --self-test                 # fake empty .nc is detected and skipped as unreadable
python wrf_watcher.py --dry-run                   # lists what would be processed; writes nothing
python wrf_watcher.py --once-file D:/wrf/incoming/wrf_20261028T03Z.nc     # force one real build
python wrf_watcher.py                             # one normal cycle
```

First real run: the builder downloads GADM and Natural Earth boundaries into `cache_dir`, so the first run needs internet. Later runs use the cache and can run offline.

## Troubleshooting

- Exit code 2 / "configuration error": the message names the key. `check_interval_hours` must be 3 to 6.
- File never builds: look at `logs/watcher.log` for `skip ...` (too young, size still changing, unreadable by xarray) or `FAILED ...`; the builder's own output is in `logs/<stem>.log`.
- File marked `failed`: fix the cause, then either change the file or delete its entry in `state.json` (or run with `--once-file`).
- "another instance holds the lock": a previous run is still going (normal for a long build); nothing to do. After a crash the OS releases the lock by itself.
- Scheduled run does nothing on Windows: check the task's "Last Run Result" in Task Scheduler; usually a wrong `WRF_PYTHON` path or an expired password.
- Timestamps use Africa/Nairobi; if the `tzdata` package is missing on Windows the watcher falls back to a fixed UTC+3 (same offset, Kenya has no DST).
