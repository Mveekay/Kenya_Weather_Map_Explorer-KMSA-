# WRF Watcher: a beginner's guide

Welcome! This guide explains, in plain language, what the WRF watcher does and how to set it up. You do not need to know programming. If a word is new, it is explained the first time it appears, and there is a glossary near the end.

The technical reference is `README.md` in the same folder. Use this guide first, and the README when you want the details.

**Contents**

1. What problem this solves
2. What is in this folder
3. How it works, step by step
4. The settings (`config.json`)
5. Setup from zero (Windows and Linux)
6. How to know it is working
7. Troubleshooting
8. Glossary and cheat sheet
9. Before you copy to Google Drive

---

## 1. What problem this solves

A weather model called WRF produces a new data file every so often. Turning that file into an interactive map by hand is slow and easy to forget. The WRF watcher does it for you. It looks in one folder every few hours. When a new data file has arrived and is complete, it runs your map-building script and puts the finished map in an output folder.

Think of it as a **security guard checking a mailbox every few hours**. If a new parcel (a `.nc` file) is there, and it is properly sealed (fully written), the guard hands it to the map-maker. If there is nothing new, the guard goes back to sleep.

```
 new .nc file arrives in watch_dir
              |
              v
   watcher wakes up (every 3-6 h) and looks
              |
              v
   is it new?  (checks the notebook, state.json)
              |
              v
   safety checks: old enough? finished being written? can it be opened?
              |
              v
   builder script makes the map (HTML + a "_files" folder)
              |
              v
   finished folder appears in output_dir/<file name>/
              |
              v
   output_dir/latest updated to point at the newest run
              |
              v
   old runs beyond the newest 20 are deleted
```

---

## 2. What is in this folder

| Name | What it is, in one sentence |
|---|---|
| `wrf_watcher.py` | The watcher itself: the "security guard". |
| `build_wrf_explorer_animated.py` | The "map-maker": reads one `.nc` file and makes the interactive map. The watcher calls it; you never need to edit it. |
| `config.json` | The settings file. This is the one file you edit. |
| `README.md` | The technical reference. |
| `BEGINNER_GUIDE.md` | This guide. |
| `windows/run_wrf_watcher.bat` | A small Windows launcher that Task Scheduler runs. You set your Python path inside it. |
| `windows/install_windows_task.bat` | Creates the Windows scheduled task ("WRF Watcher"). |
| `linux/install_linux.sh` | Installs the Linux timer in one step. |
| `linux/wrf-watcher.service` | A systemd "job description": what to run. |
| `linux/wrf-watcher.timer` | A systemd "alarm clock": when to run it. |
| `linux/crontab.example` | One line to paste into cron, if you prefer cron to systemd. |

Files the watcher creates by itself later (you do not make these): `state.json`, a `logs` folder, a `cache` folder, and your output folders.

---

## 3. How it works, step by step

One "check cycle" is one visit by the guard. The watcher runs one cycle and then exits. The schedule (Task Scheduler, systemd or cron) wakes it up again later.

**Step 0: "Do not disturb" sign (the lock file).** At the start, the watcher puts up a sign in `logs/wrf_watcher.lock`. If a second copy starts while the first is still working, it sees the sign, logs `another wrf_watcher instance holds the lock`, and leaves. The operating system removes the sign automatically when the first copy ends, even after a crash. The file itself stays on disk, which is normal.

**Step 1: Look for files.** The watcher lists the files in `watch_dir` that match `file_glob` (default `*.nc`). It does not look inside sub-folders.

> Example: the folder holds `wrf_20261028T03Z.nc` and `wrf_20261028T09Z.nc`. Seen: 2.

**Step 2: Decide if a file is new (the notebook, `state.json`).** The guard keeps a notebook called `state.json`. For each file it records the size, the last-modified time and a "fingerprint" taken from the start and end of the file. A file is **new** if it is not in the notebook, or if any of those three things has changed. Files marked done, with no change, are ignored.

> Example: `wrf_20261028T03Z.nc` is already in the notebook as done, so only the `T09Z` file is new.

**Step 3: Wait until the file is finished being written.** Two checks:

