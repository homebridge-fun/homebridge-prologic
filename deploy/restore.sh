#!/usr/bin/env bash
# Restore this project's HOP state on a fresh install, BEFORE sidecar/install.sh.
# Never replaces an existing file without --force. See deploy/state_backup.py.
#   sudo deploy/restore.sh ARCHIVE [--dry-run] [--force]
exec python3 -I "$(dirname "${BASH_SOURCE[0]}")/state_backup.py" restore "$@"
