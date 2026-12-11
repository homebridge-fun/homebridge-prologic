#!/usr/bin/env bash
#
# prereqs.sh — install what homebridge-prologic needs from apt, on a fresh
# Homebridge host. Part of the hop standard (bedjet-dynamic-control
# deploy/HOP-STANDARD.md): run as greg, never with sudo in front.
#
#   deploy/prereqs.sh            # install
#   deploy/prereqs.sh --dry-run  # list what it would do, change nothing
#
# Installs: python3-venv (sidecar/install.sh builds the sidecar's venv with
# it), curl + gpg (to add Caddy's signing key), and Caddy from its official apt
# repo — the stock build deploy/CADDY.md uses, so it updates with `apt upgrade`.
#
# Not here, because the machine provides it (HOP-STANDARD section 1): git,
# Homebridge and its Node, Tailscale. Nor any project state — that is
# deploy/restore.sh.
#
# Idempotent: installed packages are left alone, the Caddy repo is added only
# if missing, and no Caddyfile is written (restore.sh puts the old one back).
set -euo pipefail

DRY_RUN=0
case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  "") ;;
  -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
  *) echo "Unknown argument: $1 (use --dry-run or --help)" >&2; exit 2 ;;
esac

KEYRING=/usr/share/keyrings/caddy-stable-archive-keyring.gpg
LIST=/etc/apt/sources.list.d/caddy-stable.list
KEY_URL=https://dl.cloudsmith.io/public/caddy/stable/gpg.key
LIST_URL=https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt
BASE_PKGS=(python3-venv curl gpg)

# Root only for the commands that need it.
SUDO=""
[ "$EUID" -eq 0 ] || SUDO="sudo"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "   would run: $*"
  else
    "$@"
  fi
}

# apt-get update at most once per need: once before installing, and again
# only after adding a repo whose index hasn't been fetched yet.
updated=0
apt_update() {
  if [ "$updated" -eq 0 ]; then
    run $SUDO apt-get update
    updated=1
  fi
}

missing() {
  local p out=()
  for p in "$@"; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || out+=("$p")
  done
  echo "${out[@]:-}"
}

echo "==> Packages: ${BASE_PKGS[*]}"
need="$(missing "${BASE_PKGS[@]}")"
if [ -n "$need" ]; then
  apt_update
  # shellcheck disable=SC2086  # word-splitting the package list is intended
  run $SUDO apt-get install -y $need
else
  echo "   already installed"
fi

echo "==> Caddy apt repository"
if [ -s "$KEYRING" ] && [ -s "$LIST" ]; then
  echo "   already configured"
else
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "   would add Caddy's signing key to $KEYRING and its repo to $LIST"
  else
    curl -fsSL "$KEY_URL" | $SUDO gpg --dearmor --yes -o "$KEYRING"
    curl -fsSL "$LIST_URL" | $SUDO tee "$LIST" >/dev/null
    $SUDO chmod 644 "$KEYRING" "$LIST"
  fi
  updated=0          # a new repo's index has not been fetched yet
fi

echo "==> Caddy"
if [ -z "$(missing caddy)" ]; then
  echo "   already installed"
else
  apt_update
  run $SUDO apt-get install -y caddy
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "Dry run: nothing was changed."
  exit 0
fi

echo
echo "Done:"
printf '   %-14s %s\n' "python3" "$(python3 --version 2>/dev/null | awk '{print $2}')"
printf '   %-14s %s\n' "python3-venv" "$(python3 -c 'import venv, ensurepip; print("ok")' 2>/dev/null || echo MISSING)"
printf '   %-14s %s\n' "caddy" "$(caddy version 2>/dev/null | awk '{print $1}')"
echo "Next: deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --dry-run"
