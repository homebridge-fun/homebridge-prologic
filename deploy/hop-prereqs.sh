#!/usr/bin/env bash
#
# hop-prereqs.sh — install the system packages homebridge-prologic needs on the
# Homebridge host (HOP), on a fresh Raspberry Pi OS (Trixie or Bookworm).
#
#   sudo deploy/hop-prereqs.sh            # install
#   sudo deploy/hop-prereqs.sh --dry-run  # say what it would do, change nothing
#
# Installs: git, python3-venv (sidecar/install.sh builds the sidecar's venv
# with it), curl + gpg (to add Caddy's signing key), and Caddy from its
# official apt repo — the same stock build deploy/CADDY.md uses, so it updates
# with a normal `apt upgrade`.
#
# NOT here, by design: Homebridge and Node (the machine runbook installs
# Homebridge from its apt repo, which bundles Node), Tailscale (machine
# runbook), and anything project state — that is deploy/restore.sh's job.
#
# Safe to run again: packages already installed are left alone, and the Caddy
# repo is only added if it isn't there. It does not write a Caddyfile; the
# package's default one is replaced by deploy/restore.sh (with --force).
set -euo pipefail

DRY_RUN=0
case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  "") ;;
  -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
  *) echo "Unknown argument: $1 (use --dry-run)" >&2; exit 2 ;;
esac

KEYRING=/usr/share/keyrings/caddy-stable-archive-keyring.gpg
LIST=/etc/apt/sources.list.d/caddy-stable.list
KEY_URL=https://dl.cloudsmith.io/public/caddy/stable/gpg.key
LIST_URL=https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt
BASE_PKGS=(git python3-venv curl gpg)

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "   would run: $*"
  else
    "$@"
  fi
}

if [ "$DRY_RUN" -eq 0 ] && [ "$EUID" -ne 0 ]; then
  echo "Run with sudo (or --dry-run to preview)." >&2
  exit 1
fi

# apt-get update at most once per need: once before installing, and again
# only after adding a repo whose index hasn't been fetched yet.
updated=0
apt_update() {
  if [ "$updated" -eq 0 ]; then
    run apt-get update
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

echo "==> Base packages: ${BASE_PKGS[*]}"
need="$(missing "${BASE_PKGS[@]}")"
if [ -n "$need" ]; then
  apt_update
  # shellcheck disable=SC2086  # word-splitting the package list is intended
  run apt-get install -y $need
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
    curl -fsSL "$KEY_URL" | gpg --dearmor --yes -o "$KEYRING"
    curl -fsSL "$LIST_URL" -o "$LIST"
    chmod 644 "$KEYRING" "$LIST"
  fi
  updated=0          # a new repo's index has not been fetched yet
fi

echo "==> Caddy"
if [ -z "$(missing caddy)" ]; then
  echo "   already installed"
else
  apt_update
  run apt-get install -y caddy
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "Dry run: nothing was changed."
  exit 0
fi

echo
echo "Done:"
printf '   %-14s %s\n' "git" "$(git --version 2>/dev/null | awk '{print $3}')"
printf '   %-14s %s\n' "python3" "$(python3 --version 2>/dev/null | awk '{print $2}')"
printf '   %-14s %s\n' "python3-venv" "$(python3 -c 'import venv, ensurepip; print("ok")' 2>/dev/null || echo MISSING)"
printf '   %-14s %s\n' "caddy" "$(caddy version 2>/dev/null | awk '{print $1}')"
echo "Next: deploy/restore.sh (see deploy/README-HOP.md)."
