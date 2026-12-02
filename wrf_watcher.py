#!/usr/bin/env python3
"""wrf_watcher - run build_wrf_explorer_animated.py on every new WRF NetCDF file.

Standard library only.  Python 3.9+.  Windows and Linux.

Default mode: run one cycle and exit (start it from Task Scheduler / systemd /
cron every check_interval_hours, 3-6 h).  --loop keeps the process resident.

Exit codes: 0 = nothing failed, 1 = at least one file failed (or the run was
interrupted), 2 = configuration / usage error.

See README.md for every config key.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import logging
import logging.handlers
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2

MIN_INTERVAL_H = 3
MAX_INTERVAL_H = 6
HASH_CHUNK = 1024 * 1024
STATE_VERSION = 1
PLACEHOLDERS = ("nc", "stem", "html", "run_dir", "output_dir", "latest")
RESERVED_BUILDER_FLAGS = ("--nc", "--out", "--cache", "--assets-dir")
OPEN_CHECK_CODE = (
    "import sys\n"
    "try:\n"
    "    import xarray as xr\n"
    "    ds = xr.open_dataset(sys.argv[1])\n"
    "    ds.close()\n"
    "except BaseException as exc:\n"
    "    print('%s: %s' % (type(exc).__name__, exc), file=sys.stderr)\n"
    "    sys.exit(3)\n"
)


class ConfigError(Exception):
    """Invalid configuration (exit code 2)."""


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    watch_dir: Path
    output_dir: Path
    cache_dir: Path
    log_dir: Path
    file_glob: str
    python: str
    builder_script: Path
    extra_args: Tuple[str, ...]
    check_interval_hours: float
    min_file_age_minutes: float
    keep_last_n_runs: int
    publish_latest: bool
    stability_wait_seconds: float
    max_failures: int
    builder_timeout_minutes: float
    html_name: str
    post_command: Tuple[str, ...]
    state_file: Path
    lock_file: Path


DEFAULTS: Dict[str, Any] = {
    "file_glob": "*.nc",
    "python": None,
    "builder_script": None,
    "extra_args": [],
    "check_interval_hours": 3,
    "min_file_age_minutes": 10,
    "keep_last_n_runs": 20,
    "publish_latest": True,
    "stability_wait_seconds": 30,
    "max_failures": 3,
    "builder_timeout_minutes": 240,
    "html_name": "kenya_wrf_explorer_animated.html",
    "post_command": [],
    "cache_dir": "cache",
    "log_dir": "logs",
    "state_file": "state.json",
    "lock_file": None,
}
REQUIRED_KEYS = ("watch_dir", "output_dir")


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _resolve(value: Any, base: Path, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{key}' must be a non-empty string path")
    p = Path(os.path.expandvars(os.path.expanduser(value)))
    return p if p.is_absolute() else (base / p)


def _str_list(value: Any, key: str) -> Tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ConfigError(f"'{key}' must be a list of strings")
    return tuple(value)


def build_config(raw: Dict[str, Any], base_dir: Path,
                 overrides: Optional[Dict[str, Any]] = None) -> Config:
    """Validate a raw dict (already parsed JSON) and return a Config."""
    data: Dict[str, Any] = dict(raw)
    known = set(DEFAULTS) | set(REQUIRED_KEYS)
    unknown = sorted(k for k in data if k not in known and not k.startswith("_"))
    if unknown:
        raise ConfigError(f"unknown config key(s): {', '.join(unknown)}. Allowed: {', '.join(sorted(known))}")
    for k in REQUIRED_KEYS:
        if k not in data:
            raise ConfigError(f"missing required config key '{k}'")
    merged = {**DEFAULTS, **data, **(overrides or {})}

    interval = merged["check_interval_hours"]
    if not _is_number(interval) or not (MIN_INTERVAL_H <= interval <= MAX_INTERVAL_H):
        raise ConfigError(
            f"check_interval_hours must be a number between {MIN_INTERVAL_H} and {MAX_INTERVAL_H} "
            f"(got {interval!r}). Edit config.json (and the schedule) to use 3, 4, 5 or 6 hours.")
    for key, lo in (("min_file_age_minutes", 0), ("stability_wait_seconds", 0), ("builder_timeout_minutes", 0)):
        v = merged[key]
        if not _is_number(v) or v < lo:
            raise ConfigError(f"'{key}' must be a number >= {lo} (got {v!r})")
    for key in ("keep_last_n_runs", "max_failures"):
        v = merged[key]
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            raise ConfigError(f"'{key}' must be an integer >= 1 (got {v!r})")
    if not isinstance(merged["publish_latest"], bool):
        raise ConfigError("'publish_latest' must be true or false")
    if not isinstance(merged["file_glob"], str) or not merged["file_glob"]:
        raise ConfigError("'file_glob' must be a non-empty string")
    html_name = merged["html_name"]
    if not isinstance(html_name, str) or not html_name.endswith(".html") or Path(html_name).name != html_name:
        raise ConfigError("'html_name' must be a plain file name ending in .html")

    extra = _str_list(merged["extra_args"], "extra_args")
    for a in extra:
        if a.split("=", 1)[0] in RESERVED_BUILDER_FLAGS:
            raise ConfigError(f"extra_args must not contain {a!r}: the watcher sets {', '.join(RESERVED_BUILDER_FLAGS)} itself")
    post = _str_list(merged["post_command"], "post_command")
    dummy = {k: "x" for k in PLACEHOLDERS}
    for a in post:
        try:
            a.format(**dummy)
        except (KeyError, IndexError, ValueError) as exc:
            raise ConfigError(f"post_command argument {a!r} is invalid ({exc!r}); "
                              f"allowed placeholders: " + ", ".join("{%s}" % p for p in PLACEHOLDERS)) from None

    watch_dir = _resolve(merged["watch_dir"], base_dir, "watch_dir")
    if not watch_dir.is_dir():
        raise ConfigError(f"watch_dir does not exist or is not a directory: {watch_dir}")
    output_dir = _resolve(merged["output_dir"], base_dir, "output_dir")
    cache_dir = _resolve(merged["cache_dir"], base_dir, "cache_dir")
    log_dir = _resolve(merged["log_dir"], base_dir, "log_dir")

    py = merged["python"] or sys.executable
    if not isinstance(py, str):
        raise ConfigError("'python' must be a string path (or null for the current interpreter)")
    if not (Path(py).is_file() or shutil.which(py)):
        raise ConfigError(f"python interpreter not found: {py}")
    if merged["builder_script"]:
        builder = _resolve(merged["builder_script"], base_dir, "builder_script")
    else:
        builder = Path(__file__).resolve().parent / "build_wrf_explorer_animated.py"
    if not builder.is_file():
        raise ConfigError(f"builder script not found: {builder}")

    state_file = _resolve(merged["state_file"], base_dir, "state_file")
    lock_file = _resolve(merged["lock_file"], base_dir, "lock_file") if merged["lock_file"] else log_dir / "wrf_watcher.lock"
    return Config(
        watch_dir=watch_dir, output_dir=output_dir, cache_dir=cache_dir, log_dir=log_dir,
        file_glob=merged["file_glob"], python=py, builder_script=builder, extra_args=extra,
        check_interval_hours=float(interval), min_file_age_minutes=float(merged["min_file_age_minutes"]),
        keep_last_n_runs=merged["keep_last_n_runs"], publish_latest=merged["publish_latest"],
        stability_wait_seconds=float(merged["stability_wait_seconds"]), max_failures=merged["max_failures"],
        builder_timeout_minutes=float(merged["builder_timeout_minutes"]), html_name=html_name,
        post_command=post, state_file=state_file, lock_file=lock_file)


def load_config(path: Path, overrides: Optional[Dict[str, Any]] = None) -> Config:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc} (on Windows write paths as C:/data or C:\\\\data)") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return build_config(raw, path.resolve().parent, overrides)


# --------------------------------------------------------------------------
# Logging (Africa/Nairobi timestamps)
# --------------------------------------------------------------------------
def nairobi_tz() -> dt.tzinfo:
    try:
        from zoneinfo import ZoneInfo  # Python 3.9+
        return ZoneInfo("Africa/Nairobi")
    except Exception:  # missing module or tzdata
        return dt.timezone(dt.timedelta(hours=3), "EAT")


class NairobiFormatter(logging.Formatter):
    def __init__(self, fmt: str, tz: dt.tzinfo) -> None:
        super().__init__(fmt)
        self._tz = tz

    def formatTime(self, record: logging.LogRecord, datefmt: Optional[str] = None) -> str:
        return dt.datetime.fromtimestamp(record.created, self._tz).strftime("%Y-%m-%d %H:%M:%S %z")


def setup_logging(log_dir: Optional[Path], name: str = "wrf_watcher", console: bool = True) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    fmt = NairobiFormatter("%(asctime)s [%(levelname)s] %(message)s", nairobi_tz())
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_dir / "watcher.log", maxBytes=1024 * 1024,
                                                  backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


# --------------------------------------------------------------------------
# Single-instance lock
# --------------------------------------------------------------------------
@contextlib.contextmanager
def instance_lock(path: Path) -> Iterator[bool]:
    """Yield True if the OS-level lock was obtained, else False.  Released on exit/crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            locked = False
        if locked:
            with contextlib.suppress(OSError):
                fh.seek(1)
                fh.truncate(1)
                fh.write(str(os.getpid()).encode("ascii"))
                fh.flush()
        yield locked
    finally:
        if locked:
            with contextlib.suppress(OSError):
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class FileInfo:
    path: Path
    size: int
    mtime_ns: int
    sha1: str

    @property
    def key(self) -> str:
        return str(self.path)

    @property
    def stem(self) -> str:
        return self.path.stem

    def age_minutes(self, now: Optional[float] = None) -> float:
        return ((now if now is not None else time.time()) - self.mtime_ns / 1e9) / 60.0


