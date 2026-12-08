#!/usr/bin/env python3
"""wrf_drive_watcher - watch a Google Drive folder for WRF NetCDF files and run the
unchanged ``build_wrf_explorer_animated.py`` builder on every new or changed file.

The watcher talks to the Google Drive API v3 directly (OAuth desktop client or a
service account).  It never uses a local "Google Drive for Desktop" sync folder.

Default mode runs ONE cycle and exits (for Task Scheduler / systemd / cron).
``--loop`` keeps the process resident.  See README.md for every setting.

Exit codes:
    0  no processing failures
    1  one or more files failed processing (builder / invalid NetCDF retries exhausted,
       publish error) or the run was interrupted while working
    2  configuration or setup error
    3  Google Drive authentication / API error

Python 3.9+, Windows and Linux.  Google libraries are imported lazily so that
``--self-test`` and the unit tests run without credentials or network access.
"""
from __future__ import annotations

import abc
import argparse
import ast
import contextlib
import datetime as dt
import fnmatch
import hashlib
import io
import json
import logging
import logging.handlers
import os
import random
import re
import shutil
import signal
import string
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import (Any, BinaryIO, Callable, Dict, Iterable, Iterator, List, Mapping, Optional,
                    Sequence, Set, Tuple)

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2
EXIT_DRIVE = 3

PROJECT_DIR = Path(__file__).resolve().parent
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
FOLDER_MIME = "application/vnd.google-apps.folder"
GOOGLE_APPS_PREFIX = "application/vnd.google-apps."
FILE_FIELDS = "id,name,mimeType,parents,size,modifiedTime,createdTime,md5Checksum,version,headRevisionId"
LIST_FIELDS = "nextPageToken,files(%s)" % FILE_FIELDS
PAGE_SIZE = 1000

MIN_INTERVAL_H = 3
MAX_INTERVAL_H = 6
STATE_VERSION = 1
HTML_NAME = "kenya_wrf_explorer_animated.html"
ASSETS_NAME = "kenya_wrf_explorer_animated_files"
STAGING_DIRNAME = ".staging"
BACKUP_DIRNAME = ".backup"
LATEST_NAME = "latest"
RESERVED_OUTPUT_NAMES = {LATEST_NAME, STAGING_DIRNAME, BACKUP_DIRNAME}

# builder flags the watcher manages itself, or that would break the output layout
MANAGED_BUILDER_FLAGS = ("--nc", "--out", "--assets-dir", "--cache")
FORBIDDEN_BUILDER_FLAGS = MANAGED_BUILDER_FLAGS + ("--gif-dir", "--offline-stub-from-html", "--help", "-h")
POST_COMMAND_PLACEHOLDERS = ("netcdf_path", "html_path", "assets_dir", "output_dir", "latest_dir",
                             "file_id", "file_name")

NAIROBI_TZ_NAME = "Africa/Nairobi"
PLACEHOLDER_RE = re.compile(r"(paste|_here|your[_-]|changeme|folder_?id)", re.I)
ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,}$")
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *("com%d" % i for i in range(1, 10)),
                    *("lpt%d" % i for i in range(1, 10))}


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------
class ConfigError(Exception):
    """Invalid configuration or setup problem (exit code 2)."""


class DriveError(Exception):
    """Base class for Google Drive errors (exit code 3)."""


class DriveAuthError(DriveError):
    """Authentication expired / revoked / permission denied."""


class DriveTransientError(DriveError):
    """Temporary API or network problem that persisted after retries."""


class DriveNotFoundError(DriveError):
    """File or folder not found (or not shared with the authenticated account)."""


class DrivePermanentError(DriveError):
    """Another non-retryable API error."""


class DownloadError(Exception):
    """Download incomplete or failed verification (size / checksum)."""


