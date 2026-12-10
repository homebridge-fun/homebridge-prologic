#!/usr/bin/env bash
# Back up this project's HOP state (sidecar state, units, Caddyfile) to
# ~/homebridge-prologic-backup-<date>.tar.gz. Reads only. See deploy/state_backup.py.
#   sudo deploy/backup.sh [--out DIR]
exec python3 -I "$(dirname "${BASH_SOURCE[0]}")/state_backup.py" backup "$@"
