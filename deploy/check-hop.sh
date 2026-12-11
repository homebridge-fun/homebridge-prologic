#!/usr/bin/env bash
#
# check-hop.sh — prove homebridge-prologic is set up on the Homebridge host.
#
#   sudo deploy/check-hop.sh
#
# Read-only: it changes nothing, and prints no file contents and no secrets.
# Each line is PASS, WARN or FAIL; it exits non-zero if anything FAILs.
#
# WARN is for things that are fine for now or outside this host: the pad being
# offline (it is, all winter), Homebridge not yet restored, `tailscale serve`
# not yet re-created. FAIL means something on THIS host is wrong.
#
# Run it at the end of deploy/README-HOP.md's new-hop section, and again after
# the Homebridge UI restore.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SIDECAR_DIR=/opt/pool-sidecar
UNIT=/etc/systemd/system/pool-sidecar.service
CADDYFILE=/etc/caddy/Caddyfile
HB_DIR=/var/lib/homebridge
LINK="$HB_DIR/node_modules/homebridge-prologic"

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo: some checks read root-only files or act as the homebridge user." >&2
  exit 1
fi

pass=0 warn=0 fail=0
ok()   { printf 'PASS  %s\n' "$1"; pass=$((pass + 1)); }
note() { printf 'WARN  %s\n' "$1"; warn=$((warn + 1)); }
bad()  { printf 'FAIL  %s\n' "$1"; fail=$((fail + 1)); }

json_get() {   # json_get FILE KEY -> value or empty; never prints the file
  python3 -I -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2]) or "")
except Exception: print("")' "$1" "$2" 2>/dev/null
}

echo "== Sidecar"
if systemctl is-active --quiet pool-sidecar 2>/dev/null; then
  ok "pool-sidecar is running"
else
  bad "pool-sidecar is not running (sudo journalctl -u pool-sidecar -n 30)"
fi

port="$(sed -n 's/.*--api-port \([0-9][0-9]*\).*/\1/p' "$UNIT" 2>/dev/null | head -1)"
port="${port:-5757}"
status="$(curl -s -m 5 "http://127.0.0.1:${port}/status" 2>/dev/null || true)"
if [ -z "$status" ]; then
  bad "the sidecar API does not answer"
else
  verdict="$(printf '%s' "$status" | python3 -I -c 'import json,sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("bad"); sys.exit()
if d.get("connected") and not d.get("bridge_error"):
    print("ok")
else:
    print("off " + str(d.get("bridge_error") or "no data from the panel yet"))' 2>/dev/null)"
  case "$verdict" in
    ok)    ok "the sidecar API answers, with live panel data" ;;
    off*)  note "the sidecar API answers, but the pad bridge is not connected: ${verdict#off } (expected while the pad is powered down)" ;;
    *)     bad "the sidecar API answers with something that is not its status JSON" ;;
  esac
fi

host="$(json_get "$SIDECAR_DIR/backend.json" rs485bridge_host)"
if [ -z "$host" ]; then
  note "no pad bridge host in $SIDECAR_DIR/backend.json yet (restored? configured in the Homebridge UI?)"
elif [[ "$host" =~ ^[0-9.]+$ ]]; then
  note "the pad bridge host is a literal address; a name survives a renumber (see README.md)"
elif getent hosts "$host" >/dev/null; then
  ok "the configured pad bridge host resolves"
else
  bad "the configured pad bridge host does not resolve: MagicDNS on this host? (sudo tailscale set --accept-dns=true)"
fi

echo "== Cockpit (Caddy)"
if systemctl is-active --quiet caddy 2>/dev/null; then
  ok "caddy is running"
else
  bad "caddy is not running (deploy/hop-prereqs.sh installs it)"
fi
if [ ! -r "$CADDYFILE" ]; then
  bad "$CADDYFILE is missing"
