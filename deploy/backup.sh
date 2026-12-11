#!/usr/bin/env bash
# Back up homebridge-prologic's state on the Homebridge host to
# ~/homebridge-prologic-backup-<YYYYMMDD-HHMM>.tar.gz. Reads only.
# Hop standard: run as greg, never with sudo in front.
#   deploy/backup.sh [--out DIR]
# The state is in root-owned system folders, so this elevates itself; the
# archive still lands in, and is owned by, the user who ran it.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
py=(python3 -I "$here/state_backup.py" backup)
case " $* " in *" -h "*|*" --help "*) exec "${py[@]}" --help ;; esac
# --root is only used by the tests, against a temporary folder: no root needed.
if [ "$EUID" -ne 0 ] && [[ " $* " != *" --root"* ]]; then
  exec sudo "${py[@]}" "$@"
fi
exec "${py[@]}" "$@"