- The file must have been last modified more than `min_file_age_minutes` ago (default 10). A younger file is skipped.
- The watcher measures the size, waits `stability_wait_seconds` (default 30), and measures again. If the size changed, the file is still being copied, so it is skipped.

> Example: the file is 4 minutes old. Log: `skip ...: modified 4.0 min ago, younger than min_file_age_minutes=10; will retry next cycle`.

A skipped file is **not** a failure. It is simply tried again next cycle.

**Step 4: Check it can be opened.** The watcher tries to open the file with `xarray` (a Python tool for reading weather data), using the Python set in `python`. If that fails, the file is skipped with the reason `unreadable by xarray` and tried again next cycle.

**Step 5: Run the builder.** The watcher starts the map-maker as a separate program (a **subprocess**). Several files are built oldest first. The map-maker's own messages go to `logs/<file name>.log`. The watcher stops it if it runs longer than `builder_timeout_minutes` (default 240, which is 4 hours).

**Step 6: Swap into place (the cake analogy).** The map is first built in a hidden temporary folder inside `output_dir` (its name starts with `.tmp-`). Only when it is finished is it renamed to `output_dir/<file name>/`. Think of baking the cake in the kitchen and only putting it on the counter when it is ready. Nobody ever sees a half-made map. This is called an **atomic swap**. If the folder already exists, the old one is moved aside first and deleted afterwards.

> Example result: `output_dir/wrf_20261028T09Z/kenya_wrf_explorer_animated.html` plus a `kenya_wrf_explorer_animated_files` folder next to it.

**Step 7: Publish "latest".** `output_dir/latest` always shows the newest run, so you can bookmark one fixed address. On Linux it is a shortcut (symlink) to the newest run folder. On Windows it is a full copy, which uses extra disk space (one extra run). It is never moved back to an older file.

**Step 8: Retry and "failed" logic.** If the builder fails, the file's failure counter goes up by 1 in `state.json` and it is tried again next cycle. After `max_failures` failed attempts (default 3, so three different cycles) the file is marked `failed` and left alone until the file itself changes. Skips from steps 3 and 4 do not count.

> Example log: `FAILED wrf_x.nc: builder exit code 1 (failure 2/3; will retry next cycle)`.

**Step 9: Clean up.** Only the newest `keep_last_n_runs` run folders (default 20) are kept. Older ones are deleted, but never the one `latest` points to. Your original `.nc` files are never deleted by the watcher.

**Step 10: Log a summary.** The last line of every cycle:

```
cycle summary: seen=2 new=1 ok=1 failed=0 skipped=0 duration=412.7s
```

---

## 4. The settings (`config.json`)

`config.json` is a plain text file. You can open it in Notepad or any text editor. Rules:

- Keep the quotes, commas and brackets exactly as they are.
- On Windows, write paths with forward slashes: `"D:/wrf/incoming"`. (Backslashes must be doubled: `"D:\\wrf\\incoming"`.)
- A misspelled setting name is rejected with an error, which protects you from typos.
- Relative paths (like `logs`) are counted from the folder that holds `config.json`.

### Edit these first

| Setting | Why |
|---|---|
| `watch_dir` | The shipped value `/data/wrf/incoming` is only a placeholder. **It must be an existing folder**, or the watcher stops with a configuration error. |
| `output_dir` | The placeholder `/data/wrf/explorer` must be changed to where you want the maps. It is created if missing. |
| `cache_dir`, `log_dir`, `state_file` | Fine as they are if the project folder is on your local disk. If the project folder sits inside Google Drive, set these to absolute local paths (see section 9). |

### All settings