def partial_sha1(path: Path, size: int) -> str:
    """SHA-1 of the first and last 1 MB."""
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        h.update(fh.read(HASH_CHUNK))
        if size > HASH_CHUNK:
            fh.seek(max(0, size - HASH_CHUNK))
            h.update(fh.read(HASH_CHUNK))
    return h.hexdigest()


def inspect_file(path: Path) -> FileInfo:
    path = path.resolve()
    st = path.stat()
    return FileInfo(path, st.st_size, st.st_mtime_ns, partial_sha1(path, st.st_size))


def empty_state() -> Dict[str, Any]:
    return {"version": STATE_VERSION, "files": {}, "latest": None}


def load_state(path: Path, log: logging.Logger) -> Dict[str, Any]:
    if not path.exists():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            raise ValueError("unexpected structure")
        data.setdefault("latest", None)
        return data
    except (OSError, ValueError) as exc:
        backup = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        log.warning("state file %s unreadable (%s); moved to %s and starting empty", path, exc, backup.name)
        with contextlib.suppress(OSError):
            os.replace(path, backup)
        return empty_state()


def save_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def now_iso() -> str:
    return dt.datetime.now(nairobi_tz()).isoformat(timespec="seconds")


def same_file(info: FileInfo, entry: Dict[str, Any]) -> bool:
    return (entry.get("size") == info.size and entry.get("mtime_ns") == info.mtime_ns
            and entry.get("sha1") == info.sha1)


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------
@dataclass
class Plan:
    seen: int = 0
    todo: List[Tuple[FileInfo, str]] = field(default_factory=list)   # (info, reason), oldest first
    done: List[FileInfo] = field(default_factory=list)
    gave_up: List[FileInfo] = field(default_factory=list)
    vanished: List[Path] = field(default_factory=list)


