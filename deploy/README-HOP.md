# The Homebridge host (HOP): what lives there, and rebuilding it

The pad has its own runbook, [`README-PAD.md`](README-PAD.md). This one is the
Homebridge host: the plugin, the sidecar and cockpit, Caddy, and the DNS
watchdog. Written for a reimage onto a new SD card with the old card kept as
the fallback, but the inventory holds for any rebuild.

## What is on the HOP that is not in git

| What | Where | Comes back from |
|---|---|---|
| Sidecar state: backend + hosts, cockpit circuits/labels, light config, temperature history, state cache, frame-shape ledger, fault candidates | `/opt/pool-sidecar/*.json` | **`deploy/backup.sh` → `deploy/restore.sh`** |
| Sidecar unit, incl. its `User=` and any bridge token | `/etc/systemd/system/pool-sidecar.service` | backup (for reference) — `sidecar/install.sh` regenerates it |
| DNS watchdog unit + timer | `/etc/systemd/system/pool-dnswatch.{service,timer}` | backup, or copy from `deploy/` |
| Cockpit password hash | `/etc/caddy/Caddyfile` (`root:caddy 0640`) | backup |
| Caddy's local CA, only if `tls internal` is used | `/var/lib/caddy/.local/share/caddy/pki/authorities/local/` | backup (absent otherwise) |
| Homebridge config, accessory cache, **HomeKit pairing** | `/var/lib/homebridge/` | **Homebridge UI → Backup/Restore** |
| The plugin checkout + its link into Homebridge | `/home/greg/development/homebridge-prologic`, `/var/lib/homebridge/node_modules/homebridge-prologic` → symlink | `git clone` + steps below |
| Sidecar venv | `/opt/pool-sidecar/venv` | rebuilt by `sidecar/install.sh` |
| Git hooks | `.git/config` `core.hooksPath` | `deploy/install-hooks.sh` |
| Tailscale identity, MagicDNS, **`tailscale serve`** config | Tailscale's own state | re-created — see below |
| Tailscale ACL, key expiry | the Tailscale admin console | edited there — see below |

Not this project's, but on the same machine and easy to forget: the journald
size cap (`SystemMaxUse=200M`) that keeps the card from filling.

## Before shutting the old card down

This is the first step of any reimage, and it happens on the **old** card,
while it is still the live one. A backup that only exists on the card being
replaced protects nothing.

On the **HOP** (old card):

```bash
cd /home/greg/development/homebridge-prologic
git fetch origin
git status -sb
git checkout main
git merge --ff-only origin/main
sudo deploy/backup.sh
tailscale serve status
systemctl is-enabled pool-sidecar pool-dnswatch.timer caddy
```

Update the checkout first: a card set up before the backup tool existed
doesn't have `deploy/backup.sh` yet, and the backup would fail on the first
command. `git status -sb` before it is there to catch local changes —
`merge --ff-only` refuses rather than tangles if there are any.

`backup.sh` also records the `tailscale serve` config and which units were
enabled inside the archive, but write the serve config down anyway — it is
the one piece that is easy to lose. Then take a Homebridge UI backup, and copy
both archives off the Pi. They are owner-only because they hold the cockpit
password hash: keep them off GitHub and out of chat.

## Bringing up the new card — order matters

**1. Tailscale, before anything else.** Install it and log in with MagicDNS:
`sudo tailscale up --accept-dns=true`. Rename the old machine (e.g.
`homebridge-hop-old`) in the admin console first so the new one gets the name.
Then:

- **Disable key expiry** for the new machine in the admin console. Node keys
  expire after 180 days by default, and an expired key looks exactly like a
  network fault.
- **ACL:** if the policy lets the hop reach `pool:8899` by **tag**, the new
  node only has it if it advertises it (`--advertise-tags=tag:…`). If it names
  the hop by a `hosts:` alias or a `100.x` address, that points at the *old*
  node — the new one has a new address — and must be updated.