| Setting | What it means in plain words | Example | Default |
|---|---|---|---|
| `watch_dir` | The mailbox: where new `.nc` files arrive. | `"D:/wrf/incoming"` | none, required (shipped as `/data/wrf/incoming`) |
| `output_dir` | Where finished maps are put. | `"D:/wrf/explorer"` | none, required (shipped as `/data/wrf/explorer`) |
| `cache_dir` | Where the map-maker keeps downloaded boundary maps (see "cache" in the glossary). | `"cache"` | `"cache"` |
| `log_dir` | Where the log files and the lock file go. | `"logs"` | `"logs"` |
| `file_glob` | Which file names count as weather files. `*` means "anything". | `"wrf_*.nc"` | `"*.nc"` |
| `python` | Which Python runs the map-maker. `null` means "the same Python that runs the watcher". | `"C:/Python312/python.exe"` | `null` |
| `builder_script` | Which map-making script to use. `null` means the one in this folder. | `null` | `null` |
| `extra_args` | Extra options passed to the map-maker. | `["--mode","daily","--gif-width","720"]` | `[]` |
| `check_interval_hours` | How often you intend to check. **Must be 3 to 6.** | `6` | `3` |
| `min_file_age_minutes` | A file must be at least this old before it is touched. | `10` | `10` |
| `keep_last_n_runs` | How many finished run folders to keep. | `20` | `20` |
| `publish_latest` | Keep the `latest` shortcut up to date? `true` or `false`. | `true` | `true` |
| `stability_wait_seconds` | The pause between the two size checks. | `30` | `30` |
| `max_failures` | Failed attempts before a file is given up on. | `3` | `3` |
| `builder_timeout_minutes` | Stop a stuck map-maker after this long. `0` means no limit. | `240` | `240` |
| `html_name` | Name of the finished map file (must end in `.html`). | `"kenya_wrf_explorer_animated.html"` | same |
| `post_command` | An optional command run after each success (for example, to copy the result to a web server). Leave empty if unsure. | `[]` | `[]` |
| `state_file` | The guard's notebook. | `"state.json"` | `"state.json"` |

Notes:

- `extra_args` cannot contain `--nc`, `--out`, `--cache` or `--assets-dir`. The watcher sets those itself. To get one self-contained HTML file with no `_files` folder, use `"extra_args": ["--inline"]`. The file will be large.
- A line starting with `_` in config.json (for example `"_note": "..."`) is ignored, so you can leave yourself notes that way.

### The 3 to 6 hour rule

`check_interval_hours` must be a number from 3 to 6. Anything else (for example 1 or 12) makes the watcher stop with `configuration error`. Also remember that **the schedule and the setting are two separate things**. The schedule (section 5) really decides when the watcher runs. The setting is only checked, and used if you run with `--loop`. Keep the two equal.

---

## 5. Setup from zero

You need: a computer that stays on, about 20 minutes, and an internet connection for the first real run.

Packages the map-maker needs (from its own instructions and imports): `xarray`, `netCDF4`, `numpy`, `pandas`, `scipy`, `matplotlib`, `cartopy`, `shapely`, `pillow`. The watcher itself needs nothing extra, only Python 3.9 or newer.

### 5A. Windows

**1. Install Python.** Download Python 3.9 or newer from python.org and run the installer. On the first screen, **tick "Add python.exe to PATH"**. Then open **Command Prompt** (press the Windows key, type `cmd`, press Enter) and check:

```
python --version
```

*Success:* it prints something like `Python 3.12.4`.

**2. Install the packages.**

```
python -m pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
```

*What you will see:* a lot of scrolling text and `Successfully installed ...`. This can take several minutes. If `cartopy` fails to install, ask whoever supports you; installing through Miniforge (conda) is the usual alternative.

**3. Check the packages work.**

```
python -c "import xarray, netCDF4, numpy, pandas, scipy, matplotlib, cartopy, shapely, PIL; print('all good')"
```

*Success:* it prints `all good`. Any `ModuleNotFoundError` names the missing package; install it with `python -m pip install <name>`.

**4. Find the full path of this Python.** You will need it in step 6.

```
python -c "import sys; print(sys.executable)"
```

**5. Edit `config.json`.** Open it in Notepad. Change `watch_dir` and `output_dir` (use forward slashes, e.g. `"D:/wrf/incoming"`). Save.

**6. Edit `windows\run_wrf_watcher.bat`.** Open it in Notepad. Change the line `set "WRF_PYTHON=C:\Python312\python.exe"` to the path from step 4. (If that path does not exist, the launcher falls back to plain `python`, which a scheduled task often cannot find. So set it properly.)