def plan_cycle(cfg: Config, state: Dict[str, Any], force_file: Optional[Path] = None) -> Plan:
    plan = Plan()
    if force_file is not None:
        paths = [force_file]
    else:
        paths = sorted(p for p in cfg.watch_dir.glob(cfg.file_glob) if p.is_file())
    plan.seen = len(paths)
    for p in paths:
        try:
            info = inspect_file(p)
        except OSError:
            plan.vanished.append(p)
            continue
        if force_file is not None:
            plan.todo.append((info, "forced by --once-file"))
            continue
        entry = state["files"].get(info.key)
        if entry is None:
            plan.todo.append((info, "not in state"))
        elif not same_file(info, entry):
            plan.todo.append((info, "size/mtime/hash changed"))
        elif entry.get("status") == "done":
            plan.done.append(info)
        elif entry.get("status") == "failed":
            plan.gave_up.append(info)
        else:
            n = int(entry.get("failures", 0))
            plan.todo.append((info, f"retry (failed {n}/{cfg.max_failures} so far)"))
    plan.todo.sort(key=lambda t: (t[0].mtime_ns, t[0].key))
    return plan


# --------------------------------------------------------------------------
# Subprocess helpers
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class RunResult:
    status: str          # "exit" | "timeout" | "interrupted" | "spawn_error"
    returncode: Optional[int] = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "exit" and self.returncode == 0


