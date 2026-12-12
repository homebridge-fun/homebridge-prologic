#!/usr/bin/env bash
#
# install.sh — build and install homebridge-prologic on the Homebridge host.
# Hop standard (bedjet-dynamic-control deploy/HOP-STANDARD.md): run as greg,
# never with sudo in front; after deploy/restore.sh, before the Homebridge UI
# restore. Idempotent: safe to re-run, e.g. as an upgrade after a git pull.
#
#   deploy/install.sh
#
# What it does, from the RESTORED state rather than from guesses:
#   - the sidecar, via sidecar/install.sh, with the backend and host from the
#     restored /opt/pool-sidecar/backend.json, and the user and any bridge
#     token from the restored unit (the token goes through the environment,
#     never a command line, and is never printed)
#   - the DNS watchdog unit and timer, enabled
#   - Caddy reloaded with the restored Caddyfile
#   - git hooks
#   - the plugin: npm ci, build, and linked into Homebridge
#
# It never restores Homebridge, never restarts it, and never touches another
# project's files.
set -euo pipefail

case "${1:-}" in
  -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
  "") ;;
  *) echo "Unknown argument: $1 (deploy/install.sh takes none; see --help)" >&2; exit 2 ;;
esac

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SIDECAR_DIR=/opt/pool-sidecar
UNIT=/etc/systemd/system/pool-sidecar.service
CADDYFILE=/etc/caddy/Caddyfile
HB_MODULES=/var/lib/homebridge/node_modules
LINK="$HB_MODULES/homebridge-prologic"
NODE_DIR=/opt/homebridge/bin

SUDO=""
[ "$EUID" -eq 0 ] || SUDO="sudo"

die() { echo "install.sh: $*" >&2; exit 1; }
step() { echo; echo "==> $*"; }

# Two different users, which an earlier version conflated:
#   - who the SIDECAR runs as: the old unit's User= if it was restored (on the
#     real hop that is `homebridge`), else whoever ran this. Never root.
#   - who OWNS THE CHECKOUT (greg): git and npm run as them, never as the
#     sidecar user -- `homebridge` can't write greg's checkout, so running npm
#     as it fails.
# (`|| true`: no unit yet is normal, and under pipefail a failing sed inside
# $(...) would end the script silently.)
user="$(sed -n 's/^User=\([^[:space:]]*\).*/\1/p' "$UNIT" 2>/dev/null | head -1 || true)"
user="${user:-${SUDO_USER:-$(id -un)}}"
[ "$user" != "root" ] || die "run this as greg, not as root (it calls sudo itself)"
id "$user" >/dev/null 2>&1 || die "the restored sidecar user '$user' doesn't exist on this system"
owner="$(stat -c %U "$REPO")"
[ "$owner" != "root" ] || die "$REPO is owned by root; it should be greg's checkout"

# Run something as the checkout's owner. Only matters if this was started as
# root (the standard says not to); as greg it is just "run it".
as_owner() {
  if [ "$EUID" -eq 0 ]; then
    sudo -u "$owner" -H env PATH="$PATH" "$@"
  else
    "$@"
  fi
}

# ── 1. the sidecar ──────────────────────────────────────────────────────────
step "Sidecar"
[ -f "$SIDECAR_DIR/backend.json" ] || die "no $SIDECAR_DIR/backend.json - run deploy/restore.sh first.
  (A first-ever install, with no backup to restore: sudo bash sidecar/install.sh
  --backend rs485bridge --rs485bridge-host <pad-host> --user greg, then re-run this.)"

read -r backend host port < <(python3 -I - "$SIDECAR_DIR/backend.json" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
b = c.get("backend") or ""
h = c.get("rs485bridge_host") if b == "rs485bridge" else c.get("aquaconnect_host")
print(b, h or "-", c.get("rs485bridge_port") or 8899)
PY
)
args=(--backend "$backend" --user "$user")
case "$backend" in
  rs485bridge) [ "$host" != "-" ] || die "the restored backend.json has no rs485bridge_host"
               args+=(--rs485bridge-host "$host" --rs485bridge-port "$port") ;;
  aquaconnect) [ "$host" != "-" ] || die "the restored backend.json has no aquaconnect_host"
               args+=(--aquaconnect-host "$host") ;;
  *) die "the restored backend.json names no known backend ('$backend')" ;;
esac
echo "   backend $backend, as $user (from the restored state)"

# The old unit's token, if it had one: handed over through the environment so
# it never appears on a command line or in this output.
token="$(sed -n 's/^Environment=RS485_BRIDGE_TOKEN=\([^[:space:]]*\).*/\1/p' "$UNIT" 2>/dev/null | head -1 || true)"
if [ -n "$token" ]; then
  echo "   bridge token: carried over from the restored unit (not shown)"
  export RS485_BRIDGE_TOKEN="$token"
