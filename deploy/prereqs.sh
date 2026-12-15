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
# It checks, and stops with the command that fixes it, two things a fresh
# Homebridge image gets wrong for this project: something else on port 80,
# where Caddy serves the cockpit (the image enables nginx there), and a Node
# other than 22 or 24 (the image may ship a newer one). It changes neither.
#
# Idempotent: installed packages are left alone, the Caddy repo is added only
# if missing, and no Caddyfile is written (restore.sh puts the old one back).
set -euo pipefail

DRY_RUN=0
case "${1:-}" in
  --dry-run) DRY_RUN=1 ;;
  "") ;;
  -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
  *) echo "Unknown argument: $1 (use --dry-run or --help)" >&2; exit 2 ;;
esac

KEYRING=/usr/share/keyrings/caddy-stable-archive-keyring.gpg
LIST=/etc/apt/sources.list.d/caddy-stable.list
KEY_URL=https://dl.cloudsmith.io/public/caddy/stable/gpg.key
LIST_URL=https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt
BASE_PKGS=(python3-venv curl gpg)
# Overridable only so the tests can stand in a fake one.
HB_NODE="${PREREQS_HB_NODE:-/opt/homebridge/bin/node}"

# Root only for the commands that need it.
SUDO=""
[ "$EUID" -eq 0 ] || SUDO="sudo"

problems=()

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

# Before installing Caddy: its package starts it, and with port 80 taken that
# start fails. Process names need root; a dry run asks without it, so it can
# see that something listens, but not always what.
echo "==> Port 80 (Caddy serves the cockpit there)"
port_free=1
if ! command -v ss >/dev/null; then
  echo "   couldn't check: no ss (iproute2)"
else
  if [ "$DRY_RUN" -eq 1 ]; then
    listening="$(ss -Hltnp 'sport = :80' 2>/dev/null || true)"
  else
    listening="$($SUDO ss -Hltnp 'sport = :80' 2>/dev/null || true)"
  fi
  others="$(printf '%s\n' "$listening" | grep -o '"[^"]*",pid=' | cut -d'"' -f2 \
            | grep -vx caddy | sort -u | paste -sd, - || true)"
  if [ -z "$listening" ]; then
    echo "   free"
  elif [ -n "$others" ]; then
    port_free=0
    echo "   held by $others (below)"
    problems+=("Port 80 is held by $others, so Caddy can't serve the cockpit. The Homebridge image enables nginx there; if nothing else on this host uses it: sudo systemctl disable --now nginx")
  elif grep -q '"caddy"' <<<"$listening"; then
    echo "   Caddy has it"
  elif [ "$DRY_RUN" -eq 1 ]; then
    echo "   in use, by something a dry run can't name without root (the real run checks)"
  else
    port_free=0
    echo "   held by something other than Caddy (below)"
    problems+=("Something other than Caddy listens on port 80, so Caddy can't serve the cockpit. See what: sudo ss -ltnp 'sport = :80'")
  fi
fi

echo "==> Caddy"
if [ -z "$(missing caddy)" ]; then
  echo "   already installed"
elif [ "$port_free" -eq 0 ]; then
  echo "   not installed until port 80 is free (below)"
else
  apt_update
  run $SUDO apt-get install -y caddy
fi

# Homebridge brings its own Node; the plugin runs on it. Not this script's to
# change -- the machine runbook owns it -- but install.sh refuses anything but
# 22 or 24, so say so now, with the command.
echo "==> Homebridge's Node"
if [ ! -x "$HB_NODE" ]; then
  echo "   not found ($HB_NODE): Homebridge isn't installed yet (the machine runbook does that)"
else
  major="$("$HB_NODE" -v 2>/dev/null | sed 's/^v\([0-9]*\).*/\1/' || true)"
  case "$major" in
    22|24) echo "   Node $major" ;;
    *) echo "   Node ${major:-?} (below)"
       problems+=("Homebridge runs Node ${major:-?}, and the plugin needs 22 or 24 (deploy/install.sh refuses anything else). Switch it: sudo hb-service update-node 24") ;;
  esac
fi

if [ "${#problems[@]}" -gt 0 ]; then
  echo
  echo "Fix first:"
  for p in "${problems[@]}"; do echo "   - $p"; done
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "Dry run: nothing was changed."
  exit 0
fi
if [ "${#problems[@]}" -gt 0 ]; then
  echo "Then run deploy/prereqs.sh again."
  exit 1
fi

echo
echo "Done:"
printf '   %-14s %s\n' "python3" "$(python3 --version 2>/dev/null | awk '{print $2}')"
printf '   %-14s %s\n' "python3-venv" "$(python3 -c 'import venv, ensurepip; print("ok")' 2>/dev/null || echo MISSING)"
printf '   %-14s %s\n' "caddy" "$(caddy version 2>/dev/null | awk '{print $1}')"
echo "Next: deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --dry-run"