elif grep -q 'REPLACE_WITH_YOUR_BCRYPT_HASH' "$CADDYFILE"; then
  bad "the cockpit password was never set (deploy/set-cockpit-password.sh)"
elif ! grep -q 'basic_auth' "$CADDYFILE"; then
  bad "the Caddyfile has no basic_auth: is it still the package default? (restore it with deploy/restore.sh --force)"
else
  code="$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1/ 2>/dev/null || true)"
  case "$code" in
    401)     ok "the cockpit asks for a password" ;;
    200)     bad "the cockpit answers WITHOUT a password" ;;
    30[1278]) note "the cockpit redirects (HTTPS configured?) - check it in a browser" ;;
    *)       bad "the cockpit does not answer through Caddy (HTTP ${code:-none})" ;;
  esac
fi

echo "== Plugin"
if [ ! -L "$LINK" ]; then
  bad "the plugin is not linked into Homebridge ($LINK)"
elif [ "$(readlink -f "$LINK")" != "$(readlink -f "$REPO")" ]; then
  bad "the plugin link points somewhere other than this checkout"
else
  ok "the plugin is linked to this checkout"
fi
if [ ! -f "$REPO/dist/index.js" ]; then
  bad "the plugin is not built (npm ci && npm run build)"
elif [ -n "$(find "$REPO/src" -name '*.ts' -newer "$REPO/dist/index.js" 2>/dev/null | head -1)" ]; then
  note "the plugin build is older than its source (npm run build)"
else
  ok "the plugin is built"
fi
if id homebridge >/dev/null 2>&1; then
  if sudo -u homebridge test -r "$REPO/dist/index.js"; then
    ok "the homebridge user can read the plugin"
  else
    bad "the homebridge user cannot read the plugin: Trixie's owner-only home folders (chmod 755 the home folder)"
  fi
else
  note "no homebridge user yet: Homebridge isn't installed (the machine runbook does that)"
fi
node_bin=/opt/homebridge/bin/node
[ -x "$node_bin" ] || node_bin="$(command -v node || true)"
major="$("$node_bin" -v 2>/dev/null | sed 's/^v\([0-9]*\).*/\1/')"
case "$major" in
  22|24) ok "Node $major (what Homebridge runs the plugin on)" ;;
  "")    note "no Node found (Homebridge's apt package brings its own)" ;;
  *)     bad "Node $major: the plugin needs 22 or 24" ;;
esac
if [ -f "$HB_DIR/config.json" ] && grep -q '"platform"[[:space:]]*:[[:space:]]*"ProLogic"' "$HB_DIR/config.json"; then
  ok "Homebridge's config has the ProLogic platform"
else
  note "Homebridge's config has no ProLogic platform yet (expected until the Homebridge UI restore)"
fi

echo "== Host"
if systemctl is-enabled --quiet pool-dnswatch.timer 2>/dev/null \
   && systemctl is-active --quiet pool-dnswatch.timer 2>/dev/null; then
  ok "the DNS watchdog timer is enabled and running"
else
  bad "the DNS watchdog timer is not running (sudo systemctl enable --now pool-dnswatch.timer)"
fi
if tailscale status >/dev/null 2>&1; then
  ok "Tailscale is up"
  if tailscale serve status 2>/dev/null | grep -qv 'No serve config'; then
    ok "tailscale serve is configured (the cockpit's remote access)"
  else
    note "tailscale serve is not configured: re-create the cockpit's remote access (README-HOP.md)"
  fi
else
  bad "Tailscale is not up (the machine runbook's job; nothing reaches the pad without it)"
fi
if [ "$(git -C "$REPO" config core.hooksPath 2>/dev/null)" = "githooks" ]; then
  ok "git hooks are installed"
else
  note "git hooks are not installed (bash deploy/install-hooks.sh, as the checkout's owner)"
fi

echo
echo "$pass passed, $warn warnings, $fail failed."
[ "$fail" -eq 0 ]