**7. Test.** In Command Prompt, go to the project folder (adjust the path; keep the quotes if it has spaces):

```
cd /d "C:\wrf_watcher"
python wrf_watcher.py --self-test
python wrf_watcher.py --dry-run
```

*Self-test success:* several lines starting with `[PASS]` and a last line `SELF-TEST PASSED`. It uses a temporary fake file and does not touch your folders. Be aware that it does **not** prove your packages are installed (an unreadable fake file is skipped either way). Step 3 does that.

*Dry-run success:* it prints `DRY RUN - nothing is built, moved or written`, then one line per file, for example `PROCESS #1 wrf_20261028T03Z.nc ... [not in state]`, and `would process 1 file(s)`. A line starting `DEFER` means the file is younger than 10 minutes. If you see `configuration error: watch_dir does not exist`, fix `watch_dir`.

**8. Run once by hand.**

```
python wrf_watcher.py
```

*What you will see:* log lines scroll by, including a pause of about 30 seconds ("checking 1 file(s) for stable size"). The first real build downloads boundary maps, so **it needs internet** and can take a long time. **Heads-up:** on its first run the watcher builds *every* matching `.nc` file already in `watch_dir`, oldest first. If there are many, put just one or two there for the first test, or use `python wrf_watcher.py --once-file "D:/wrf/incoming/yourfile.nc"` to build exactly one file.

*Success:* a line `OK ... -> ...`, then `latest -> ...`, then `cycle summary: ... ok=1 failed=0`.

**9. Install the schedule (every 3 hours).** In Command Prompt, as the Windows account that should run the job:

```
windows\install_windows_task.bat 3
```

It asks for your **Windows account password**, because the task is set to run even when you are logged out. A blank password is not accepted. *Success:* `SUCCESS: The scheduled task "WRF Watcher" has been successfully created.`

**10. Change to 6 hours.** Run the installer again with 6 (it overwrites the old task), then edit `config.json` so that `"check_interval_hours": 6`:

```
windows\install_windows_task.bat 6
```

Useful: `schtasks /run /tn "WRF Watcher"` runs it now. `schtasks /delete /tn "WRF Watcher" /f` removes it.

### 5B. Linux

The commands assume the project folder is `~/wrf_watcher` (the installer and the service file expect exactly this) and that your folder name has no spaces.

**1. Check Python.**

```
python3 --version
```

*Success:* `Python 3.9` or higher. 

**2. Install the packages in a virtual environment** (a private box of packages; this avoids many system-Python errors):

```
python3 -m venv ~/wrf_venv
~/wrf_venv/bin/pip install xarray netCDF4 numpy pandas scipy matplotlib cartopy shapely pillow
~/wrf_venv/bin/python -c "import xarray, netCDF4, numpy, pandas, scipy, matplotlib, cartopy, shapely, PIL; print('all good')"
```

*Success:* the last command prints `all good`. (If `python3 -m venv` is missing on Debian or Ubuntu, install the `python3-venv` package first.)

**3. Put the project in place and edit `config.json`.**

```
mkdir -p ~/wrf_watcher && cp -r . ~/wrf_watcher/      # only if you are not already in ~/wrf_watcher
nano ~/wrf_watcher/config.json
```

Set `watch_dir` and `output_dir`. To make the watcher use your venv, also set `"python": "/home/YOU/wrf_venv/bin/python"` (use your real home path). Save with Ctrl+O, Enter, Ctrl+X.

**4. Test.**

```
cd ~/wrf_watcher
~/wrf_venv/bin/python wrf_watcher.py --self-test
~/wrf_venv/bin/python wrf_watcher.py --dry-run
```

Same meaning as on Windows: `SELF-TEST PASSED`, then a list of files with `PROCESS`, `DEFER`, `up-to-date` or `GAVE-UP`.

**5. Run once by hand.**

```
~/wrf_venv/bin/python wrf_watcher.py
```

Same notes as Windows step 8: it needs internet the first time, and it builds every existing `.nc` file the first time. Use `--once-file /path/to/file.nc` to build just one.