- **`tailscale serve`:** the cockpit's remote access lives in the old node's
  Tailscale state, not on disk, so nothing restores it. Re-create it from what
  you recorded.
- Check: `getent hosts <pad-host>` resolves, and `tailscale ping <pad-host>`
  says `direct`, not `via DERP`.

**2. Prerequisites:** `sudo apt install -y git python3-venv`, then Caddy per
[`CADDY.md`](CADDY.md) step 1 (the apt repo + package only — not its
Caddyfile or password steps; the restore brings those back).

**3. Clone and restore this project's state.** Trixie makes home folders
owner-only; the `homebridge` user must be able to reach the checkout, so open
the home folder first.

```bash
chmod 755 /home/greg
mkdir -p /home/greg/development && cd /home/greg/development
git clone https://github.com/homebridge-fun/homebridge-prologic.git
cd homebridge-prologic
sudo deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --dry-run
sudo deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --force
```

`--force` is for the one file a fresh install already has — Caddy's default
`Caddyfile` — and the default is kept as `Caddyfile.pre-restore`. Read the
dry run first: on a fresh card it should list nothing else as existing.
Restore prints the exact next commands, including the `--user` the old
sidecar ran as.

**4. The sidecar** — with the restored state already in place, so it never
starts empty:

```bash
cd /home/greg/development/homebridge-prologic
sudo bash sidecar/install.sh --backend rs485bridge --rs485bridge-host <pad-host> --user greg
curl -s http://127.0.0.1:5757/status | python3 -m json.tool | grep -E '"connected"|bridge_error'
```

Run it from SSH as greg, or pass `--user` as above: it defaults to `logname`,
and the user must match the restored files' owner. If the old unit set a
bridge token, pass the same one with `--rs485bridge-token` — restore says
whether there was one, never what it is.

**5. Watchdog, Caddy, hooks:**

```bash
cd /home/greg/development/homebridge-prologic
sudo systemctl daemon-reload
sudo systemctl enable --now pool-dnswatch.timer
sudo systemctl reload caddy
bash deploy/install-hooks.sh
```

**6. Homebridge — link the plugin BEFORE restoring Homebridge's backup.**
By default Homebridge **removes cached accessories whose plugin isn't
loaded**. Restore its backup first and it starts once without
homebridge-prologic, purges every pool accessory, and HomeKit drops them —
rooms, names, automations and scenes with them. So:

```bash
cd /home/greg/development/homebridge-prologic
node -v
npm ci
npm run build
sudo ln -sfn /home/greg/development/homebridge-prologic /var/lib/homebridge/node_modules/homebridge-prologic
```

`node -v` must be 22 or 24 for greg; Homebridge's apt package bundles its own
Node under `/opt/homebridge`, which may not be on greg's `PATH`. Use `npm ci`,
not `npm install`, so the lockfile decides the versions. *Then* restore the
Homebridge UI backup. If anything has to start Homebridge before the link
exists, turn on "keep orphans" (`-K`) for that start.

The sidecar must already be running at this point: the light-scene TVs fetch
their scene list from it when Homebridge starts, and are skipped until the
next restart if it isn't there.

**7. Check, then shelve the old card.** Pool tiles back in their rooms, light
TVs present, cockpit through Caddy, `getent hosts <pad-host>` still resolving.
Never run the old and new cards at the same time: they share one HomeKit
bridge identity.

## Backups

```bash
cd /home/greg/development/homebridge-prologic
sudo deploy/backup.sh
```

Writes `~/homebridge-prologic-backup-<date>.tar.gz`, owner-only, never
overwriting an existing one. It only reads — nothing on the live system
changes. With `sudo` the archive still lands in, and is owned by, your home
rather than root's. It prints which files it took and anything it could not
take; never their contents. Details of what restore will and won't do are at
the top of [`state_backup.py`](state_backup.py).