def child_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def run_logged(cmd: Sequence[str], log_path: Path, stop: threading.Event,
               timeout_s: Optional[float], cwd: Optional[Path] = None) -> RunResult:
    """Run cmd (never via a shell), appending stdout+stderr to log_path."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as out:
        header = f"\n===== {now_iso()}  $ {subprocess.list2cmdline(list(cmd))}\n"
        out.write(header.encode("utf-8"))
        out.flush()
        try:
            proc = subprocess.Popen(list(cmd), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    cwd=str(cwd) if cwd else None, env=child_env(), shell=False)
        except OSError as exc:
            out.write(f"[watcher] could not start process: {exc}\n".encode("utf-8"))
            return RunResult("spawn_error", None, str(exc))
        started = time.monotonic()
        while True:
            try:
                rc = proc.wait(timeout=1.0)
                out.write(f"\n[watcher] exit code {rc}\n".encode("utf-8"))
                return RunResult("exit", rc)
            except subprocess.TimeoutExpired:
                pass
            if stop.is_set():
                _terminate(proc)
                out.write(b"\n[watcher] interrupted (stop requested)\n")
                return RunResult("interrupted")
            if timeout_s and time.monotonic() - started > timeout_s:
                _terminate(proc)
                out.write(f"\n[watcher] killed after timeout of {timeout_s:.0f}s\n".encode("utf-8"))
                return RunResult("timeout", None, f"timeout after {timeout_s:.0f}s")


def _terminate(proc: "subprocess.Popen[bytes]") -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def check_openable(cfg: Config, nc: Path) -> Tuple[bool, str]:
    """Open the file with xarray in a child process using the configured interpreter."""
    try:
        cp = subprocess.run([cfg.python, "-c", OPEN_CHECK_CODE, str(nc)], capture_output=True, text=True,
                            timeout=180, stdin=subprocess.DEVNULL, env=child_env(), shell=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"open check could not run: {exc}"
    if cp.returncode == 0:
        return True, ""
    lines = [ln for ln in (cp.stderr or "").strip().splitlines() if ln.strip()]
    return False, (lines[0] if lines else f"open check exited with {cp.returncode}")[:300]


def interruptible_sleep(stop: threading.Event, seconds: float) -> bool:
    """Sleep up to `seconds`; return True if stop was requested.  1 s slices keep Ctrl+C responsive on Windows."""
    end = time.monotonic() + seconds
    while not stop.is_set():
        left = end - time.monotonic()
        if left <= 0:
            return False
        stop.wait(min(1.0, left))
    return True


# --------------------------------------------------------------------------
# Output handling
# --------------------------------------------------------------------------
def rmtree_quiet(p: Path) -> None:
    if p.is_symlink() or p.is_file():
        with contextlib.suppress(OSError):
            p.unlink()
    elif p.exists():
        shutil.rmtree(p, ignore_errors=True)


def cleanup_stale(output_dir: Path) -> None:
    """Remove temp/old folders left behind by a crashed run (we hold the lock, so none are live)."""
    if not output_dir.is_dir():
        return
    for p in output_dir.iterdir():
        if p.name.startswith((".tmp-", ".old-", ".latest-")):
            rmtree_quiet(p)


def swap_into_place(tmp_dir: Path, final: Path) -> None:
    """Replace `final` by `tmp_dir` using renames only (same filesystem)."""
    old: Optional[Path] = None
    if final.exists() or final.is_symlink():
        old = final.with_name(f".old-{final.name}-{os.getpid()}")
        rmtree_quiet(old)
        os.rename(final, old)
    try:
        os.rename(tmp_dir, final)
    except OSError:
        if old is not None:
            with contextlib.suppress(OSError):
                os.rename(old, final)
        raise
    if old is not None:
        rmtree_quiet(old)


def publish_latest(output_dir: Path, stem: str) -> str:
    """Point output_dir/latest at output_dir/<stem>.  Symlink on Linux (copy fallback), copy on Windows."""
    latest = output_dir / "latest"
    target = output_dir / stem
    if os.name != "nt":
        tmp_link = output_dir / f".latest-{os.getpid()}"
        rmtree_quiet(tmp_link)
        try:
            tmp_link.symlink_to(stem, target_is_directory=True)
            if latest.exists() and not latest.is_symlink():   # a real folder from copy mode
                old = output_dir / f".old-latest-{os.getpid()}"
                os.rename(latest, old)
                os.replace(tmp_link, latest)
                rmtree_quiet(old)
            else:
                os.replace(tmp_link, latest)                  # atomic
            return "symlink"
        except OSError:
            rmtree_quiet(tmp_link)
    new = output_dir / f".latest-new-{os.getpid()}"
    rmtree_quiet(new)
    shutil.copytree(target, new)
    if latest.is_symlink():
        latest.unlink()
    swap_into_place(new, latest)
    return "copy"


def latest_target_name(output_dir: Path, state: Dict[str, Any]) -> Optional[str]:
    rec = state.get("latest")
    return rec.get("stem") if isinstance(rec, dict) else None


def prune_runs(cfg: Config, state: Dict[str, Any], in_progress: Sequence[str], log: logging.Logger) -> int:
    """Delete oldest run folders beyond keep_last_n_runs; never 'latest' nor protected stems."""
    out = cfg.output_dir
    runs: List[Tuple[float, Path]] = []
    for d in out.iterdir():
        if d.is_symlink() or not d.is_dir() or d.name.startswith(".") or d.name == "latest":
            continue
        html = d / cfg.html_name
        if html.is_file():
            runs.append((html.stat().st_mtime, d))
    runs.sort(key=lambda t: (t[0], t[1].name), reverse=True)
    protected = set(in_progress)
    tgt = latest_target_name(out, state)
    if tgt:
        protected.add(tgt)
    link = out / "latest"
    if link.is_symlink():
        protected.add(Path(os.readlink(link)).name)
    removed = 0
    for _, d in runs[cfg.keep_last_n_runs:]:
        if d.name in protected:
            continue
        log.info("retention: removing old run folder %s", d.name)
        shutil.rmtree(d, ignore_errors=True)
        removed += 1
    return removed


def format_post_command(cfg: Config, nc: Path, run_dir: Path) -> List[str]:
    values = {"nc": str(nc), "stem": nc.stem, "html": str(run_dir / cfg.html_name), "run_dir": str(run_dir),
              "output_dir": str(cfg.output_dir), "latest": str(cfg.output_dir / "latest")}
    return [a.format(**values) for a in cfg.post_command]


# --------------------------------------------------------------------------
# Cycle
# --------------------------------------------------------------------------
@dataclass
class CycleResult:
    seen: int = 0
    new: int = 0
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    post_failed: int = 0
    interrupted: bool = False
    duration: float = 0.0


def build_one(cfg: Config, log: logging.Logger, stop: threading.Event, info: FileInfo) -> Tuple[str, str]:
    """Build one file into a temp folder, then move into output_dir/<stem>.

    Returns (outcome, message); outcome is 'ok', 'failed' or 'interrupted'.
    """
    stem = info.stem
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.output_dir / f".tmp-{stem}-{os.getpid()}"
    rmtree_quiet(tmp)
    tmp.mkdir(parents=True)
    html_tmp = tmp / cfg.html_name
    cmd = [cfg.python, str(cfg.builder_script), "--nc", str(info.path), "--out", str(html_tmp),
           "--cache", str(cfg.cache_dir), *cfg.extra_args]
    build_log = cfg.log_dir / f"{stem}.log"
    timeout_s = cfg.builder_timeout_minutes * 60 if cfg.builder_timeout_minutes else None
    log.info("building %s (builder output: %s)", info.path.name, build_log)
    res = run_logged(cmd, build_log, stop, timeout_s, cwd=cfg.builder_script.parent)
    if res.status == "interrupted":
        rmtree_quiet(tmp)
        return "interrupted", "stop requested"
    if not res.ok:
        rmtree_quiet(tmp)
        why = res.message or f"builder exit code {res.returncode}"
        return "failed", why
    if not html_tmp.is_file():
        rmtree_quiet(tmp)
        return "failed", f"builder exited 0 but {cfg.html_name} was not created"
    if not (tmp / (html_tmp.stem + "_files")).is_dir():
        log.warning("%s: builder produced no %s_files folder (expected unless --inline is used)", stem, html_tmp.stem)
    final = cfg.output_dir / stem
    try:
        swap_into_place(tmp, final)
    except OSError as exc:
        rmtree_quiet(tmp)
        return "failed", f"could not move output into place: {exc}"
    return "ok", str(final)


def run_cycle(cfg: Config, log: logging.Logger, stop: threading.Event,
              force_file: Optional[Path] = None) -> CycleResult:
    t0 = time.monotonic()
    res = CycleResult()
    state = load_state(cfg.state_file, log)
    cleanup_stale(cfg.output_dir)
    plan = plan_cycle(cfg, state, force_file)
    res.seen = plan.seen
    res.new = len(plan.todo)
    for p in plan.vanished:
        log.warning("%s disappeared while scanning; ignored", p)
    for info in plan.gave_up:
        log.warning("%s is marked 'failed' (see %s.log); it will be retried only after the file changes",
                    info.path.name, info.stem)
    for info, reason in plan.todo:
        log.info("new/changed: %s (%s)", info.path.name, reason)

    # --- safety checks: age -> stable size -> opens with xarray
    candidates: List[FileInfo] = []
    for info, _ in plan.todo:
        if force_file is None and info.age_minutes() < cfg.min_file_age_minutes:
            log.info("skip %s: modified %.1f min ago, younger than min_file_age_minutes=%g; will retry next cycle",
                     info.path.name, info.age_minutes(), cfg.min_file_age_minutes)
            res.skipped += 1
        else:
            candidates.append(info)
    if candidates and cfg.stability_wait_seconds > 0:
        log.info("checking %d file(s) for stable size (waiting %gs)", len(candidates), cfg.stability_wait_seconds)
        if interruptible_sleep(stop, cfg.stability_wait_seconds):
            res.interrupted = True
    ready: List[FileInfo] = []
    for info in candidates:
        if res.interrupted:
            break
        try:
            size_now = info.path.stat().st_size
        except OSError as exc:
            log.warning("skip %s: cannot stat after wait (%s)", info.path.name, exc)
            res.skipped += 1
            continue
        if size_now != info.size:
            log.info("skip %s: size changed during the %gs check (%d -> %d bytes), still being written; will retry next cycle",
                     info.path.name, cfg.stability_wait_seconds, info.size, size_now)
            res.skipped += 1
            continue
        ok, why = check_openable(cfg, info.path)
        if not ok:
            log.warning("skip %s: unreadable by xarray (%s); will retry next cycle", info.path.name, why)
            res.skipped += 1
            continue
        ready.append(info)

    # --- build oldest -> newest
    for info in ready:
        if stop.is_set():
            res.interrupted = True
            break
        try:
            fresh = inspect_file(info.path)     # record what was actually built
        except OSError as exc:
            log.warning("skip %s: vanished before build (%s)", info.path.name, exc)
            res.skipped += 1
            continue
        entry = state["files"].get(fresh.key)
        prior = int(entry.get("failures", 0)) if entry and same_file(fresh, entry) and force_file is None else 0
        t_file = time.monotonic()
        outcome, msg = build_one(cfg, log, stop, fresh)
        rec: Dict[str, Any] = {"size": fresh.size, "mtime_ns": fresh.mtime_ns, "sha1": fresh.sha1,
                               "last_attempt": now_iso()}
        if outcome == "interrupted":
            res.interrupted = True
            log.warning("interrupted while building %s; temp output removed, file stays pending", info.path.name)
            break
        if outcome == "ok":
            run_dir = Path(msg)
            rec.update(status="done", failures=0, done_at=now_iso(), output=str(run_dir), last_error="")
            state["files"][fresh.key] = rec
            res.ok += 1
            log.info("OK %s -> %s (%.1fs)", info.path.name, run_dir, time.monotonic() - t_file)
            _publish_and_post(cfg, log, stop, state, fresh, run_dir, res)
        else:
            n = prior + 1
            status = "failed" if n >= cfg.max_failures else "retry"
            rec.update(status=status, failures=n, last_error=msg)
            state["files"][fresh.key] = rec
            res.failed += 1
            log.error("FAILED %s: %s (failure %d/%d%s)", info.path.name, msg, n, cfg.max_failures,
                      "; giving up until the file changes" if status == "failed" else "; will retry next cycle")
        save_state(cfg.state_file, state)

    if cfg.output_dir.is_dir():
        with contextlib.suppress(OSError):
            prune_runs(cfg, state, (), log)   # nothing is in progress any more
    res.duration = time.monotonic() - t0
    log.info("cycle summary: seen=%d new=%d ok=%d failed=%d skipped=%d duration=%.1fs%s",
             res.seen, res.new, res.ok, res.failed, res.skipped, res.duration,
             " (interrupted)" if res.interrupted else "")
    return res


def _publish_and_post(cfg: Config, log: logging.Logger, stop: threading.Event, state: Dict[str, Any],
                      info: FileInfo, run_dir: Path, res: CycleResult) -> None:
    if cfg.publish_latest:
        cur = state.get("latest")
        newest = (not isinstance(cur, dict) or info.mtime_ns >= int(cur.get("mtime_ns", 0))
                  or not (cfg.output_dir / str(cur.get("stem"))).is_dir())
        if newest:
            try:
                mode = publish_latest(cfg.output_dir, info.stem)
                state["latest"] = {"stem": info.stem, "mtime_ns": info.mtime_ns}
                log.info("latest -> %s (%s)", info.stem, mode)
            except OSError as exc:
                log.error("could not update 'latest': %s", exc)
        else:
            log.info("not updating 'latest': %s is older than the current latest (%s)", info.stem, cur.get("stem"))
    if cfg.post_command:
        cmd = format_post_command(cfg, info.path, run_dir)
        r = run_logged(cmd, cfg.log_dir / f"{info.stem}.log", stop, 3600, cwd=cfg.output_dir)
        if r.ok:
            log.info("post_command OK for %s", info.stem)
        elif r.status != "interrupted":
            res.post_failed += 1
            log.error("post_command failed for %s: %s", info.stem, r.message or f"exit code {r.returncode}")


# --------------------------------------------------------------------------
# Dry run
# --------------------------------------------------------------------------
def dry_run(cfg: Config, force_file: Optional[Path], out: Any = None) -> int:
    out = out or sys.stdout
    state = load_state(cfg.state_file, logging.getLogger("wrf_watcher.dry"))
    plan = plan_cycle(cfg, state, force_file)
    tz = nairobi_tz()

    def line(info: FileInfo) -> str:
        m = dt.datetime.fromtimestamp(info.mtime_ns / 1e9, tz).strftime("%Y-%m-%d %H:%M:%S %z")
        return f"{info.path.name}  mtime={m}  size={info.size}  age={info.age_minutes():.1f} min"

    print(f"DRY RUN - nothing is built, moved or written. watch_dir={cfg.watch_dir} glob={cfg.file_glob}", file=out)
    print(f"files seen: {plan.seen}", file=out)
    n = 0
    for info, reason in plan.todo:
        if force_file is None and info.age_minutes() < cfg.min_file_age_minutes:
            print(f"  DEFER    {line(info)}  [younger than min_file_age_minutes={cfg.min_file_age_minutes:g}]", file=out)
        else:
            n += 1
            print(f"  PROCESS #{n} {line(info)}  [{reason}]", file=out)
    for info in plan.done:
        print(f"  up-to-date {line(info)}  [already done]", file=out)
    for info in plan.gave_up:
        print(f"  GAVE-UP  {line(info)}  [failed {cfg.max_failures}x; waits for the file to change]", file=out)
    print(f"would process {n} file(s), oldest first. (Stable-size and xarray-open checks run only in a real cycle.)", file=out)
    return EXIT_OK


# --------------------------------------------------------------------------
# Self-test
# --------------------------------------------------------------------------
def self_test() -> int:
    results: List[Tuple[str, bool]] = []

    def check(name: str, cond: bool) -> None:
        results.append((name, cond))
        print(f"  [{'PASS' if cond else 'FAIL'}] {name}")

    print("wrf_watcher self-test")
    with tempfile.TemporaryDirectory(prefix="wrf_watcher_selftest_") as td:
        base = Path(td)
        watch = base / "watch dir"          # space on purpose
        watch.mkdir()
        fake = watch / "wrf_fake_20261028T03Z.nc"
        fake.write_bytes(b"")                # empty = not a valid netCDF
        builder = base / "never_called_builder.py"
        builder.write_text("raise SystemExit('self-test builder must not run')\n")
        raw = {"watch_dir": str(watch), "output_dir": str(base / "out"), "cache_dir": str(base / "cache"),
               "log_dir": str(base / "logs"), "builder_script": str(builder),
               "min_file_age_minutes": 0, "stability_wait_seconds": 0}
        cfg = build_config(raw, base)
        log = setup_logging(cfg.log_dir, name="wrf_watcher.selftest", console=False)
        res = run_cycle(cfg, log, threading.Event())
        for h in list(log.handlers):
            h.flush()
        text = (cfg.log_dir / "watcher.log").read_text(encoding="utf-8")
        for h in list(log.handlers):
            log.removeHandler(h)
            h.close()
        state = load_state(cfg.state_file, logging.getLogger("wrf_watcher.selftest.state"))
        check("fake empty .nc detected (seen=1, new=1)", res.seen == 1 and res.new == 1)
        check("skipped as unreadable (skipped=1, ok=0, failed=0)", (res.skipped, res.ok, res.failed) == (1, 0, 0))
        check("not recorded as done in state.json", fake.resolve().as_posix() not in
              {Path(k).as_posix() for k in state["files"]})
        check("reason logged ('unreadable by xarray')", "unreadable by xarray" in text and fake.name in text)
        check("no output folder created", not (cfg.output_dir / fake.stem).exists())
        for iv, expect in ((2, False), (3, True), (6, True), (7, False)):
            try:
                build_config({**raw, "check_interval_hours": iv}, base)
                got = True
            except ConfigError:
                got = False
            check(f"check_interval_hours={iv} {'accepted' if expect else 'rejected'}", got == expect)
        print("  log excerpt:")
        for ln in text.splitlines():
            print("    " + ln)
    bad = [n for n, ok in results if not ok]
    print("SELF-TEST " + ("PASSED" if not bad else "FAILED: " + "; ".join(bad)))
    return EXIT_OK if not bad else EXIT_FAILED


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def install_signal_handlers(stop: threading.Event, log: logging.Logger) -> None:
    def handler(signum: int, _frame: Any) -> None:
        if not stop.is_set():
            log.info("signal %s received: stopping after cleaning up", signal.Signals(signum).name)
        stop.set()

    names = ["SIGINT", "SIGTERM"] + (["SIGBREAK"] if os.name == "nt" else [])
    for n in names:
        sig = getattr(signal, n, None)
        if sig is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, handler)


def parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="wrf_watcher", description="Build the WRF explorer for every new NetCDF file.")
    ap.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.json"),
                    help="path to config.json (default: next to this script)")
    ap.add_argument("--loop", action="store_true", help="stay resident and run every check_interval_hours")
    ap.add_argument("--jitter-minutes", type=float, default=0.0, help="sleep a random 0..N minutes before each cycle")
    ap.add_argument("--dry-run", action="store_true", help="list what would be processed; run nothing, write nothing")
    ap.add_argument("--once-file", metavar="PATH", help="force-process this one file (ignores state and age)")
    ap.add_argument("--stability-wait-seconds", type=float, default=None,
                    help="override stability_wait_seconds from the config (default 30; use 0 for tests)")
    ap.add_argument("--self-test", action="store_true", help="run the built-in self-test and exit")
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.self_test:
        return self_test()
    if args.jitter_minutes < 0:
        print("wrf_watcher: --jitter-minutes must be >= 0", file=sys.stderr)
        return EXIT_CONFIG
    overrides: Dict[str, Any] = {}
    if args.stability_wait_seconds is not None:
        overrides["stability_wait_seconds"] = args.stability_wait_seconds
    try:
        cfg = load_config(Path(args.config), overrides)
        force = Path(args.once_file).expanduser() if args.once_file else None
        if force is not None and not force.is_file():
            raise ConfigError(f"--once-file: not a file: {force}")
    except ConfigError as exc:
        print(f"wrf_watcher: configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    if args.dry_run:
        return dry_run(cfg, force)

    log = setup_logging(cfg.log_dir)
    stop = threading.Event()
    install_signal_handlers(stop, log)
    with instance_lock(cfg.lock_file) as got:
        if not got:
            log.warning("another wrf_watcher instance holds the lock (%s); exiting immediately", cfg.lock_file)
            return EXIT_OK
        log.info("wrf_watcher started (pid %d, mode=%s, interval=%gh, watch_dir=%s)", os.getpid(),
                 "loop" if args.loop else "once", cfg.check_interval_hours, cfg.watch_dir)
        exit_code = EXIT_OK
        while True:
            if args.jitter_minutes > 0 and force is None:
                delay = random.uniform(0, args.jitter_minutes * 60)
                log.info("jitter: waiting %.0fs before the cycle", delay)
                if interruptible_sleep(stop, delay):
                    break
            try:
                res = run_cycle(cfg, log, stop, force)
            except Exception:  # keep a resident process alive; report as failure
                log.exception("unexpected error during cycle")
                res = CycleResult(failed=1)
            exit_code = EXIT_FAILED if (res.failed or res.post_failed or res.interrupted) else EXIT_OK
            if not args.loop or stop.is_set():
                break
            log.info("sleeping %gh until the next cycle", cfg.check_interval_hours)
            if interruptible_sleep(stop, cfg.check_interval_hours * 3600):
                break
        if args.loop and stop.is_set():
            log.info("wrf_watcher stopped cleanly")
            return EXIT_OK
        return exit_code


if __name__ == "__main__":
    sys.exit(main())
