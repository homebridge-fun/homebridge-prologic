#!/usr/bin/env bash
#
# check.sh — prove homebridge-prologic is set up on the Homebridge host.
# Hop standard (bedjet-dynamic-control deploy/HOP-STANDARD.md): run as greg,
# never with sudo in front; it uses sudo itself for the two reads that need it.
#
#   deploy/check.sh
#
# Read-only: it changes nothing, and prints no file contents and no secrets.
# One line per item, PASS / WARN / FAIL with a reason; exits 0 when nothing
# FAILs.
#
# WARN is for things that are fine for now or outside this host: the pad being
# offline (it is, all winter), Homebridge not yet restored, `tailscale serve`
# not yet re-created. FAIL means something on THIS host is wrong.
#
# Run it after deploy/install.sh, and again after the Homebridge UI restore.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SIDECAR_DIR=/opt/pool-sidecar
UNIT=/etc/systemd/system/pool-sidecar.service
# Overridable only so the tests can point them at temporary files.
CADDYFILE="${CHECK_CADDYFILE:-/etc/caddy/Caddyfile}"
HB_DIR="${CHECK_HB_DIR:-/var/lib/homebridge}"
LINK="$HB_DIR/node_modules/homebridge-prologic"

case "${1:-}" in
  -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
  "") ;;
  *) echo "Unknown argument: $1 (deploy/check.sh takes none; see --help)" >&2; exit 2 ;;
esac

# Root only for what needs it: the Caddyfile is root:caddy 0640, and testing
# access as the homebridge user needs sudo -u. Everything else runs as greg --
# git refuses to read greg's checkout as root.
SUDO=""
[ "$EUID" -eq 0 ] || SUDO="sudo -n"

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
  bad "pool-sidecar is not running (deploy/install.sh; then sudo journalctl -u pool-sidecar -n 30)"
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
  # Caddy serves the cockpit on port 80. The Homebridge image enables nginx
  # there, and whichever starts first wins. Names need root (ss -p).
  held="$($SUDO ss -Hltnp 'sport = :80' 2>/dev/null | grep -o '"[^"]*",pid=' | cut -d'"' -f2 \
          | grep -vx caddy | sort -u | paste -sd, -)"
  if [ -n "$held" ]; then
    bad "caddy is not running: port 80 is held by $held (the Homebridge image's nginx? sudo systemctl disable --now nginx)"
  else
    bad "caddy is not running (deploy/prereqs.sh installs it, deploy/install.sh starts it)"
  fi
fi
if [ "$(systemctl show caddy -p LoadState --value 2>/dev/null)" = "loaded" ]; then
  restart="$(systemctl show caddy -p Restart --value 2>/dev/null)"
  case "$restart" in
    ""|no) note "caddy isn't restarted if it fails, which leaves the cockpit down (deploy/install.sh adds the drop-in)" ;;
    *)     ok "systemd restarts caddy if it fails (Restart=$restart)" ;;
  esac
fi
# Existence and mode need no root (/etc/caddy is world-searchable); only reading
# the contents does. Checking existence through sudo used to report a file that
# merely couldn't be read as missing.
if [ ! -f "$CADDYFILE" ]; then
  bad "$CADDYFILE is missing (deploy/prereqs.sh installs Caddy; deploy/restore.sh brings the file back)"