fi
unset token
if [ -n "$SUDO" ]; then
  sudo --preserve-env=RS485_BRIDGE_TOKEN bash "$REPO/sidecar/install.sh" "${args[@]}"
else
  bash "$REPO/sidecar/install.sh" "${args[@]}"
fi
unset RS485_BRIDGE_TOKEN

# ── 2. the DNS watchdog ─────────────────────────────────────────────────────
step "DNS watchdog"
$SUDO install -m 644 "$REPO/deploy/pool-dnswatch.service" "$REPO/deploy/pool-dnswatch.timer" /etc/systemd/system/
$SUDO systemctl daemon-reload
$SUDO systemctl enable --now pool-dnswatch.timer
echo "   pool-dnswatch.timer enabled"

# ── 3. Caddy ────────────────────────────────────────────────────────────────
step "Caddy (cockpit front-end)"
if ! command -v caddy >/dev/null; then
  echo "   WARN: Caddy isn't installed - deploy/prereqs.sh installs it"
else
  # The Caddyfile holds the cockpit password's bcrypt hash, so it belongs to
  # root:caddy 0640 -- what set-cockpit-password.sh leaves, and readable by the
  # caddy service through its group. Restore faithfully reproduces whatever the
  # old system had, and the real hop's was 0644 root:root, readable by every
  # local user; setting it here means that never survives a reinstall.
  if [ -f "$CADDYFILE" ] && getent group caddy >/dev/null; then
    $SUDO chown root:caddy "$CADDYFILE"
    $SUDO chmod 640 "$CADDYFILE"
    echo "   $CADDYFILE set to root:caddy 0640 (it holds the password hash)"
  fi
  if ! $SUDO grep -q 'basic_auth' "$CADDYFILE" 2>/dev/null \
     || $SUDO grep -q 'REPLACE_WITH_YOUR_BCRYPT_HASH' "$CADDYFILE" 2>/dev/null; then
    echo "   WARN: $CADDYFILE has no cockpit password yet. Restore the old one"
    echo "         (deploy/restore.sh ARCHIVE --force) or set one (sudo deploy/set-cockpit-password.sh greg)."
  else
    $SUDO caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null 2>&1 \
      || die "$CADDYFILE does not validate: sudo caddy validate --config $CADDYFILE"
    $SUDO systemctl enable caddy >/dev/null 2>&1 || true
    $SUDO systemctl reload-or-restart caddy
    echo "   caddy reloaded with the restored Caddyfile"
  fi
fi

# ── 4. git hooks ────────────────────────────────────────────────────────────
step "Git hooks"
# Not `... && echo installed`: inside an && list a failure doesn't trip set -e,
# so that form failed silently (found running this as root, as the wrong user).
if (cd "$REPO" && as_owner bash deploy/install-hooks.sh >/dev/null); then
  echo "   installed"
else
  echo "   WARN: couldn't install the git hooks (run bash deploy/install-hooks.sh as $owner)"
fi

# ── 5. the plugin ───────────────────────────────────────────────────────────
step "Plugin"
[ -d "$HB_MODULES" ] || die "$HB_MODULES doesn't exist - is Homebridge installed? (the machine runbook does that)"
case ":$PATH:" in *":$NODE_DIR:"*) ;; *) [ -d "$NODE_DIR" ] && PATH="$NODE_DIR:$PATH" ;; esac
major="$(node -v 2>/dev/null | sed 's/^v\([0-9]*\).*/\1/')"
case "$major" in
  22|24) echo "   Node $major" ;;
  "")    die "no Node found (Homebridge's apt package puts it in $NODE_DIR)" ;;
  *)     die "Node $major: the plugin needs 22 or 24" ;;
esac
(cd "$REPO" && as_owner npm ci --no-audit --no-fund --loglevel=error && as_owner npm run -s build)
echo "   built"
$SUDO ln -sfn "$REPO" "$LINK"
id homebridge >/dev/null 2>&1 || die "no homebridge user - is Homebridge installed? (the machine runbook does that)"
if sudo -u homebridge test -r "$REPO/dist/index.js"; then
  echo "   linked into Homebridge, and readable by the homebridge user"
else
  die "linked, but the homebridge user can't read $REPO - the home folder needs o+x (the machine runbook's chmod o+x ~)"
fi

echo
if grep -q '"platform"[[:space:]]*:[[:space:]]*"ProLogic"' /var/lib/homebridge/config.json 2>/dev/null; then
  echo "Homebridge already has the ProLogic platform: it loads this build on its next restart"
  echo "(sudo systemctl restart homebridge)."
fi
echo "Next: deploy/check.sh"