**6. Install the schedule (every 3 hours).** The service file runs `/usr/bin/python3`, which does not have your packages. Install the schedule first, then point it at your venv:

```
~/wrf_watcher/linux/install_linux.sh 3
nano ~/.config/systemd/user/wrf-watcher.service
```

In that file, change `/usr/bin/python3` in the `ExecStart=` line to `/home/YOU/wrf_venv/bin/python`, save, then:

```
systemctl --user daemon-reload
systemctl --user list-timers wrf-watcher.timer
```

*Success:* the table shows `wrf-watcher.timer` with a NEXT time. The script also runs `loginctl enable-linger` so the timer keeps working after you log out. If it prints a note that lingering could not be enabled, the timer only runs while you are logged in.

**Warning:** running `install_linux.sh` again copies the original service file over yours, which undoes your Python path edit. After any re-run, repeat the `nano` edit and `daemon-reload`.

**7. Change to 6 hours** without touching the service file:

```
sed -i 's/^OnUnitInactiveSec=.*/OnUnitInactiveSec=6h/' ~/.config/systemd/user/wrf-watcher.timer
systemctl --user daemon-reload
systemctl --user restart wrf-watcher.timer
```

Then set `"check_interval_hours": 6` in `config.json`. Run now: `systemctl --user start wrf-watcher.service`.

**Cron instead of systemd (optional).** Run `crontab -e` and paste the one line from `linux/crontab.example`, replacing `/home/USER` and using your venv python in place of `/usr/bin/python3`. Use `*/6` instead of `*/3` for 6 hours. Make sure `~/wrf_watcher/logs` exists first.

**No scheduler at all (optional).** `python wrf_watcher.py --loop` keeps running and checks every `check_interval_hours`. Stop it with Ctrl+C.

---

## 6. How to know it is working

**Logs.** In the `logs` folder (or wherever `log_dir` points):

| File | Contents |
|---|---|
| `watcher.log` | The main diary: what was found, skipped, built. Old copies rotate automatically (up to 5 extra files of 1 MB). |
| `<file name>.log` | The map-maker's own messages for that file. Look here when a build fails. |
| `wrf_watcher.lock` | The "do not disturb" sign. Ignore it. |

Times are written in Nairobi time (`+0300`).

View the end of the diary:

```
tail -n 30 logs/watcher.log                           (Linux)
powershell -c "Get-Content logs\watcher.log -Tail 30"    (Windows)
```

**Reading one summary line:**

```
2026-12-02 15:05:31 +0300 [INFO] cycle summary: seen=3 new=1 ok=1 failed=0 skipped=0 duration=412.7s
```

| Part | Meaning |
|---|---|
| `seen=3` | 3 files matched in `watch_dir`. |
| `new=1` | 1 of them was new or changed. |
| `ok=1` | 1 map was built successfully. |
| `failed=0` | No builds failed. |
| `skipped=0` | No files were put off until next time. |
| `duration=412.7s` | The whole check took about 7 minutes. |

A quiet cycle with nothing new looks like `seen=3 new=0 ok=0 failed=0 skipped=0`. That is healthy.

**Where the output appears.** Inside `output_dir`:

```
output_dir/
  wrf_20261028T09Z/
    kenya_wrf_explorer_animated.html
    kenya_wrf_explorer_animated_files/     (frames and GIFs)
  latest/                                  (always the newest run)
```

