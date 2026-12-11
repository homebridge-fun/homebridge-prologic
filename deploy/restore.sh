#!/usr/bin/env bash
# Restore homebridge-prologic's state on a fresh Homebridge host: after
# deploy/prereqs.sh, before deploy/install.sh. Never replaces an existing file
# without --force. Hop standard: run as greg, never with sudo in front.
#   deploy/restore.sh ARCHIVE [--dry-run] [--force]
# Writes system folders with their original owners, so this elevates itself.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
py=(python3 -I "$here/state_backup.py" restore)
case " $* " in *" -h "*|*" --help "*) exec "${py[@]}" --help ;; esac
# --root is only used by the tests, against a temporary folder: no root needed.
if [ "$EUID" -ne 0 ] && [[ " $* " != *" --root"* ]]; then
  exec sudo "${py[@]}" "$@"
fi
exec "${py[@]}" "$@"