class PublishError(Exception):
    """Output could not be published."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")


_TIME_RE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)[Tt](\d\d):(\d\d):(\d\d)(?:\.(\d+))?([Zz]|[+-]\d\d:?\d\d)?$")


def parse_drive_time(text: str) -> dt.datetime:
    """Parse an RFC 3339 timestamp as returned by Drive (works on Python 3.9)."""
    m = _TIME_RE.match((text or "").strip())
    if not m:
        raise ValueError("unparseable Drive timestamp: %r" % (text,))
    y, mo, d, h, mi, s, frac, tz = m.groups()
    micro = int((frac or "0")[:6].ljust(6, "0"))
    if not tz or tz in ("Z", "z"):
        tzinfo = dt.timezone.utc
    else:
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        tzinfo = dt.timezone(sign * dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
    return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), micro, tzinfo=tzinfo)


def safe_name(name: str, max_len: int = 80) -> str:
    """Filesystem-safe version of a file name (Windows and Linux)."""
    out = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._ ")
    out = re.sub(r"_+", "_", out)[:max_len].strip("._ ")
    if not out:
        out = "file"
    if out.split(".")[0].lower() in WINDOWS_RESERVED:
        out = "_" + out
    return out


def safe_stem(name: str) -> str:
    stem = Path(name).stem if "." in name else name
    return safe_name(stem)


def write_private_file(path: Path, text: str) -> None:
    """Atomically write a file readable only by the owner (POSIX 0600; best effort on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%s" % uuid.uuid4().hex[:8])
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if os.name != "nt":
            os.chmod(str(tmp), 0o600)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%s" % uuid.uuid4().hex[:8])
    try:
        with open(str(tmp), "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


def remove_path(path: Path) -> None:
    """Remove a file, symlink or directory tree; tolerate read-only files on Windows."""
    if os.path.islink(str(path)) or path.is_file():
        path.unlink()
        return
    if not path.exists():
        return

    def _onerror(func: Callable[..., Any], p: str, _exc: Any) -> None:
        with contextlib.suppress(OSError):
            os.chmod(p, 0o700)
        func(p)

    shutil.rmtree(str(path), onerror=_onerror)


# --------------------------------------------------------------------------
# Logging (rotating, Africa/Nairobi, secrets redacted)
# --------------------------------------------------------------------------
def nairobi_tz() -> dt.tzinfo:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(NAIROBI_TZ_NAME)
    except Exception:  # zoneinfo missing or tzdata not installed (Windows without tzdata)
        return dt.timezone(dt.timedelta(hours=3), "EAT")  # East Africa Time has no DST


_SECRET_PATTERNS = [
    (re.compile(r"ya29\.[A-Za-z0-9_\-\.]+"), "ya29.[REDACTED]"),
    (re.compile(r"1//[A-Za-z0-9_\-\.]{20,}"), "1//[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.=]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:access|refresh|id)_token|client_secret|private_key)(['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]+"),
     r"\1\2[REDACTED]"),
]


def redact(text: str) -> str:
    for pat, repl in _SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
            record.args = None
        except Exception:
            pass
        return True


class NairobiFormatter(logging.Formatter):
    def formatTime(self, record: logging.LogRecord, datefmt: Optional[str] = None) -> str:
        stamp = dt.datetime.fromtimestamp(record.created, tz=nairobi_tz())
        return stamp.strftime(datefmt) if datefmt else stamp.isoformat(timespec="seconds")


def create_logger(log_dir: Path, name: str = "wrf_drive_watcher", console: bool = True) -> logging.Logger:
    """Create (or reconfigure) the main logger: logs/watcher.log, 1 MB x 5 backups, Nairobi time."""
    logger = logging.getLogger(name)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        with contextlib.suppress(Exception):
            h.close()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    fmt = NairobiFormatter("%(asctime)s %(levelname)-7s %(message)s")
    log_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.handlers.RotatingFileHandler(str(log_dir / "watcher.log"), maxBytes=1024 * 1024,
                                              backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(RedactFilter())
    logger.addHandler(fh)
    if console:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        sh.addFilter(RedactFilter())
        logger.addHandler(sh)
    return logger


def close_logger(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        logger.removeHandler(h)
        with contextlib.suppress(Exception):
            h.close()


class FileLog:
    """Per-file processing log: logs/<safe_filename>_<drive_file_id>.log (size capped)."""

    MAX_BYTES = 5 * 1024 * 1024

    def __init__(self, log_dir: Path, file_name: str, file_id: str) -> None:
        self.path = log_dir / ("%s_%s.log" % (safe_name(file_name), file_id))

    def write(self, text: str) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.MAX_BYTES:
                os.replace(str(self.path), str(self.path) + ".1")
            stamp = dt.datetime.now(tz=nairobi_tz()).isoformat(timespec="seconds")
            with open(str(self.path), "a", encoding="utf-8", errors="replace") as fh:
                for line in redact(text).rstrip("\n").split("\n"):
                    fh.write("%s %s\n" % (stamp, line))
        except OSError:
            pass


# --------------------------------------------------------------------------
# Builder flag discovery and builder_args validation
# --------------------------------------------------------------------------
def discover_builder_flags(script: Path) -> Set[str]:
    """Read the option strings the builder's argparse really defines (static, no execution)."""
    try:
        tree = ast.parse(script.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError) as exc:
        raise ConfigError("cannot read builder script %s: %s" % (script, exc))
    flags: Set[str] = {"-h", "--help"}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                    flags.add(arg.value)
    if len(flags) <= 2:
        raise ConfigError("no argparse options found in builder script %s" % script)
    return flags


_NUMBER_RE = re.compile(r"^-\d+(\.\d+)?$")


def validate_builder_args(args: Sequence[str], known_flags: Set[str]) -> List[str]:
    """Check config ``builder_args`` against the builder's real option list.

    Rejects unknown options, and every option that would clash with the paths the watcher
    manages (--nc/--out/--assets-dir/--cache, plus --gif-dir and --offline-stub-from-html),
    including argparse abbreviations (``--cac``, ``--assets``) and ``--flag=value`` forms.
    Returns the canonical option names that were used.
    """
    used: List[str] = []
    for token in args:
        if not isinstance(token, str):
            raise ConfigError("builder_args entries must be strings, got %r" % (token,))
        if not token.startswith("-") or _NUMBER_RE.match(token):
            continue  # a value (e.g. 'rain', '3', '-1')
        if not token.startswith("--"):
            if token == "-h":
                raise ConfigError("builder_args: '-h' is not allowed")
            raise ConfigError("builder_args: unsupported option %r (the builder only has long options)" % token)
        name = token.split("=", 1)[0]
        if name == "--":
            raise ConfigError("builder_args: '--' is not allowed")
        if name in known_flags:
            canonical = name
        else:
            matches = sorted(f for f in known_flags if f.startswith("--") and f.startswith(name))
            if len(matches) > 1:
                raise ConfigError("builder_args: option %r is ambiguous (%s)" % (token, ", ".join(matches)))
            if not matches:
                supported = ", ".join(sorted(f for f in known_flags if f.startswith("--")
                                             and f not in FORBIDDEN_BUILDER_FLAGS))
                raise ConfigError("builder_args: %r is not an option of the builder. Supported: %s"
                                  % (token, supported))
            canonical = matches[0]
        if canonical in FORBIDDEN_BUILDER_FLAGS:
            if canonical in MANAGED_BUILDER_FLAGS:
                why = "the watcher supplies it itself"
            else:
                why = "it would break the output layout"
            raise ConfigError("builder_args: %r (%s) is not allowed: %s" % (token, canonical, why))
        used.append(canonical)
    return used


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    base_dir: Path
    builder_script: Path
    python_path: Optional[str]
    drive_folder_id: str
    recursive: bool
    shared_drive_id: Optional[str]
    include_shared_drives: bool
    auth_mode: str
    credentials_file: Path
    token_file: Path
    service_account_file: Path
    file_glob: str
    download_dir: Path
    output_dir: Path
    cache_dir: Path
    log_dir: Path
    state_file: Path
    lock_file: Path
    check_interval_hours: float
    jitter_minutes: float
    min_file_age_minutes: float
    stable_check_seconds: float
    max_retries: int
    keep_last_n_runs: int
    publish_latest: bool
    latest_mode: str
    builder_args: Tuple[str, ...]
    builder_timeout_minutes: Optional[float]
    post_command: Tuple[str, ...]
    post_command_ok_codes: Tuple[int, ...]
    post_command_timeout_minutes: float
    keep_downloads: bool
    download_chunk_mb: int

    @property
    def max_attempts(self) -> int:
        """1 initial attempt + max_retries retries."""
        return 1 + self.max_retries

    @property
    def inline_mode(self) -> bool:
        flags = validate_builder_args(self.builder_args, {"--inline", "--help", "-h"}) if False else None
        return any(a == "--inline" or (a.startswith("--in") and "--inline".startswith(a.split("=")[0]))
                   for a in self.builder_args)

    def builder_python(self) -> str:
        return self.python_path or sys.executable


DEFAULTS: Dict[str, Any] = {
    "builder_script": "build_wrf_explorer_animated.py",
    "python_path": None,
    "drive_folder_id": None,
    "recursive": True,
    "shared_drive_id": None,
    "include_shared_drives": True,
    "auth_mode": "oauth",
    "credentials_file": "credentials.json",
    "token_file": "token.json",
    "service_account_file": "service_account.json",
    "file_glob": "*.nc",
    "download_dir": "downloads",
    "output_dir": "output",
    "cache_dir": "cache",
    "log_dir": "logs",
    "state_file": "state.json",
    "lock_file": "watcher.lock",
    "check_interval_hours": 3,
    "jitter_minutes": 0,
    "min_file_age_minutes": 10,
    "stable_check_seconds": 30,
    "max_retries": 3,
    "keep_last_n_runs": 20,
    "publish_latest": True,
    "latest_mode": "auto",
    "builder_args": [],
    "builder_timeout_minutes": 240,
    "post_command": [],
    "post_command_ok_codes": [0],
    "post_command_timeout_minutes": 30,
    "keep_downloads": False,
    "download_chunk_mb": 32,
}


def extract_drive_id(value: Any, what: str) -> str:
    """Accept a bare ID or a Drive URL (…/folders/<id>, …?id=<id>); reject placeholders."""
    if value is None or not isinstance(value, str) or not value.strip():
        raise ConfigError("%s is not set. Set it in config.json (see README: 'How to obtain the folder ID'). "
                          "The watcher never searches the whole Drive." % what)
    text = value.strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", text) or re.search(r"[?&]id=([A-Za-z0-9_-]+)", text)
    if m:
        text = m.group(1)
    if PLACEHOLDER_RE.search(text):
        raise ConfigError("%s still contains the placeholder %r. Replace it with your real Google Drive ID "
                          "(see README: 'How to obtain the folder ID')." % (what, value))
    if not ID_RE.match(text):
        raise ConfigError("%s %r does not look like a Google Drive ID (letters, digits, '-' and '_')"
                          % (what, value))
    return text


def _resolve(value: Any, base: Path, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("%s must be a non-empty path string" % key)
    p = Path(os.path.expandvars(value)).expanduser()
    if not p.is_absolute():
        p = base / p
    return Path(os.path.abspath(str(p)))


def _num(cfg: Mapping[str, Any], key: str, lo: float, hi: Optional[float] = None,
         allow_none: bool = False) -> Optional[float]:
    v = cfg[key]
    if v is None and allow_none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConfigError("%s must be a number, got %r" % (key, v))
    if v < lo or (hi is not None and v > hi):
        rng = "at least %s" % lo if hi is None else "between %s and %s" % (lo, hi)
        raise ConfigError("%s must be %s, got %r" % (key, rng, v))
    return float(v)


def _bool(cfg: Mapping[str, Any], key: str) -> bool:
    if not isinstance(cfg[key], bool):
        raise ConfigError("%s must be true or false, got %r" % (key, cfg[key]))
    return cfg[key]


def validate_post_command(cmd: Sequence[Any]) -> Tuple[str, ...]:
    if not isinstance(cmd, list) or not all(isinstance(c, str) for c in cmd):
        raise ConfigError("post_command must be a list of strings (an argument list, not a shell string)")
    formatter = string.Formatter()
    for part in cmd:
        try:
            fields = [f for _, f, _, _ in formatter.parse(part) if f is not None]
        except ValueError as exc:
            raise ConfigError("post_command argument %r has a bad placeholder: %s" % (part, exc))
        for f in fields:
            if f not in POST_COMMAND_PLACEHOLDERS:
                raise ConfigError("post_command placeholder {%s} is not supported. Use: %s"
                                  % (f, ", ".join("{%s}" % p for p in POST_COMMAND_PLACEHOLDERS)))
    return tuple(cmd)


def config_from_dict(raw: Mapping[str, Any], base_dir: Path, *, check_builder: bool = True,
                     require_folder: bool = True) -> Config:
    if not isinstance(raw, Mapping):
        raise ConfigError("the configuration must be a JSON object")
    unknown = sorted(set(raw) - set(DEFAULTS))
    if unknown:
        raise ConfigError("unknown configuration key(s): %s (typo?). Known keys: %s"
                          % (", ".join(unknown), ", ".join(sorted(DEFAULTS))))
    c: Dict[str, Any] = dict(DEFAULTS)
    c.update(raw)

    interval = c["check_interval_hours"]
    if isinstance(interval, bool) or not isinstance(interval, (int, float)) \
            or not (MIN_INTERVAL_H <= interval <= MAX_INTERVAL_H):
        raise ConfigError("check_interval_hours must be a number from %d to %d, got %r"
                          % (MIN_INTERVAL_H, MAX_INTERVAL_H, interval))

    folder_id = ""
    if require_folder:
        folder_id = extract_drive_id(c["drive_folder_id"], "drive_folder_id")
    shared = c["shared_drive_id"]
    if shared is not None:
        shared = extract_drive_id(shared, "shared_drive_id")
    include_shared = _bool(c, "include_shared_drives")
    if shared and not include_shared:
        raise ConfigError("shared_drive_id is set but include_shared_drives is false; set it to true")

    auth_mode = c["auth_mode"]
    if auth_mode not in ("oauth", "service_account"):
        raise ConfigError("auth_mode must be 'oauth' or 'service_account', got %r" % (auth_mode,))
    glob = c["file_glob"]
    if not isinstance(glob, str) or not glob.strip():
        raise ConfigError("file_glob must be a non-empty string such as '*.nc'")
    latest_mode = c["latest_mode"]
    if latest_mode not in ("auto", "copy", "symlink"):
        raise ConfigError("latest_mode must be 'auto', 'copy' or 'symlink', got %r" % (latest_mode,))
    py = c["python_path"]
    if py is not None and (not isinstance(py, str) or not py.strip()):
        raise ConfigError("python_path must be null or a path string")
    if py is not None and not Path(py).exists():
        raise ConfigError("python_path %r does not exist" % py)

    max_retries = c["max_retries"]
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ConfigError("max_retries must be an integer >= 0, got %r" % (max_retries,))
    keep_n = c["keep_last_n_runs"]
    if isinstance(keep_n, bool) or not isinstance(keep_n, int) or keep_n < 1:
        raise ConfigError("keep_last_n_runs must be an integer >= 1, got %r" % (keep_n,))
    chunk = c["download_chunk_mb"]
    if isinstance(chunk, bool) or not isinstance(chunk, int) or not (1 <= chunk <= 512):
        raise ConfigError("download_chunk_mb must be an integer from 1 to 512, got %r" % (chunk,))
    codes = c["post_command_ok_codes"]
    if not isinstance(codes, list) or not codes or not all(isinstance(x, int) and not isinstance(x, bool)
                                                           for x in codes):
        raise ConfigError("post_command_ok_codes must be a non-empty list of integers")

    builder = _resolve(c["builder_script"], base_dir, "builder_script")
    b_args = c["builder_args"]
    if not isinstance(b_args, list) or not all(isinstance(a, str) for a in b_args):
        raise ConfigError("builder_args must be a list of strings, e.g. [\"--mode\", \"hourly\"]")
    if check_builder:
        if not builder.is_file():
            raise ConfigError("builder_script not found: %s" % builder)
        validate_builder_args(b_args, discover_builder_flags(builder))

    return Config(
        base_dir=base_dir, builder_script=builder, python_path=py, drive_folder_id=folder_id,
        recursive=_bool(c, "recursive"), shared_drive_id=shared, include_shared_drives=include_shared,
        auth_mode=auth_mode,
        credentials_file=_resolve(c["credentials_file"], base_dir, "credentials_file"),
        token_file=_resolve(c["token_file"], base_dir, "token_file"),
        service_account_file=_resolve(c["service_account_file"], base_dir, "service_account_file"),
        file_glob=glob.strip(),
        download_dir=_resolve(c["download_dir"], base_dir, "download_dir"),
        output_dir=_resolve(c["output_dir"], base_dir, "output_dir"),
        cache_dir=_resolve(c["cache_dir"], base_dir, "cache_dir"),
        log_dir=_resolve(c["log_dir"], base_dir, "log_dir"),
        state_file=_resolve(c["state_file"], base_dir, "state_file"),
        lock_file=_resolve(c["lock_file"], base_dir, "lock_file"),
        check_interval_hours=float(interval),
        jitter_minutes=_num(c, "jitter_minutes", 0) or 0.0,
        min_file_age_minutes=_num(c, "min_file_age_minutes", 0) or 0.0,
        stable_check_seconds=_num(c, "stable_check_seconds", 0) or 0.0,
        max_retries=max_retries, keep_last_n_runs=keep_n,
        publish_latest=_bool(c, "publish_latest"), latest_mode=latest_mode,
        builder_args=tuple(b_args),
        builder_timeout_minutes=_num(c, "builder_timeout_minutes", 1, allow_none=True),
        post_command=validate_post_command(c["post_command"]),
        post_command_ok_codes=tuple(codes),
        post_command_timeout_minutes=_num(c, "post_command_timeout_minutes", 1) or 30.0,
        keep_downloads=_bool(c, "keep_downloads"), download_chunk_mb=chunk,
    )


def load_config(path: Path, base_dir: Optional[Path] = None, **kwargs: Any) -> Config:
    """Load and validate a JSON config.  Relative paths resolve against ``base_dir``
    (default: the folder that contains this script, never the working directory)."""
    path = Path(path)
    if not path.is_file():
        raise ConfigError("configuration file not found: %s" % path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError("%s is not valid JSON: %s (line %d, column %d). JSON does not allow comments "
                          "or trailing commas." % (path, exc.msg, exc.lineno, exc.colno))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc))
    return config_from_dict(raw, base_dir or PROJECT_DIR, **kwargs)


# --------------------------------------------------------------------------
# Drive metadata
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class DriveFile:
    id: str
    name: str
    mime_type: str = ""
    parent_id: str = ""
    size: Optional[int] = None
    modified_time: str = ""
    created_time: str = ""
    md5: Optional[str] = None
    version: Optional[str] = None
    head_revision_id: Optional[str] = None

    @classmethod
    def from_api(cls, d: Mapping[str, Any], parent_fallback: str = "") -> "DriveFile":
        parents = d.get("parents") or []
        size = d.get("size")
        return cls(
            id=str(d["id"]), name=str(d.get("name", "")), mime_type=str(d.get("mimeType", "")),
            parent_id=str(parents[0]) if parents else parent_fallback,
            size=int(size) if size not in (None, "") else None,
            modified_time=str(d.get("modifiedTime", "")), created_time=str(d.get("createdTime", "")),
            md5=(str(d["md5Checksum"]).lower() if d.get("md5Checksum") else None),
            version=(str(d["version"]) if d.get("version") not in (None, "") else None),
            head_revision_id=(str(d["headRevisionId"]) if d.get("headRevisionId") else None),
        )

    @property
    def fingerprint(self) -> str:
        """Stable hash of id, name, size, modified time, checksum and version (spec section 5)."""
        payload = json.dumps([self.id, self.name, self.size, self.modified_time, self.md5, self.version,
                              self.head_revision_id], separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def stability_signature(self) -> Tuple[Any, ...]:
        """What must not change while we wait for an upload to finish."""
        return (self.size, self.modified_time, self.md5, self.version, self.head_revision_id)

    def modified_dt(self) -> dt.datetime:
        return parse_drive_time(self.modified_time)

    def local_stem(self) -> str:
        return safe_stem(self.name)


# --------------------------------------------------------------------------
# Drive API abstraction (so tests can inject a mock)
# --------------------------------------------------------------------------
class DriveApi(abc.ABC):
    """The small interface the watcher needs.  Real: GoogleDriveApi.  Tests: mocks."""

    @abc.abstractmethod
    def list_page(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """One files.list call.  Returns the raw response ({'files': [...], 'nextPageToken': ...})."""

    @abc.abstractmethod
    def get_file(self, file_id: str, fields: str) -> Dict[str, Any]:
        """files.get metadata."""

    @abc.abstractmethod
    def download(self, file_id: str, fh: BinaryIO, chunk_size: int) -> None:
        """files.get_media streamed in chunks into ``fh``."""

    def get_about(self) -> Dict[str, Any]:
        return {}


def classify_exception(exc: BaseException) -> Tuple[str, str]:
    """Map a Google/network exception to (kind, message); kind is auth|transient|notfound|permanent.

    Pure function: never contacts the network.  Messages never contain tokens.
    """
    status: Optional[int] = None
    reason = ""
    message = ""
    cls = type(exc).__name__
    resp = getattr(exc, "resp", None)
    if resp is not None and hasattr(resp, "status"):  # googleapiclient.errors.HttpError
        try:
            status = int(resp.status)
        except (TypeError, ValueError):
            status = None
        content = getattr(exc, "content", b"") or b""
        try:
            body = json.loads(content.decode("utf-8", "replace") if isinstance(content, bytes) else content)
            err = body.get("error", {})
            message = str(err.get("message", ""))
            errors = err.get("errors") or []
            reason = str(errors[0].get("reason", "")) if errors else str(err.get("status", ""))
        except Exception:
            message = ""
        message = message or getattr(exc, "reason", "") or ""
        if status is not None:
            if status == 401:
                return "auth", "HTTP 401: credentials rejected or expired (%s)" % (message or "unauthorized")
            if status in (429, 500, 502, 503, 504):
                return "transient", "HTTP %d: %s" % (status, message or "temporary Drive API error")
            if status == 403:
                rate = {"rateLimitExceeded", "userRateLimitExceeded", "sharingRateLimitExceeded",
                        "quotaExceeded", "dailyLimitExceeded", "backendError"}
                filelevel = {"cannotDownloadFile", "cannotDownloadAbusiveFile", "downloadRestricted"}
                if reason in rate:
                    return "transient", "HTTP 403 %s: %s" % (reason, message)
                if reason in filelevel:
                    return "permanent", "HTTP 403 %s: this file cannot be downloaded (%s)" % (reason, message)
                hint = ""
                if reason in ("accessNotConfigured", "SERVICE_DISABLED"):
                    hint = " Enable the Google Drive API for the Google Cloud project."
                return "auth", "HTTP 403 %s: permission denied (%s).%s" % (reason or "forbidden", message, hint)
            if status == 404:
                return "notfound", "HTTP 404: not found or not shared with this account (%s)" % message
            if status == 400 and reason in ("invalid_grant",):
                return "auth", "HTTP 400 invalid_grant: authorization expired or revoked"
            return "permanent", "HTTP %d: %s" % (status, message or "Drive API error")
    mod = type(exc).__module__ or ""
    if mod.startswith("google.auth"):
        if cls == "TransportError" or getattr(exc, "retryable", False):
            return "transient", "network problem while contacting Google auth: %s" % cls
        text = str(exc)
        return "auth", "Google authentication failed (%s): %s" % (cls, redact(text)[:200])
    if mod.startswith("oauthlib") or mod.startswith("requests_oauthlib"):
        return "auth", "OAuth error (%s): %s" % (cls, redact(str(exc))[:200])
    transient_types: Tuple[type, ...] = (ConnectionError, TimeoutError, OSError, EOFError)
    if isinstance(exc, transient_types) or mod.startswith("httplib2") or mod.startswith("ssl") \
            or mod.startswith("socket") or cls in ("HttpLib2Error", "ServerNotFoundError"):
        return "transient", "network error (%s): %s" % (cls, redact(str(exc))[:200])
    return "permanent", "%s: %s" % (cls, redact(str(exc))[:200])


def translate_exception(exc: BaseException) -> DriveError:
    kind, msg = classify_exception(exc)
    return {"auth": DriveAuthError, "transient": DriveTransientError,
            "notfound": DriveNotFoundError}.get(kind, DrivePermanentError)(msg)


def retry_call(fn: Callable[[], Any], *, attempts: int = 5, base_delay: float = 1.0, max_delay: float = 60.0,
               sleep: Callable[[float], Any] = time.sleep, rng: Optional[random.Random] = None,
               on_retry: Optional[Callable[[int, Exception, float], None]] = None) -> Any:
    """Run ``fn``; retry DriveTransientError with exponential backoff + jitter."""
    rng = rng or random.Random()
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except DriveTransientError as exc:
            if attempt >= attempts:
                raise
            delay = min(max_delay, base_delay * (2 ** (attempt - 1))) * (0.75 + rng.random() * 0.5)
            if on_retry:
                on_retry(attempt, exc, delay)
            sleep(delay)
    raise AssertionError("unreachable")


class GoogleDriveApi(DriveApi):
    """Real Drive API v3 client (imports the Google libraries lazily)."""

    def __init__(self, service: Any, *, sleep: Callable[[float], Any] = time.sleep,
                 log: Optional[logging.Logger] = None, api_attempts: int = 5) -> None:
        self._service = service
        self._sleep = sleep
        self._log = log
        self._attempts = api_attempts

    def _call(self, fn: Callable[[], Any]) -> Any:
        def wrapped() -> Any:
            try:
                return fn()
            except DriveError:
                raise
            except Exception as exc:
                raise translate_exception(exc) from None

        def note(attempt: int, exc: Exception, delay: float) -> None:
            if self._log:
                self._log.warning("transient Drive error (%s); retry %d in %.1fs", exc, attempt, delay)

        return retry_call(wrapped, attempts=self._attempts, sleep=self._sleep, on_retry=note)

    def list_page(self, params: Dict[str, Any]) -> Dict[str, Any]:
        return self._call(lambda: self._service.files().list(**params).execute(num_retries=2))

    def get_file(self, file_id: str, fields: str) -> Dict[str, Any]:
        return self._call(lambda: self._service.files().get(
            fileId=file_id, fields=fields, supportsAllDrives=True).execute(num_retries=2))

    def get_about(self) -> Dict[str, Any]:
        return self._call(lambda: self._service.about().get(fields="user(displayName,emailAddress)").execute())

    def download(self, file_id: str, fh: BinaryIO, chunk_size: int) -> None:
        from googleapiclient.http import MediaIoBaseDownload  # lazy

        def run() -> None:
            request = self._service.files().get_media(fileId=file_id, supportsAllDrives=True)
            downloader = MediaIoBaseDownload(fh, request, chunksize=chunk_size)
            done = False
            while not done:
                _status, done = downloader.next_chunk(num_retries=3)

        # a transient failure restarts from byte 0 (the caller truncates the .part file first)
        def restartable() -> None:
            fh.seek(0)
            fh.truncate()
            run()

        self._call(restartable)


# --------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------
def build_credentials(cfg: Config, *, interactive: bool = False, open_browser: bool = True,
                      log: Optional[logging.Logger] = None) -> Any:
    """Return Google credentials.  Interactive OAuth only when ``interactive`` is True
    (never during scheduled runs)."""
    if cfg.auth_mode == "service_account":
        if not cfg.service_account_file.is_file():
            raise ConfigError("service account file not found: %s (auth_mode is 'service_account')"
                              % cfg.service_account_file)
        try:
            from google.oauth2 import service_account
            return service_account.Credentials.from_service_account_file(str(cfg.service_account_file),
                                                                         scopes=SCOPES)
        except (ValueError, KeyError) as exc:
            raise ConfigError("service account file %s is not a valid key file: %s" % (cfg.service_account_file, exc))

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    creds = None
    if cfg.token_file.is_file():
        try:
            creds = Credentials.from_authorized_user_file(str(cfg.token_file), SCOPES)
        except (ValueError, KeyError) as exc:
            if not interactive:
                raise DriveAuthError("token file %s is unreadable (%s). Re-authorize with: "
                                     "python wrf_drive_watcher.py --test-connection" % (cfg.token_file, exc))
            creds = None
    if creds is not None and creds.valid:
        return creds
    if creds is not None and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            write_private_file(cfg.token_file, creds.to_json())
            return creds
        except Exception as exc:
            kind, msg = classify_exception(exc)
            if kind == "transient":
                raise DriveTransientError(msg)
            if not interactive:
                raise DriveAuthError(
                    "the saved Google authorization was rejected (%s). It has probably expired or been revoked "
                    "(OAuth apps in 'Testing' mode expire after 7 days). Re-authorize interactively with: "
                    "python wrf_drive_watcher.py --test-connection" % msg)
            creds = None
    if not interactive:
        raise DriveAuthError("not authorized yet: %s has no usable token. Run once, interactively: "
                             "python wrf_drive_watcher.py --test-connection" % cfg.token_file.name)
    if not cfg.credentials_file.is_file():
        raise ConfigError("OAuth client file not found: %s. Download it from Google Cloud Console "
                          "(APIs & Services > Credentials > OAuth client ID > Desktop app) and save it there."
                          % cfg.credentials_file)
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(cfg.credentials_file), SCOPES)
    if log:
        log.info("starting interactive Google authorization (open_browser=%s)", open_browser)
    creds = flow.run_local_server(port=0, open_browser=open_browser)
    write_private_file(cfg.token_file, creds.to_json())
    return creds


def build_drive_api(cfg: Config, *, interactive: bool = False, open_browser: bool = True,
                    log: Optional[logging.Logger] = None) -> DriveApi:
    creds = build_credentials(cfg, interactive=interactive, open_browser=open_browser, log=log)
    if cfg.auth_mode == "oauth" and not cfg.credentials_file.is_file() and log:
        log.info("note: %s not found, using the saved token only", cfg.credentials_file.name)
    import httplib2
    import google_auth_httplib2
    from googleapiclient.discovery import build
    http = google_auth_httplib2.AuthorizedHttp(creds, http=httplib2.Http(timeout=120))
    service = build("drive", "v3", http=http, cache_discovery=False)
    return GoogleDriveApi(service, log=log)


def check_credentials_present(cfg: Config) -> None:
    """Cheap setup check done before any network access (exit code 2 with a clear message)."""
    if cfg.auth_mode == "service_account":
        if not cfg.service_account_file.is_file():
            raise ConfigError("service account file not found: %s" % cfg.service_account_file)
    elif not cfg.token_file.is_file() and not cfg.credentials_file.is_file():
        raise ConfigError(
            "no Google credentials found: neither %s nor %s exists. Create an OAuth Desktop client in Google "
            "Cloud Console, save it as credentials.json in the project folder, then run: "
            "python wrf_drive_watcher.py --test-connection (see README)."
            % (cfg.credentials_file.name, cfg.token_file.name))


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
def build_list_params(cfg: Config, folder_id: str, page_token: Optional[str]) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "q": "'%s' in parents and trashed=false" % folder_id,
        "fields": LIST_FIELDS,
        "pageSize": PAGE_SIZE,
        "spaces": "drive",
    }
    if cfg.shared_drive_id:
        params.update(corpora="drive", driveId=cfg.shared_drive_id, includeItemsFromAllDrives=True,
                      supportsAllDrives=True)
    elif cfg.include_shared_drives:
        params.update(includeItemsFromAllDrives=True, supportsAllDrives=True)
    if page_token:
        params["pageToken"] = page_token
    return params


def matches_glob(name: str, pattern: str) -> bool:
    """Case-insensitive on every platform, applied in Python (Drive cannot do suffix search)."""
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


@dataclass
class Discovery:
    files: List[DriveFile] = field(default_factory=list)            # binary files matching file_glob
    non_matching: List[DriveFile] = field(default_factory=list)     # binary files not matching
    examined: int = 0
    folders_visited: int = 0


def discover_files(api: DriveApi, cfg: Config) -> Discovery:
    """List the configured folder (and sub-folders when recursive); follow every nextPageToken."""
    result = Discovery()
    seen_files: Set[str] = set()
    seen_folders: Set[str] = set()
    queue: List[str] = [cfg.drive_folder_id]
    while queue:
        folder = queue.pop(0)
        if folder in seen_folders:
            continue
        seen_folders.add(folder)
        result.folders_visited += 1
        token: Optional[str] = None
        while True:
            resp = api.list_page(build_list_params(cfg, folder, token))
            for item in resp.get("files", []) or []:
                result.examined += 1
                mime = item.get("mimeType", "")
                if mime == FOLDER_MIME:
                    if cfg.recursive and item["id"] not in seen_folders:
                        queue.append(item["id"])
                    continue
                if mime.startswith(GOOGLE_APPS_PREFIX):
                    continue
                if item["id"] in seen_files:
                    continue
                seen_files.add(item["id"])
                df = DriveFile.from_api(item, parent_fallback=folder)
                (result.files if matches_glob(df.name, cfg.file_glob) else result.non_matching).append(df)
            token = resp.get("nextPageToken")
            if not token:
                break
    return result


def check_folder(api: DriveApi, cfg: Config) -> Dict[str, Any]:
    """Confirm the configured ID exists, is readable and is a folder."""
    try:
        meta = api.get_file(cfg.drive_folder_id, "id,name,mimeType,driveId")
    except DriveNotFoundError as exc:
        raise DriveNotFoundError("configured drive_folder_id %s was not found or is not shared with the "
                                 "authenticated account (%s). Check the ID and the sharing settings."
                                 % (cfg.drive_folder_id, exc))
    if meta.get("mimeType") != FOLDER_MIME:
        raise ConfigError("drive_folder_id %s is not a folder (mimeType %s)"
                          % (cfg.drive_folder_id, meta.get("mimeType")))
    return meta


# --------------------------------------------------------------------------
# Age / stability checks
# --------------------------------------------------------------------------
def file_age_minutes(f: DriveFile, now: dt.datetime) -> float:
    return (now - f.modified_dt()).total_seconds() / 60.0


def is_old_enough(f: DriveFile, now: dt.datetime, min_age_minutes: float) -> bool:
    return file_age_minutes(f, now) >= min_age_minutes


@dataclass
class StabilityResult:
    stable: bool
    reason: str = ""
    meta: Optional[DriveFile] = None


def check_stability(api: DriveApi, listed: DriveFile, wait_seconds: float,
                    sleep: Callable[[float], Any] = time.sleep) -> StabilityResult:
    """Fetch metadata, wait, fetch again; size/modifiedTime/checksum/version must not change.
    The listing-time metadata is compared too."""
    first = DriveFile.from_api(api.get_file(listed.id, FILE_FIELDS), listed.parent_id)
    if first.stability_signature != listed.stability_signature:
        return StabilityResult(False, "metadata changed since it was listed (upload in progress?)", first)
    if wait_seconds > 0:
        sleep(wait_seconds)
    second = DriveFile.from_api(api.get_file(listed.id, FILE_FIELDS), listed.parent_id)
    if second.stability_signature != first.stability_signature:
        return StabilityResult(False, "metadata changed during the %.0f s stability check "
                                      "(size/modifiedTime/checksum/version differ)" % wait_seconds, second)
    return StabilityResult(True, "", second)


# --------------------------------------------------------------------------
# Download + verification + NetCDF validation
# --------------------------------------------------------------------------
class HashingWriter(io.RawIOBase):
    """File wrapper that counts bytes and computes the MD5 while the download streams to disk."""

    def __init__(self, fh: BinaryIO) -> None:
        super().__init__()
        self._fh = fh
        self.md5 = hashlib.md5()
        self.size = 0

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        data = bytes(b)
        self._fh.write(data)
        self.md5.update(data)
        self.size += len(data)
        return len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if offset == 0 and whence == 0:
            self._fh.seek(0)
            self.md5 = hashlib.md5()
            self.size = 0
            return 0
        raise io.UnsupportedOperation("only seek(0) is supported")

    def tell(self) -> int:
        return self.size

    def truncate(self, size: Optional[int] = None) -> int:
        self._fh.truncate(0 if size is None else size)
        return 0 if size is None else size

    def flush(self) -> None:
        self._fh.flush()


def local_download_path(download_dir: Path, f: DriveFile) -> Path:
    suffix = Path(f.name).suffix.lower()
    if not re.match(r"^\.[a-z0-9]{1,8}$", suffix):
        suffix = ".nc"
    return download_dir / ("%s__%s%s" % (f.local_stem(), f.id, suffix))


def download_and_verify(api: DriveApi, f: DriveFile, download_dir: Path, chunk_size: int, *,
                        attempts: int = 3, sleep: Callable[[float], Any] = time.sleep,
                        log: Optional[logging.Logger] = None) -> Path:
    """Stream to ``<name>__<id>.nc.part``, verify size (+ MD5 when Drive provides it), then rename.

    Returns the final path.  Raises DownloadError when the data is incomplete/corrupt after
    all attempts, or DriveError for API problems.  The .part file is always removed on failure.
    """
    download_dir.mkdir(parents=True, exist_ok=True)
    final = local_download_path(download_dir, f)
    part = final.with_name(final.name + ".part")
    last_problem = "unknown"
    for attempt in range(1, attempts + 1):
        try:
            with open(str(part), "w+b") as raw:
                writer = HashingWriter(raw)
                api.download(f.id, writer, chunk_size)  # type: ignore[arg-type]
                writer.flush()
                got_size, got_md5 = writer.size, writer.md5.hexdigest()
            problem = ""
            if f.size is not None and got_size != f.size:
                problem = "incomplete download: got %d bytes, Drive says %d" % (got_size, f.size)
            elif f.md5 and got_md5.lower() != f.md5.lower():
                problem = "checksum mismatch: MD5 %s, Drive says %s" % (got_md5, f.md5)
            if not problem:
                if not f.md5 and log:
                    log.info("Drive provided no md5Checksum for %s; verified by size and NetCDF open only", f.name)
                os.replace(str(part), str(final))
                return final
            last_problem = problem
        except DriveTransientError as exc:
            last_problem = "transient Drive error: %s" % exc
        except OSError as exc:
            last_problem = "local I/O error: %s" % exc
        with contextlib.suppress(OSError):
            part.unlink()
        if log:
            log.warning("download attempt %d/%d for %s failed: %s", attempt, attempts, f.name, last_problem)
        if attempt < attempts:
            sleep(min(30.0, 2.0 ** attempt))
    with contextlib.suppress(OSError):
        part.unlink()
    raise DownloadError(last_problem)


_OPEN_CHECK_CODE = (
    "import sys\n"
    "try:\n"
    "    import xarray as xr\n"
    "    ds = xr.open_dataset(sys.argv[1])\n"
    "    ds.close()\n"
    "except BaseException as exc:\n"
    "    sys.stderr.write('%s: %s' % (type(exc).__name__, exc))\n"
    "    sys.exit(3)\n"
)


def validate_netcdf_inprocess(path: Path) -> Tuple[bool, str]:
    try:
        import xarray as xr
        ds = xr.open_dataset(str(path))
        ds.close()
        return True, ""
    except BaseException as exc:  # noqa: BLE001 - any failure means unreadable
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return False, "%s: %s" % (type(exc).__name__, exc)


def validate_netcdf(path: Path, *, isolated: bool = True, timeout: float = 300.0) -> Tuple[bool, str]:
    """Confirm xarray can open the file.  Default: in a child process, so a native HDF5/netCDF
    crash on a corrupt file cannot take the watcher down."""
    if not isolated:
        return validate_netcdf_inprocess(path)
    res = run_command([sys.executable, "-c", _OPEN_CHECK_CODE, str(path)], cwd=path.parent, timeout=timeout)
    if res.returncode == 0:
        return True, ""
    detail = (res.stderr.strip() or res.stdout.strip() or "exit code %s" % res.returncode)
    if res.timed_out:
        detail = "timed out after %.0f s" % timeout
    return False, detail.strip().splitlines()[-1][:500] if detail.strip() else "unreadable"


# --------------------------------------------------------------------------
# Subprocess runner (never shell=True)
# --------------------------------------------------------------------------
@dataclass
class ProcResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    interrupted: bool = False


def run_command(cmd: Sequence[str], cwd: Path, env: Optional[Mapping[str, str]] = None,
                timeout: Optional[float] = None, stop_event: Optional[threading.Event] = None) -> ProcResult:
    try:
        proc = subprocess.Popen([str(c) for c in cmd], cwd=str(cwd), env=dict(env) if env is not None else None,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                shell=False)
    except OSError as exc:
        return ProcResult(-1, "", "cannot start %s: %s" % (cmd[0], exc))
    deadline = time.monotonic() + timeout if timeout else None
    timed_out = interrupted = False
    while True:
        try:
            out, err = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if stop_event is not None and stop_event.is_set():
                interrupted = True
            elif deadline is not None and time.monotonic() > deadline:
                timed_out = True
            else:
                continue
            proc.terminate()
            try:
                out, err = proc.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
            break
    return ProcResult(proc.returncode, (out or b"").decode("utf-8", "replace"),
                      (err or b"").decode("utf-8", "replace"), timed_out, interrupted)


def builder_environment() -> Dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"            # the builder prints non-ASCII characters (e.g. an arrow);
    env["PYTHONIOENCODING"] = "utf-8"  # a Windows cp1252 pipe would otherwise raise UnicodeEncodeError
    return env


def build_builder_command(cfg: Config, nc_path: Path, html_path: Path, assets_dir: Path) -> List[str]:
    return [cfg.builder_python(), str(cfg.builder_script),
            "--nc", str(nc_path), "--out", str(html_path),
            "--assets-dir", str(assets_dir), "--cache", str(cfg.cache_dir),
            *cfg.builder_args]


def verify_staged_output(run_dir: Path, inline: bool) -> Optional[str]:
    """Return None when the staged explorer is complete, else a description of what is missing."""
    html = run_dir / HTML_NAME
    assets = run_dir / ASSETS_NAME
    if not html.is_file() or html.stat().st_size == 0:
        return "HTML missing or empty: %s" % html
    if not assets.is_dir():
        return "assets directory missing: %s" % assets
    gifs = list((assets / "gif").glob("*.gif")) if (assets / "gif").is_dir() else []
    if not gifs:
        return "no GIF files in %s" % (assets / "gif")
    if not inline:
        frames = list((assets / "frames").glob("*.png")) if (assets / "frames").is_dir() else []
        if not frames:
            return "no PNG frames in %s" % (assets / "frames")
    return None


# --------------------------------------------------------------------------
# Publishing (backup-and-rename with rollback), latest, retention
# --------------------------------------------------------------------------
def _rename_retry(rename: Callable[[str, str], Any], src: Path, dst: Path, sleep: Callable[[float], Any],
                  tries: int = 4) -> None:
    """os.rename with a few retries: on Windows a folder open in a browser / scanned by antivirus
    can fail briefly with PermissionError."""
    for i in range(tries):
        try:
            rename(str(src), str(dst))
            return
        except PermissionError:
            if i == tries - 1:
                raise
            sleep(0.5 * (i + 1))


def publish_directory(staging: Path, final: Path, backup_root: Path, *,
                      rename: Callable[[str, str], Any] = os.rename,
                      sleep: Callable[[float], Any] = time.sleep,
                      log: Optional[logging.Logger] = None) -> None:
    """Replace ``final`` by ``staging`` safely on Windows and Linux.

    1. final -> backup_root/<name>.<token>   (the old valid explorer is kept)
    2. staging -> final
    3. delete the backup
    If step 2 fails the backup is renamed back, so the previous valid explorer survives.
    ``staging`` and ``final`` must be on the same filesystem.
    """
    backup_root.mkdir(parents=True, exist_ok=True)
    final.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(str(final)):
        try:
            _rename_retry(rename, staging, final, sleep)
        except OSError as exc:
            raise PublishError("could not move %s to %s: %s" % (staging, final, exc))
        return
    backup = backup_root / ("%s.%s" % (final.name, uuid.uuid4().hex[:8]))
    try:
        _rename_retry(rename, final, backup, sleep)
    except OSError as exc:
        raise PublishError("could not move the existing output aside (is it open in another program?): %s" % exc)
    try:
        _rename_retry(rename, staging, final, sleep)
    except Exception as exc:
        try:
            if os.path.lexists(str(final)):
                remove_path(final)
            _rename_retry(rename, backup, final, sleep)
        except Exception as exc2:
            if log:
                log.critical("ROLLBACK FAILED: previous output is preserved at %s (%s)", backup, exc2)
            raise PublishError("publish failed (%s) and rollback failed; previous output kept at %s" % (exc, backup))
        raise PublishError("publish failed, previous output restored: %s" % exc)
    try:
        remove_path(backup)
    except OSError as exc:
        if log:
            log.warning("could not delete old backup %s (%s); it will be cleaned at the next start", backup, exc)


def resolve_latest_mode(mode: str) -> str:
    if mode == "auto":
        return "copy" if os.name == "nt" else "symlink"
    return mode


def publish_latest(run_dir: Path, latest: Path, staging_root: Path, backup_root: Path, mode: str, *,
                   rename: Callable[[str, str], Any] = os.rename,
                   sleep: Callable[[float], Any] = time.sleep,
                   log: Optional[logging.Logger] = None) -> str:
    """Make ``output/latest`` show the newest explorer without ever exposing partial output.
    Returns the mode actually used ('symlink' or 'copy')."""
    mode = resolve_latest_mode(mode)
    staging_root.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:8]
    if mode == "symlink":
        link = staging_root / ("latest-link-" + token)
        try:
            os.symlink(os.path.relpath(str(run_dir), str(latest.parent)), str(link), target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError) as exc:
            if log:
                log.warning("symlink not possible (%s); falling back to a copy for 'latest'", exc)
            mode = "copy"
        else:
            try:
                if os.path.islink(str(latest)) or not os.path.lexists(str(latest)):
                    os.replace(str(link), str(latest))  # atomic on POSIX
                else:
                    publish_directory(link, latest, backup_root, rename=rename, sleep=sleep, log=log)
            finally:
                if os.path.lexists(str(link)):
                    with contextlib.suppress(OSError):
                        link.unlink()
            return "symlink"
    tmp = staging_root / ("latest-copy-" + token)
    try:
        shutil.copytree(str(run_dir), str(tmp), symlinks=False)
        publish_directory(tmp, latest, backup_root, rename=rename, sleep=sleep, log=log)
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                remove_path(tmp)
    return "copy"


def select_for_retention(records: Sequence[Tuple[str, str]], keep: int, protected: Iterable[str] = ()) -> List[str]:
    """records: (dir_name, last_success_iso).  Returns the names to delete (oldest beyond ``keep``)."""
    ordered = sorted(records, key=lambda r: (r[1], r[0]), reverse=True)
    protect = set(protected) | {n for n, _ in ordered[:keep]}
    return [n for n, _ in ordered[keep:] if n not in protect]


def recover_interrupted_publishes(output_dir: Path, log: logging.Logger) -> None:
    """Called at start-up while holding the lock (so nothing is in use): restore a backup whose
    final directory is missing (crash between the two renames), delete the rest."""
    backup_root = output_dir / BACKUP_DIRNAME
    if backup_root.is_dir():
        for b in sorted(backup_root.iterdir()):
            orig = b.name.rsplit(".", 1)[0]
            target = output_dir / orig
            try:
                if not os.path.lexists(str(target)) and orig not in RESERVED_OUTPUT_NAMES | {""}:
                    os.rename(str(b), str(target))
                    log.warning("restored %s from an interrupted publish", orig)
                elif not os.path.lexists(str(target)) and orig == LATEST_NAME:
                    os.rename(str(b), str(target))
                else:
                    remove_path(b)
            except OSError as exc:
                log.warning("could not clean backup %s: %s", b, exc)
    staging = output_dir / STAGING_DIRNAME
    if staging.is_dir():
        for s in staging.iterdir():
            with contextlib.suppress(OSError):
                remove_path(s)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
class StateStore:
    """state.json keyed by Drive file ID.  Atomic writes; corrupt files are set aside."""

    def __init__(self, path: Path, log: logging.Logger, readonly: bool = False) -> None:
        self.path = path
        self.log = log
        self.readonly = readonly
        self.files: Dict[str, Dict[str, Any]] = {}

    def load(self) -> None:
        self.files = {}
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            files = data["files"]
            if not isinstance(files, dict):
                raise ValueError("'files' is not an object")
            self.files = files
        except (ValueError, KeyError, OSError) as exc:
            if self.readonly:
                self.log.warning("state file %s is unreadable (%s); treating everything as new", self.path, exc)
                return
            broken = self.path.with_name(self.path.name + ".corrupt-" + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
            with contextlib.suppress(OSError):
                os.replace(str(self.path), str(broken))
            self.log.warning("state file was corrupt (%s); moved to %s and starting fresh", exc, broken.name)

    def save(self) -> None:
        if self.readonly:
            return
        payload = {"version": STATE_VERSION, "updated": iso(utc_now()), "files": self.files}
        atomic_write_text(self.path, json.dumps(payload, indent=2, sort_keys=True))

    def get(self, file_id: str) -> Optional[Dict[str, Any]]:
        return self.files.get(file_id)

    def put(self, file_id: str, entry: Dict[str, Any]) -> None:
        self.files[file_id] = entry
        self.save()


def classify_file(f: DriveFile, entry: Optional[Dict[str, Any]]) -> str:
    """new | modified | retry | failed | unchanged"""
    if entry is None:
        return "new"
    if entry.get("fingerprint") != f.fingerprint:
        return "modified"
    status = entry.get("status")
    if status == "success":
        return "unchanged"
    if status == "failed":
        return "failed"
    return "retry"


def choose_output_name(f: DriveFile, listing_files: Sequence[DriveFile], state_files: Mapping[str, Mapping[str, Any]]) -> str:
    """Deterministic output directory name.  Reuses the recorded one; otherwise '<stem>' or,
    when another Drive file has the same name (or the stem is taken), '<stem>__<driveFileId>'."""
    existing = state_files.get(f.id)
    if existing and existing.get("output_dir"):
        return str(existing["output_dir"])
    stem = f.local_stem()
    claimed = {e.get("output_dir") for fid, e in state_files.items() if fid != f.id and e.get("output_dir")}
    duplicates = sum(1 for o in listing_files if o.local_stem() == stem) > 1
    if duplicates or stem in claimed or stem.lower() in RESERVED_OUTPUT_NAMES or any(
            str(c).lower() == stem.lower() for c in claimed):
        return "%s__%s" % (stem, f.id)
    return stem


# --------------------------------------------------------------------------
# Single-instance lock (msvcrt on Windows, fcntl on Linux/macOS)
# --------------------------------------------------------------------------
class InstanceLock:
    """OS-level exclusive lock on a file.  Released automatically if the process dies, so a stale
    lock file never blocks the next run; the file itself is never deleted."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh: Optional[BinaryIO] = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        fh = os.fdopen(fd, "r+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined]
        except OSError:
            fh.close()
            return False
        self._fh = fh
        with contextlib.suppress(OSError):  # informational only: lock byte 0, text after it
            fh.seek(0)
            fh.write(b"L" + ("pid=%d\n" % os.getpid()).encode("ascii"))
            fh.truncate()
            fh.flush()
        return True

    def holder_info(self) -> str:
        try:
            data = self.path.read_bytes()[1:].decode("ascii", "replace").strip()
            return data or "unknown"
        except OSError:
            return "unknown"

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        with contextlib.suppress(OSError):
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)  # type: ignore[attr-defined]
        with contextlib.suppress(OSError):
            fh.close()

    def __enter__(self) -> "InstanceLock":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


# --------------------------------------------------------------------------
# The watcher
# --------------------------------------------------------------------------
@dataclass
class CycleStats:
    examined: int = 0
    matching: int = 0
    new: int = 0
    modified: int = 0
    retry: int = 0
    unchanged: int = 0
    downloaded: int = 0
    processed: int = 0
    skipped: int = 0
    failed: int = 0
    api_errors: int = 0
    interrupted: bool = False
    duration: float = 0.0

    def summary_line(self) -> str:
        return ("CYCLE SUMMARY examined=%d matching=%d new=%d modified=%d retry=%d unchanged=%d downloaded=%d "
                "processed=%d skipped=%d failed=%d api_errors=%d duration=%.1fs"
                % (self.examined, self.matching, self.new, self.modified, self.retry, self.unchanged,
                   self.downloaded, self.processed, self.skipped, self.failed, self.api_errors, self.duration))

    def exit_code(self) -> int:
        if self.api_errors:
            return EXIT_DRIVE
        if self.failed or self.interrupted:
            return EXIT_FAILED
        return EXIT_OK


@dataclass
class Candidate:
    file: DriveFile
    kind: str  # new | modified | retry | forced
    verdict: str = ""


@dataclass
class CycleResult:
    stats: CycleStats
    candidates: List[Candidate] = field(default_factory=list)
    outcomes: Dict[str, str] = field(default_factory=dict)  # file_id -> outcome code


class Watcher:
    """One polling cycle: discover -> classify -> (dry-run report | process eligible files)."""

    def __init__(self, cfg: Config, api: DriveApi, log: logging.Logger, *,
                 dry_run: bool = False,
                 clock: Callable[[], dt.datetime] = utc_now,
                 sleep: Optional[Callable[[float], Any]] = None,
                 validator: Callable[[Path], Tuple[bool, str]] = validate_netcdf,
                 runner: Callable[..., ProcResult] = run_command,
                 stop_event: Optional[threading.Event] = None) -> None:
        self.cfg = cfg
        self.api = api
        self.log = log
        self.dry_run = dry_run
        self.clock = clock
        self.stop = stop_event or threading.Event()
        self.sleep = sleep or (lambda s: self.stop.wait(s))
        self.validator = validator
        self.runner = runner
        self.state = StateStore(cfg.state_file, log, readonly=dry_run)
        self.stats = CycleStats()
        self.listing: List[DriveFile] = []

    # -- helpers ----------------------------------------------------------
    def _note(self, f: DriveFile, flog: FileLog, level: int, msg: str, *args: Any) -> None:
        text = msg % args if args else msg
        self.log.log(level, "[%s] %s", f.name, text)
        flog.write("%s %s" % (logging.getLevelName(level), text))

    def _entry_for(self, f: DriveFile, existing: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        same = existing is not None and existing.get("fingerprint") == f.fingerprint
        entry: Dict[str, Any] = dict(existing or {})
        if not same:  # a changed fingerprint resets the failure state
            entry.update(build_failures=0, validation_failures=0, status="pending", last_error=None)
        entry.update(
            file_id=f.id, name=f.name, parent_id=f.parent_id, size=f.size, modified_time=f.modified_time,
            created_time=f.created_time, md5=f.md5, drive_version=f.version, head_revision_id=f.head_revision_id,
            fingerprint=f.fingerprint, last_attempt_time=iso(self.clock()), missing_from_drive=False)
        entry.setdefault("build_failures", 0)
        entry.setdefault("validation_failures", 0)
        entry.setdefault("output_dir", None)
        entry.setdefault("last_success_time", None)
        return entry

    def _record_failure(self, f: DriveFile, kind: str, message: str) -> str:
        """kind: 'build' (builder/publish) or 'validation'.  Returns 'retrying' or 'failed'."""
        entry = self._entry_for(f, self.state.get(f.id))
        key = "build_failures" if kind == "build" else "validation_failures"
        entry[key] = int(entry.get(key, 0)) + 1
        entry["last_error"] = "%s: %s" % (kind, message[:500])
        limit = self.cfg.max_attempts
        entry["status"] = "failed" if entry[key] >= limit else "retrying"
        self.state.put(f.id, entry)
        return entry["status"]

    def _record_success(self, f: DriveFile, output_name: str) -> None:
        entry = self._entry_for(f, self.state.get(f.id))
        entry.update(status="success", build_failures=0, validation_failures=0, last_error=None,
                     last_success_time=iso(self.clock()), output_dir=output_name, output_pruned=False)
        self.state.put(f.id, entry)

    # -- cycle ------------------------------------------------------------
    def run_cycle(self, once_file: Optional[str] = None) -> CycleResult:
        t0 = time.monotonic()
        stats = self.stats = CycleStats()
        result = CycleResult(stats)
        self.state.load()
        if not self.dry_run:
            recover_interrupted_publishes(self.cfg.output_dir, self.log)
            self._clean_partial_downloads()
        check_folder(self.api, self.cfg)
        disc = discover_files(self.api, self.cfg)
        self.listing = disc.files
        stats.examined, stats.matching = disc.examined, len(disc.files)
        self.log.info("Drive folder %s: examined %d item(s) in %d folder(s), %d match %r",
                      self.cfg.drive_folder_id, disc.examined, disc.folders_visited, len(disc.files),
                      self.cfg.file_glob)
        self._mark_missing(disc)

        candidates: List[Candidate] = []
        if once_file:
            target = next((f for f in disc.files + disc.non_matching if f.id == once_file), None)
            if target is None:
                raise ConfigError("--once-file %s was not found in the configured folder (recursive=%s, "
                                  "file_glob=%s). Check the ID, the folder and the sharing."
                                  % (once_file, self.cfg.recursive, self.cfg.file_glob))
            kind = classify_file(target, self.state.get(target.id))
            stats.new += kind == "new"
            stats.modified += kind == "modified"
            candidates.append(Candidate(target, "forced"))
            stats.matching = max(stats.matching, 1)
        else:
            for f in disc.files:
                kind = classify_file(f, self.state.get(f.id))
                if kind == "new":
                    stats.new += 1
                elif kind == "modified":
                    stats.modified += 1
                elif kind == "retry":
                    stats.retry += 1
                elif kind == "unchanged":
                    stats.unchanged += 1
                    continue
                elif kind == "failed":
                    stats.skipped += 1
                    self.log.info("[%s] skipped: previous attempts failed %d time(s) and the retry limit is "
                                  "reached (status=failed); it is retried only if the file changes or with "
                                  "--once-file %s", f.name, self.cfg.max_attempts, f.id)
                    continue
                candidates.append(Candidate(f, kind))
        # oldest Drive modification first
        candidates.sort(key=lambda c: (c.file.modified_dt(), c.file.id))
        result.candidates = candidates

        if self.dry_run:
            now = self.clock()
            for c in candidates:
                age = file_age_minutes(c.file, now)
                c.verdict = ("WOULD DOWNLOAD AND PROCESS" if age >= self.cfg.min_file_age_minutes else
                             "WOULD SKIP for now (only %.1f min old, min_file_age_minutes=%g)"
                             % (age, self.cfg.min_file_age_minutes))
        else:
            for c in candidates:
                if self.stop.is_set():
                    stats.interrupted = True
                    self.log.warning("stop requested; remaining files left for the next cycle")
                    break
                try:
                    result.outcomes[c.file.id] = self._process(c, disc.files)
                except DriveAuthError:
                    stats.duration = time.monotonic() - t0
                    self.log.info(stats.summary_line())
                    raise
            self._apply_retention()
        stats.duration = time.monotonic() - t0
        self.log.info(stats.summary_line())
        return result

    def _clean_partial_downloads(self) -> None:
        if self.cfg.download_dir.is_dir():
            for p in self.cfg.download_dir.glob("*.part"):
                with contextlib.suppress(OSError):
                    p.unlink()

    def _mark_missing(self, disc: Discovery) -> None:
        """Files recorded in state but absent from a complete listing (deleted, trashed, moved out).
        Their state and outputs are kept; they are only flagged."""
        if self.dry_run:
            return
        present = {f.id for f in disc.files} | {f.id for f in disc.non_matching}
        changed = False
        for fid, entry in self.state.files.items():
            if fid not in present and not entry.get("missing_from_drive"):
                entry["missing_from_drive"] = True
                entry["missing_since"] = iso(self.clock())
                self.log.warning("[%s] no longer in the Drive folder (deleted, trashed or moved?); keeping its "
                                 "state and published output", entry.get("name", fid))
                changed = True
            elif fid in present and entry.get("missing_from_drive"):
                entry["missing_from_drive"] = False
                changed = True
        if changed:
            self.state.save()

    # -- per file ---------------------------------------------------------
    def _process(self, c: Candidate, listing: Sequence[DriveFile]) -> str:
        f, stats, cfg = c.file, self.stats, self.cfg
        flog = FileLog(cfg.log_dir, f.name, f.id)
        self._note(f, flog, logging.INFO, "candidate (%s) id=%s size=%s modified=%s", c.kind, f.id, f.size,
                   f.modified_time)
        if c.kind == "forced":
            existing = self.state.get(f.id)
            if existing:
                existing.update(build_failures=0, validation_failures=0)
                if existing.get("status") == "failed":
                    existing["status"] = "retrying"

        # 1. age (remote Drive modification time)
        age = file_age_minutes(f, self.clock())
        if age < cfg.min_file_age_minutes:
            stats.skipped += 1
            self._note(f, flog, logging.INFO, "skipped: modified only %.1f min ago (min_file_age_minutes=%g); "
                       "it may still be uploading. Will retry next cycle.", age, cfg.min_file_age_minutes)
            return "too_young"

        # 2. stability
        try:
            stab = check_stability(self.api, f, cfg.stable_check_seconds, self.sleep)
        except DriveAuthError:
            raise
        except DriveNotFoundError:
            stats.skipped += 1
            self._note(f, flog, logging.WARNING, "skipped: the file disappeared from Drive")
            return "gone"
        except DriveError as exc:
            stats.api_errors += 1
            self._note(f, flog, logging.ERROR, "skipped: Drive API error during the stability check: %s", exc)
            return "api_error"
        if not stab.stable:
            stats.skipped += 1
            self._note(f, flog, logging.INFO, "skipped: %s. Will retry next cycle.", stab.reason)
            return "unstable"
        f = stab.meta or f
        if self.stop.is_set():
            stats.interrupted = True
            return "interrupted"

        # 3. download + integrity
        dl_path: Optional[Path] = None
        try:
            dl_path = download_and_verify(self.api, f, cfg.download_dir, cfg.download_chunk_mb * 1024 * 1024,
                                          sleep=self.sleep, log=self.log)
        except DriveAuthError:
            raise
        except DriveNotFoundError:
            stats.skipped += 1
            self._note(f, flog, logging.WARNING, "skipped: the file disappeared from Drive during download")
            return "gone"
        except DriveError as exc:
            stats.api_errors += 1
            self._note(f, flog, logging.ERROR, "download failed (Drive API): %s. Not counted as a builder failure; "
                       "will retry next cycle.", exc)
            return "api_error"
        except DownloadError as exc:
            stats.skipped += 1
            self._note(f, flog, logging.WARNING, "download failed verification: %s. Will retry next cycle.", exc)
            return "download_failed"
        stats.downloaded += 1
        self._note(f, flog, logging.INFO, "downloaded and verified (%s bytes) -> %s", f.size, dl_path.name)
        try:
            return self._after_download(c, f, dl_path, flog, listing)
        finally:
            if dl_path is not None and not cfg.keep_downloads:
                with contextlib.suppress(OSError):
                    dl_path.unlink()

    def _after_download(self, c: Candidate, f: DriveFile, dl_path: Path, flog: FileLog,
                        listing: Sequence[DriveFile]) -> str:
        stats, cfg = self.stats, self.cfg
        # 4. re-check the remote metadata: did the file change while we downloaded?
        try:
            after = DriveFile.from_api(self.api.get_file(f.id, FILE_FIELDS), f.parent_id)
            if after.stability_signature != f.stability_signature:
                stats.skipped += 1
                self._note(f, flog, logging.INFO, "skipped: the file changed on Drive while it was being "
                           "downloaded. Will retry next cycle.")
                return "unstable"
        except DriveAuthError:
            raise
        except DriveError as exc:
            self._note(f, flog, logging.WARNING, "post-download metadata re-check failed (%s); continuing", exc)

        # 5. xarray validation
        ok, detail = self.validator(dl_path)
        if not ok:
            msg = ("rejected: %s is not a readable NetCDF file (xarray could not open it): %s. "
                   "The builder was NOT started." % (f.name, detail))
            status = self._record_failure(f, "validation", detail)
            if status == "failed":
                stats.failed += 1
                self._note(f, flog, logging.ERROR, "%s Retry limit reached; marked failed until the file "
                           "changes.", msg)
                return "invalid_failed"
            stats.skipped += 1
            self._note(f, flog, logging.WARNING, "%s Validation will be retried on a later cycle.", msg)
            return "invalid"
        self._note(f, flog, logging.INFO, "NetCDF validation passed")
        if self.stop.is_set():
            stats.interrupted = True
            return "interrupted"

        # 6. build in a staging directory on the same filesystem as the output
        out_name = choose_output_name(f, listing, self.state.files)
        staging_root = cfg.output_dir / STAGING_DIRNAME
        run_dir = staging_root / ("%s-%s" % (out_name, uuid.uuid4().hex[:8]))
        html = run_dir / HTML_NAME
        assets = run_dir / ASSETS_NAME
        try:
            run_dir.mkdir(parents=True, exist_ok=True)
            cfg.cache_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_builder_command(cfg, dl_path, html, assets)
            flog.write("BUILDER COMMAND: " + " ".join('"%s"' % a if " " in a else a for a in cmd))
            timeout = cfg.builder_timeout_minutes * 60 if cfg.builder_timeout_minutes else None
            res = self.runner(cmd, cwd=cfg.base_dir, env=builder_environment(), timeout=timeout,
                              stop_event=self.stop)
            flog.write("BUILDER EXIT CODE: %s%s" % (res.returncode, " (timed out)" if res.timed_out else ""))
            flog.write("--- builder stdout ---\n" + (res.stdout or "(empty)"))
            flog.write("--- builder stderr ---\n" + (res.stderr or "(empty)"))
            if res.interrupted:
                stats.interrupted = True
                self._note(f, flog, logging.WARNING, "builder stopped because the watcher is shutting down; "
                           "not counted as a failure")
                return "interrupted"
            problem: Optional[str] = None
            if res.timed_out:
                problem = "builder timed out after %g minutes" % cfg.builder_timeout_minutes  # type: ignore[arg-type]
            elif res.returncode != 0:
                tail = (res.stderr.strip() or res.stdout.strip()).splitlines()[-1:] or [""]
                problem = "builder exit code %s: %s" % (res.returncode, tail[0][:300])
            else:
                problem = verify_staged_output(run_dir, self._inline())
            if problem:
                return self._build_failed(f, flog, problem)

            # 7. publish atomically
            final = cfg.output_dir / out_name
            try:
                publish_directory(run_dir, final, cfg.output_dir / BACKUP_DIRNAME, sleep=self.sleep, log=self.log)
            except PublishError as exc:
                return self._build_failed(f, flog, "publish failed: %s" % exc)
        finally:
            with contextlib.suppress(OSError):
                if run_dir.exists():
                    remove_path(run_dir)
        self._record_success(f, out_name)
        stats.processed += 1
        self._note(f, flog, logging.INFO, "SUCCESS: published %s", final / HTML_NAME)

        latest_dir = cfg.output_dir / LATEST_NAME
        if cfg.publish_latest:
            try:
                mode = publish_latest(final, latest_dir, staging_root, cfg.output_dir / BACKUP_DIRNAME,
                                      cfg.latest_mode, sleep=self.sleep, log=self.log)
                self._note(f, flog, logging.INFO, "output/latest updated (%s)", mode)
            except (PublishError, OSError) as exc:
                self._note(f, flog, logging.ERROR, "could not update output/latest: %s (the explorer itself was "
                           "published)", exc)
        self._apply_retention(protected={out_name})
        self._post_command(f, flog, dl_path, final, latest_dir)
        return "processed"

    def _inline(self) -> bool:
        try:
            flags = validate_builder_args(self.cfg.builder_args, discover_builder_flags(self.cfg.builder_script))
        except ConfigError:
            return False
        return "--inline" in flags

    def _build_failed(self, f: DriveFile, flog: FileLog, problem: str) -> str:
        status = self._record_failure(f, "build", problem)
        entry = self.state.get(f.id) or {}
        n = entry.get("build_failures", 0)
        self.stats.failed += 1
        if status == "failed":
            self._note(f, flog, logging.ERROR, "FAILED: %s (failure %d of %d). Retry limit reached; status=failed "
                       "until the file changes.", problem, n, self.cfg.max_attempts)
            return "failed"
        self._note(f, flog, logging.ERROR, "FAILED: %s (failure %d of %d). Will retry on a later cycle.", problem, n,
                   self.cfg.max_attempts)
        return "build_failed"

    def _post_command(self, f: DriveFile, flog: FileLog, nc: Path, final: Path, latest: Path) -> None:
        if not self.cfg.post_command:
            return
        values = {"netcdf_path": str(nc), "html_path": str(final / HTML_NAME), "assets_dir": str(final / ASSETS_NAME),
                  "output_dir": str(final), "latest_dir": str(latest), "file_id": f.id, "file_name": f.name}
        try:
            cmd = [part.format(**values) for part in self.cfg.post_command]
        except (KeyError, IndexError, ValueError) as exc:
            self._note(f, flog, logging.ERROR, "post_command has a bad placeholder: %s", exc)
            return
        res = self.runner(cmd, cwd=self.cfg.base_dir, env=None,
                          timeout=self.cfg.post_command_timeout_minutes * 60, stop_event=self.stop)
        flog.write("POST COMMAND: %s -> exit %s\n%s\n%s" % (cmd, res.returncode, res.stdout, res.stderr))
        entry = self.state.get(f.id)
        if res.returncode in self.cfg.post_command_ok_codes and not res.timed_out:
            self._note(f, flog, logging.INFO, "post_command finished (exit code %s)", res.returncode)
            code_text = "ok"
        else:
            self._note(f, flog, logging.WARNING, "post_command failed (exit code %s%s); the local explorer was "
                       "kept and the file stays 'success'", res.returncode, ", timed out" if res.timed_out else "")
            code_text = "failed (exit %s)" % res.returncode
        if entry is not None:
            entry["post_command"] = code_text
            self.state.put(f.id, entry)

    # -- retention --------------------------------------------------------
    def _apply_retention(self, protected: Iterable[str] = ()) -> List[str]:
        records: List[Tuple[str, str]] = []
        owner: Dict[str, str] = {}
        for fid, e in self.state.files.items():
            name, when = e.get("output_dir"), e.get("last_success_time")
            if name and when and (self.cfg.output_dir / name).is_dir():
                records.append((name, when))
                owner[name] = fid
        doomed = select_for_retention(records, self.cfg.keep_last_n_runs, set(protected))
        deleted: List[str] = []
        for name in doomed:
            target = self.cfg.output_dir / name
            if name in RESERVED_OUTPUT_NAMES or target.parent != self.cfg.output_dir:
                continue
            try:
                remove_path(target)
            except OSError as exc:
                self.log.warning("retention: could not delete %s: %s", target, exc)
                continue
            deleted.append(name)
            entry = self.state.files[owner[name]]
            entry["output_dir"] = None
            entry["output_pruned"] = True
            self.log.info("retention: removed old output %s", name)
        if deleted:
            self.state.save()
        return deleted


# --------------------------------------------------------------------------
# Running: one cycle with lock, loop mode, jitter
# --------------------------------------------------------------------------
def run_once(cfg: Config, api_factory: Callable[[], DriveApi], log: logging.Logger, *, once_file: Optional[str] = None,
             dry_run: bool = False, jitter_minutes: Optional[float] = None,
             stop_event: Optional[threading.Event] = None, rng: Optional[random.Random] = None,
             **watcher_kwargs: Any) -> int:
    """One cycle under the OS lock.  Returns the process exit code."""
    stop = stop_event or threading.Event()
    jitter = cfg.jitter_minutes if jitter_minutes is None else jitter_minutes
    if jitter and jitter > 0 and not dry_run:
        delay = (rng or random.Random()).uniform(0, jitter * 60)
        log.info("jitter: waiting %.0f s before polling", delay)
        if stop.wait(delay):
            log.info("stop requested during jitter wait")
            return EXIT_OK
    lock = InstanceLock(cfg.lock_file)
    if not dry_run:
        if not lock.acquire():
            log.warning("another watcher instance holds the lock (%s, %s); exiting immediately without "
                        "doing anything", cfg.lock_file, lock.holder_info())
            return EXIT_OK
    try:
        watcher = Watcher(cfg, api_factory(), log, dry_run=dry_run, stop_event=stop, **watcher_kwargs)
        result = watcher.run_cycle(once_file=once_file)
        if dry_run:
            print(format_dry_run(result))
        return result.stats.exit_code()
    except ConfigError as exc:
        log.error("configuration/setup error: %s", exc)
        return EXIT_CONFIG
    except DriveAuthError as exc:
        log.error("GOOGLE DRIVE AUTHENTICATION/PERMISSION ERROR: %s. No file was marked as processed and no "
                  "builder failure was recorded.", exc)
        return EXIT_DRIVE
    except DriveError as exc:
        log.error("GOOGLE DRIVE API ERROR: %s. No file was marked as processed and no builder failure was "
                  "recorded.", exc)
        return EXIT_DRIVE
    finally:
        if not dry_run:
            lock.release()


def run_loop(cfg: Config, api_factory: Callable[[], DriveApi], log: logging.Logger, *,
             jitter_minutes: Optional[float] = None, stop_event: Optional[threading.Event] = None,
             max_cycles: Optional[int] = None, rng: Optional[random.Random] = None, **kw: Any) -> int:
    stop = stop_event or threading.Event()
    interval = cfg.check_interval_hours * 3600
    cycles = 0
    worst = EXIT_OK
    log.info("loop mode: polling every %g h (Ctrl+C or SIGTERM to stop)", cfg.check_interval_hours)
    while not stop.is_set():
        code = run_once(cfg, api_factory, log, jitter_minutes=jitter_minutes, stop_event=stop, rng=rng, **kw)
        worst = code if code else worst
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        if stop.wait(interval):
            break
    log.info("loop stopped cleanly")
    return worst if not stop.is_set() or worst else EXIT_OK


def format_dry_run(result: CycleResult) -> str:
    s = result.stats
    lines = ["DRY RUN (nothing downloaded, no builder run, state unchanged)",
             "  Drive items examined: %d, matching NetCDF files: %d, unchanged: %d" % (s.examined, s.matching, s.unchanged)]
    if not result.candidates:
        lines.append("  No new or changed files to process.")
    for c in result.candidates:
        f = c.file
        lines.append("  [%s] %s  id=%s  size=%s  modified=%s -> %s"
                     % (c.kind.upper(), f.name, f.id, f.size, f.modified_time, c.verdict))
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Offline self-test (no Google Drive, no credentials, no internet)
# --------------------------------------------------------------------------
_SELFTEST_BUILDER = '''\
import argparse, pathlib, sys
ap = argparse.ArgumentParser()
for flag in ("--nc", "--out", "--assets-dir", "--cache"):
    ap.add_argument(flag)
a = ap.parse_args()
# tripwire: the self-test expects this builder to NEVER be started
pathlib.Path(__file__).with_name("BUILDER_WAS_LAUNCHED.txt").write_text("launched", encoding="utf-8")
sys.exit(0)
'''


class _SelfTestDrive(DriveApi):
    """Minimal in-memory Drive for the self-test: one folder holding one empty .nc file."""

    def __init__(self, folder_id: str, meta: Dict[str, Any], content: bytes) -> None:
        self.folder_id, self.meta, self.content = folder_id, meta, content
        self.calls: List[str] = []

    def list_page(self, params: Dict[str, Any]) -> Dict[str, Any]:
        self.calls.append("list")
        return {"files": [self.meta] if ("'%s' in parents" % self.folder_id) in params["q"] else []}

    def get_file(self, file_id: str, fields: str) -> Dict[str, Any]:
        self.calls.append("get")
        if file_id == self.folder_id:
            return {"id": file_id, "name": "SelfTest", "mimeType": FOLDER_MIME}
        return dict(self.meta)

    def download(self, file_id: str, fh: BinaryIO, chunk_size: int) -> None:
        self.calls.append("download")
        fh.write(self.content)


def _tree_snapshot(path: Path) -> Any:
    if not path.exists():
        return None
    out = []
    for p in sorted(path.rglob("*")) if path.is_dir() else [path]:
        st = p.stat()
        out.append((str(p), st.st_size, st.st_mtime_ns))
    return out


def run_self_test(out: Callable[[str], Any] = print) -> int:
    """Offline end-to-end check using a mock Drive client and a temporary project directory."""
    results: List[Tuple[bool, str]] = []

    def check(ok: bool, text: str) -> None:
        results.append((bool(ok), text))
        out("  [%s] %s" % ("PASS" if ok else "FAIL", text))

    out("wrf_drive_watcher self-test (offline; no Google Drive, credentials or internet used)")
    prod = {n: _tree_snapshot(PROJECT_DIR / n) for n in ("state.json", "output", "cache")}
    with tempfile.TemporaryDirectory(prefix="wrf_drive_selftest_") as tmpname:
        tmp = Path(tmpname)
        out("  temporary project directory: %s" % tmp)
        (tmp / "builder_stub.py").write_text(_SELFTEST_BUILDER, encoding="utf-8")
        folder_id = "SelfTestFolder0001"
        raw = {"builder_script": "builder_stub.py", "drive_folder_id": folder_id, "min_file_age_minutes": 0,
               "stable_check_seconds": 0, "max_retries": 3}
        try:
            cfg = config_from_dict(raw, tmp)
        except ConfigError as exc:
            check(False, "self-test configuration: %s" % exc)
            return 1
        check(True, "temporary configuration validated (paths resolved inside the temporary directory)")
        meta = {"id": "FAKEFILEID0001", "name": "wrf_20261203T06Z.nc", "mimeType": "application/x-netcdf",
                "parents": [folder_id], "size": "0", "modifiedTime": "2026-12-03T06:00:00.000Z",
                "createdTime": "2026-12-03T05:50:00.000Z", "md5Checksum": hashlib.md5(b"").hexdigest(),
                "version": "7", "headRevisionId": "rev1"}
        api = _SelfTestDrive(folder_id, meta, b"")
        log = create_logger(cfg.log_dir, name="wrf_drive_selftest", console=False)
        try:
            clock = lambda: parse_drive_time("2026-12-03T09:00:00Z")  # 3 h after the upload
            watcher = Watcher(cfg, api, log, clock=clock, sleep=lambda s: None)
            result = watcher.run_cycle()
        finally:
            close_logger(log)
        s = result.stats
        check(api.calls.count("list") >= 1 and s.matching == 1,
              "mock Drive client: fake .nc metadata record discovered (matching=%d)" % s.matching)
        check(s.new == 1 and [c.file.id for c in result.candidates] == ["FAKEFILEID0001"],
              "watcher detected the file as NEW by Drive ID")
        check(s.downloaded == 1 and "download" in api.calls,
              "empty .nc downloaded through the mock (size and MD5 matched Drive metadata)")
        check(result.outcomes.get("FAKEFILEID0001") == "invalid" and s.processed == 0,
              "file rejected: xarray cannot open an empty file (outcome=%s)" % result.outcomes.get("FAKEFILEID0001"))
        check(not (tmp / "BUILDER_WAS_LAUNCHED.txt").exists(), "builder was NOT launched (tripwire file absent)")
        main_log = (cfg.log_dir / "watcher.log").read_text(encoding="utf-8") if (cfg.log_dir / "watcher.log").exists() else ""
        check("not a readable NetCDF file" in main_log and "builder was NOT started" in main_log.replace("\n", " "),
              "explanatory message written to logs/watcher.log")
        per_file = list(cfg.log_dir.glob("wrf_20261203T06Z.nc_FAKEFILEID0001.log"))
        check(len(per_file) == 1 and "not a readable NetCDF" in per_file[0].read_text(encoding="utf-8"),
              "per-file log written: %s" % (per_file[0].name if per_file else "MISSING"))
        entry = json.loads(cfg.state_file.read_text(encoding="utf-8"))["files"].get("FAKEFILEID0001", {}) \
            if cfg.state_file.exists() else {}
        check(entry.get("status") == "retrying" and entry.get("validation_failures") == 1,
              "validation failure recorded as retryable (not 'success', not a builder failure)")
        check(not list(cfg.output_dir.glob("*/" + HTML_NAME)), "no output was published")
        after = {n: _tree_snapshot(PROJECT_DIR / n) for n in ("state.json", "output", "cache")}
        check(after == prod, "production state.json, output/ and cache/ were not touched")
        check(str(cfg.state_file).startswith(str(tmp)) and str(cfg.output_dir).startswith(str(tmp))
              and str(cfg.cache_dir).startswith(str(tmp)), "self-test state/output/cache lived only in the temp dir")
    failed = [t for ok, t in results if not ok]
    out("SELF-TEST %s (%d/%d checks passed)" % ("PASSED" if not failed else "FAILED",
                                               len(results) - len(failed), len(results)))
    return EXIT_OK if not failed else EXIT_FAILED


# --------------------------------------------------------------------------
# Test connection
# --------------------------------------------------------------------------
def test_connection(cfg: Config, api: DriveApi, log: logging.Logger, out: Callable[[str], Any] = print) -> int:
    try:
        who = api.get_about().get("user", {})
        if who:
            out("Authenticated as: %s <%s>" % (who.get("displayName", "?"), who.get("emailAddress", "?")))
        meta = check_folder(api, cfg)
        out("Folder OK: %r (id %s)%s" % (meta.get("name"), cfg.drive_folder_id,
                                         ", shared drive %s" % meta["driveId"] if meta.get("driveId") else ""))
        disc = discover_files(api, cfg)
        state = StateStore(cfg.state_file, log, readonly=True)
        state.load()
        out("Discovery: %d item(s) examined in %d folder(s); %d file(s) match %r (recursive=%s)"
            % (disc.examined, disc.folders_visited, len(disc.files), cfg.file_glob, cfg.recursive))
        for f in sorted(disc.files, key=lambda x: x.modified_time)[:50]:
            out("  %-10s %s  id=%s  size=%s  modified=%s" % (classify_file(f, state.get(f.id)).upper(), f.name, f.id,
                                                          f.size, f.modified_time))
        if len(disc.files) > 50:
            out("  ... and %d more" % (len(disc.files) - 50))
        out("Connection test PASSED.")
        return EXIT_OK
    except ConfigError as exc:
        out("Connection test FAILED (configuration): %s" % exc)
        return EXIT_CONFIG
    except DriveError as exc:
        out("Connection test FAILED (Google Drive): %s" % exc)
        return EXIT_DRIVE


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wrf_drive_watcher.py",
        description="Watch a Google Drive folder for WRF NetCDF files and build the Kenya WRF explorer for each.",
        epilog="Exit codes: 0 ok, 1 processing failure, 2 configuration error, 3 Google Drive auth/API error.")
    p.add_argument("--config", default=str(PROJECT_DIR / "config.json"), help="JSON configuration (default: config.json)")
    p.add_argument("--dry-run", action="store_true", help="list the files that would be processed; download nothing")
    p.add_argument("--once-file", metavar="DRIVE_FILE_ID", help="force-process this Drive file ID (checks still apply)")
    p.add_argument("--loop", action="store_true", help="stay running and poll every check_interval_hours")
    p.add_argument("--jitter-minutes", type=float, metavar="N", help="random delay of up to N minutes before polling")
    p.add_argument("--self-test", action="store_true", help="offline self-test (no Drive, no credentials)")
    p.add_argument("--test-connection", action="store_true",
                   help="test authentication + folder access and list what was found (may open a browser the first time)")
    p.add_argument("--authorize", action="store_true", help="only run the interactive OAuth flow and save token.json")
    p.add_argument("--no-browser", action="store_true", help="with --test-connection/--authorize: print the URL instead of opening a browser")
    return p


def main(argv: Optional[Sequence[str]] = None, *,
         api_factory: Optional[Callable[[Config, logging.Logger, bool], DriveApi]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    if args.loop and (args.dry_run or args.once_file or args.test_connection or args.authorize):
        print("error: --loop cannot be combined with --dry-run, --once-file, --test-connection or --authorize",
              file=sys.stderr)
        return EXIT_CONFIG
    if args.jitter_minutes is not None and args.jitter_minutes < 0:
        print("error: --jitter-minutes must be >= 0", file=sys.stderr)
        return EXIT_CONFIG
    try:
        cfg = load_config(Path(args.config))
    except ConfigError as exc:
        print("CONFIGURATION ERROR: %s" % exc, file=sys.stderr)
        return EXIT_CONFIG
    log = create_logger(cfg.log_dir)
    interactive = bool(args.test_connection or args.authorize)

    def make_api() -> DriveApi:
        if api_factory is not None:
            return api_factory(cfg, log, interactive)
        check_credentials_present(cfg)
        return build_drive_api(cfg, interactive=interactive, open_browser=not args.no_browser, log=log)

    stop = threading.Event()

    def _handler(signum: int, _frame: Any) -> None:
        log.warning("received signal %s; shutting down after the current step", signum)
        stop.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(getattr(signal, name), _handler)
    try:
        if args.authorize or args.test_connection:
            try:
                api = make_api()
            except ConfigError as exc:
                print("CONFIGURATION ERROR: %s" % exc, file=sys.stderr)
                return EXIT_CONFIG
            except DriveError as exc:
                print("Connection test FAILED (Google Drive): %s" % exc, file=sys.stderr)
                return EXIT_DRIVE
            if args.authorize:
                print("Authorization saved to %s" % cfg.token_file.name)
                return EXIT_OK
            return test_connection(cfg, api, log)
        if args.loop:
            return run_loop(cfg, make_api, log, jitter_minutes=args.jitter_minutes, stop_event=stop)
        return run_once(cfg, make_api, log, once_file=args.once_file, dry_run=args.dry_run,
                        jitter_minutes=args.jitter_minutes, stop_event=stop)
    finally:
        close_logger(log)


if __name__ == "__main__":
    sys.exit(main())
