#!/bin/sh
# Usage: ./install_linux.sh [HOURS]    HOURS = 3..6 (default 3). Installs systemd USER units; no root needed.
set -eu
H="${1:-3}"
case "$H" in 3|4|5|6) ;; *) echo "HOURS must be 3, 4, 5 or 6" >&2; exit 2;; esac
SRC="$(cd "$(dirname "$0")" && pwd)"
U="$HOME/.config/systemd/user"
mkdir -p "$U" "$HOME/wrf_watcher/logs"
cp "$SRC/wrf-watcher.service" "$SRC/wrf-watcher.timer" "$U/"
sed -i "s/^OnUnitInactiveSec=.*/OnUnitInactiveSec=${H}h/; s/^Description=Run the WRF explorer watcher every .*/Description=Run the WRF explorer watcher every ${H} hours/" "$U/wrf-watcher.timer"
systemctl --user daemon-reload
systemctl --user enable --now wrf-watcher.timer
loginctl enable-linger "$USER" || echo "note: could not enable lingering; timer only runs while you are logged in" >&2
systemctl --user list-timers wrf-watcher.timer