else
  # It holds the cockpit password's bcrypt hash, so it should not be readable
  # by every local user. set-cockpit-password.sh leaves it root:caddy 0640; a
  # copied-in Caddyfile is often 0644, and restore faithfully keeps whatever
  # the old system had.
  mode="$(stat -c %a "$CADDYFILE")"
  if (( 8#$mode & 8#004 )); then
    note "the Caddyfile is readable by every local user and holds the password hash (deploy/install.sh sets root:caddy 0640)"
  else
    ok "the Caddyfile is not readable by every local user"
  fi

  if ! $SUDO test -r "$CADDYFILE" 2>/dev/null; then
    note "couldn't read the Caddyfile to check the password (needs passwordless sudo)"
  elif $SUDO grep -q 'REPLACE_WITH_YOUR_BCRYPT_HASH' "$CADDYFILE" 2>/dev/null; then
    bad "the cockpit password was never set (sudo deploy/set-cockpit-password.sh greg)"
  elif ! $SUDO grep -q 'basic_auth' "$CADDYFILE" 2>/dev/null; then
    bad "the Caddyfile has no basic_auth: is it still the package default? (deploy/restore.sh ARCHIVE --force)"
  else
    code="$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1/ 2>/dev/null || true)"
    case "$code" in
      401)      ok "the cockpit asks for a password" ;;
      200)      bad "the cockpit answers WITHOUT a password" ;;
      30[1278]) note "the cockpit redirects (HTTPS configured?) - check it in a browser" ;;
      *)        bad "the cockpit does not answer through Caddy (HTTP ${code:-none})" ;;
    esac
  fi
fi

echo "== Plugin"
if [ ! -L "$LINK" ]; then
  bad "the plugin is not linked into Homebridge (deploy/install.sh)"
elif [ "$(readlink -f "$LINK")" != "$(readlink -f "$REPO")" ]; then
  bad "the plugin link points somewhere other than this checkout"
else
  ok "the plugin is linked to this checkout"
fi
# The link alone doesn't last: npm prunes whatever package.json doesn't record,
# at the next plugin install, update, or Homebridge UI restore.
recorded="$(python3 -I -c 'import json, os, sys
hb, repo = sys.argv[1], sys.argv[2]
try:
    deps = json.load(open(os.path.join(hb, "package.json"))).get("dependencies") or {}
except FileNotFoundError:
    print("nofile"); sys.exit()
except Exception:
    print("unreadable"); sys.exit()
spec = deps.get("homebridge-prologic") or ""
if not spec:
    print("absent")
elif spec.startswith("file:") and os.path.realpath(os.path.join(hb, spec[5:])) == os.path.realpath(repo):
    print("ok")
else:
    print("elsewhere")' "$HB_DIR" "$REPO" 2>/dev/null)"
case "$recorded" in
  ok)        ok "Homebridge's package.json records the plugin, so npm keeps it" ;;
  absent)    bad "Homebridge's package.json doesn't record the plugin: the next npm run there removes it (deploy/install.sh)" ;;
  elsewhere) bad "Homebridge's package.json takes homebridge-prologic from somewhere other than this checkout (deploy/install.sh)" ;;
  nofile)    note "Homebridge has no package.json yet: is it installed? (the machine runbook does that)" ;;
  *)         note "couldn't read Homebridge's package.json" ;;
esac
if [ ! -f "$REPO/dist/index.js" ]; then
  bad "the plugin is not built (deploy/install.sh)"
elif [ -n "$(find "$REPO/src" -name '*.ts' -newer "$REPO/dist/index.js" 2>/dev/null | head -1)" ]; then
  note "the plugin build is older than its source (npm run build)"
else
  ok "the plugin is built"
fi
if id homebridge >/dev/null 2>&1; then
  if sudo -n -u homebridge test -r "$REPO/dist/index.js" 2>/dev/null; then
    ok "the homebridge user can read the plugin"
  else
    bad "the homebridge user cannot read the plugin: the home folder needs o+x (Trixie makes it owner-only)"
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
  *)     bad "Node $major: the plugin needs 22 or 24 (sudo hb-service update-node 24)" ;;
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
  bad "the DNS watchdog timer is not running (deploy/install.sh)"
fi
if tailscale status >/dev/null 2>&1; then
  ok "Tailscale is up"
  if $SUDO tailscale serve status 2>/dev/null | grep -qv 'No serve config'; then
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
  note "git hooks are not installed (deploy/install.sh)"
fi

echo
echo "$pass passed, $warn warnings, $fail failed."
[ "$fail" -eq 0 ]