**Opening the map.** Double-click the `.html` file; it opens in your web browser. **It must stay next to its `_files` folder**, because the pictures live there. If you want to e-mail or move a single file, add `"--inline"` to `extra_args` in `config.json` (the HTML gets much bigger, roughly 100 to 300 KB per frame). If your browser refuses to show the pictures when you double-click, open a Command Prompt or terminal in the run folder, run `python -m http.server 8000`, and visit `http://localhost:8000/kenya_wrf_explorer_animated.html` (this is the builder's own suggestion).

---

## 7. Troubleshooting

**Nothing happens.**
First run `python wrf_watcher.py --dry-run`. If it says `configuration error`, the message names the setting to fix. If it lists files as `up-to-date`, they were already built. On Windows, open Task Scheduler, find "WRF Watcher" and look at "Last Run Result". The usual causes are a wrong `WRF_PYTHON` path in `run_wrf_watcher.bat` or an expired password. Also check that `logs/watcher.log` has recent lines; if not, the schedule is not firing.

**A file keeps being skipped.**
Read the `skip` line in `watcher.log`. Three causes:
- *younger than min_file_age_minutes*: just wait; it will be built on a later cycle.
- *size changed*: the file was still being copied. It will be retried.
- *unreadable by xarray*: the file is damaged or incomplete, **or the Python being used lacks the packages** (the reason often says `ModuleNotFoundError`). Re-run the "all good" check from section 5 with the same Python that is set in `python` / `WRF_PYTHON` / the service file.

Skips are retried every cycle forever and never become "failed".

**It says another instance holds the lock.**
Nothing is wrong. A previous check is still running (a long build can outlast the interval), and the new one politely left. If nothing is actually running, the lock is released by the operating system after a crash, so just wait for the next cycle.

**A file is marked `failed`. How do I retry?**
It failed `max_failures` times (default 3). First read `logs/<file name>.log` to find out why and fix that. Then pick one:
1. Build it right now, ignoring the notebook: `python wrf_watcher.py --once-file "path/to/file.nc"`.
2. Or open `state.json`, delete that file's entry (the block starting with its path), save, and let the next cycle handle it.
3. Or replace/re-copy the file (a changed file is treated as new).

**The first run fails and I have no internet.**
The map-maker downloads boundary maps (GADM and Natural Earth) into `cache_dir` the first time. Without internet, that first build fails and counts as a failure. Connect, then retry with `--once-file`, as above. After the cache is filled, later runs can work offline.

**Wrong Python / "No module named ...".**
The watcher and the map-maker may use different Pythons. The watcher's own Python needs nothing special, but the one in `python` (or the launcher's `WRF_PYTHON`, or the service file's `ExecStart`) needs all the packages. Use the `all good` command with that exact Python.

**Spaces in paths.**
Windows: the scripts handle spaces, but always keep quotes around paths on the command line, and write paths in `config.json` with forward slashes. Linux: avoid spaces in the project folder's name, because the systemd service file is not written for them. The watcher's self-test does use a folder name with a space, and that works.

**Windows asks for a password.**
Expected. `install_windows_task.bat` makes the task run even when you are logged out, and Windows needs your password for that. A blank password is not allowed. If you change your Windows password later, run the installer again. If you would rather not give a password, you can instead leave a Command Prompt window open running `python wrf_watcher.py --loop` (it stops when the window closes).

**The disk is filling up.**
Only `keep_last_n_runs` run folders (default 20) are kept, so lower it, for example to 5. The watcher never deletes your `.nc` files, so old inputs must be cleaned by you. Per-file logs (`logs/<file name>.log`) grow with every attempt and are never trimmed; delete old ones by hand. On Windows, `latest` is a full copy, which costs one extra run's worth of space.

**Other questions.** `Exit code 2` means a configuration error; the message names the setting. `check_interval_hours` outside 3 to 6 is one example.

---

## 8. Glossary and cheat sheet

| Term | Plain meaning |
|---|---|
| **.nc / NetCDF** | A file format for scientific data such as weather grids. Not something you open by double-click. |
| **WRF** | Weather Research and Forecasting model, the program that produces the forecast data. |
| **GIF** | A picture format that can animate. The builder makes one animated GIF per weather parameter. |
| **cron** | An old, simple Linux alarm clock that runs a command on a repeating schedule. |
| **systemd** | The part of modern Linux that starts and schedules services. A "timer" is its alarm clock. |
| **Task Scheduler** | Windows' built-in alarm clock for running programs. |
| **log** | A diary a program writes about what it did. |
| **subprocess** | A separate program started by another program. The watcher starts the builder as one. |
| **cache** | A folder of downloaded things that is kept so they need not be downloaded again. Here: boundary maps. |
| **config** | Short for configuration: settings in `config.json`. |
| **state.json** | The guard's notebook of files it has already handled. |
| **lock file** | The "do not disturb" sign that stops two copies running at once. |
| **atomic swap** | Build in a hidden folder, then rename it into place in one step. |
| **dry run** | A pretend run that lists what would happen and changes nothing. |
| **symlink** | A shortcut to a folder. Used for `latest` on Linux. |
| **venv** | A "virtual environment": a private box of Python packages. |

### Cheat sheet

Replace the paths with yours. On Linux, use your venv python where shown.

```
# Check packages
python -c "import xarray, netCDF4, numpy, pandas, scipy, matplotlib, cartopy, shapely, PIL; print('all good')"

# Test (writes nothing to your folders)
python wrf_watcher.py --self-test
python wrf_watcher.py --dry-run

# Run
python wrf_watcher.py                              # one normal check
python wrf_watcher.py --once-file "D:/wrf/incoming/file.nc"   # force one file
python wrf_watcher.py --loop                       # stay running, check every N hours
python wrf_watcher.py --config "path/to/config.json"          # use another config

# Windows schedule
windows\install_windows_task.bat 3                 # every 3 hours (use 4, 5 or 6 too)
schtasks /run /tn "WRF Watcher"                    # run now
schtasks /delete /tn "WRF Watcher" /f              # remove

# Linux schedule
~/wrf_watcher/linux/install_linux.sh 3             # every 3 hours (use 4, 5 or 6 too)
systemctl --user list-timers wrf-watcher.timer     # when is the next run?
systemctl --user start wrf-watcher.service         # run now
journalctl --user -u wrf-watcher.service           # system log of the job

# Read the diary
tail -n 30 logs/watcher.log                        # Linux
powershell -c "Get-Content logs\watcher.log -Tail 30"   # Windows
```

---

## 9. Before you copy to Google Drive

Google Drive is fine for **storing** the project files. It is a poor place to **run** the watcher from. The reason is that the watcher builds things in hidden temporary folders, renames them, uses a lock file and (on Linux) makes a symlink. The code expects an ordinary local disk. Sync programs may upload or lock half-finished files, and may not behave perfectly with these tricks. How exactly Drive handles this depends on your version and settings, so play it safe.

What the code actually does, which is why this matters:

- Output is built in a temporary folder **inside `output_dir`** and then renamed. Renaming only works reliably inside one ordinary disk.
- The lock file is an operating-system lock on a file in `log_dir`. Such locks are not guaranteed to work on synced or network folders, so two copies could run at once.
- `latest` is a symlink on Linux (with a copy as fallback) and a full copy on Windows.
- `state.json` is rewritten after every file. A sync program catching it mid-write, or syncing an old copy onto another computer, could confuse the watcher.

**Recommended:**

| Keep in Google Drive (a backup copy) | Keep OFF Drive (on local disk only) |
|---|---|
| `wrf_watcher.py` | `state.json` |
| `build_wrf_explorer_animated.py` | The `logs` folder and the lock file |
| `config.json` | The `cache` folder |
| `README.md` and `BEGINNER_GUIDE.md` | `watch_dir` (where `.nc` files arrive) |
| the `windows` and `linux` folders | `output_dir` (the finished maps) |

**How to do it:**

1. Copy the project from Drive to a normal local folder, for example `C:\wrf_watcher` on Windows or `~/wrf_watcher` on Linux. Run everything from there.
2. Put `watch_dir` and `output_dir` on local disk too, for example `D:/wrf/incoming` and `D:/wrf/explorer`.
3. If you must run from inside a synced folder anyway, set `cache_dir`, `log_dir` and `state_file` in `config.json` to absolute local paths, for example `"log_dir": "C:/wrf_data/logs"`.
4. If you want to share finished maps, copy them to Drive afterwards, or use the `post_command` setting. Do not make Drive the output folder.
5. After editing `config.json` locally, copy it back to Drive as your backup (it holds folder paths only, no passwords).

**What has and has not been tested.** The watcher's self-test passes on Linux. The Windows scheduling scripts (`install_windows_task.bat`, `run_wrf_watcher.bat`) and the full path from a real WRF file to a finished map were **not** run in this project's setup. Treat your first real run as a test: do it by hand and watch the log before you trust the schedule.
