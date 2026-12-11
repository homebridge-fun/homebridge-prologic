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
| The plugin checkout + its link into Homebridge | `/home/greg/development/homebridge-prologic`, `/var/lib/homebridge/node_modules/homebridge-prologic` → symlink | [new-hop](#new-hop-homebridge-prologic) steps 1 and 5 |
| Sidecar venv | `/opt/pool-sidecar/venv` | rebuilt by `sidecar/install.sh` |
| Git hooks | `.git/config` `core.hooksPath` | `deploy/install-hooks.sh` |
| Tailscale identity, MagicDNS, **`tailscale serve`** config | Tailscale's own state | machine runbook; `tailscale serve` is [new-hop](#new-hop-homebridge-prologic) step 6 |
| Tailscale ACL, key expiry | the Tailscale admin console | key expiry: machine runbook; ACL: [new-hop](#new-hop-homebridge-prologic) step 6 |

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

## New hop: homebridge-prologic

The section a machine runbook points at for this project. Everything below is
copy-paste, on the **HOP** (the new card), as greg.

> **Assumes already done (by the machine runbook):**
> Raspberry Pi OS Trixie on the new card, and the old one powered off — the
> two share one HomeKit bridge identity, so never run both. User greg with SSH
> keys, and `chmod 755 /home/greg` (Trixie makes home folders owner-only; the
> `homebridge` user must read the checkout). Tailscale up under the hop's old
> name, with MagicDNS (`--accept-dns=true`) and key expiry disabled. Homebridge
> installed from its apt repo and **not yet restored** from its backup. This
> project's archive from the old card ([backup step](#before-shutting-the-old-card-down))
> copied into greg's home.
>
> **Must come before:** the Homebridge UI Backup/Restore. Restoring Homebridge
> first starts it without this plugin, and Homebridge removes cached
> accessories whose plugin isn't loaded — every pool tile drops out of HomeKit
> with its room, name and automations.

**1. Clone, and install what this project needs from apt** — git,
python3-venv, and stock Caddy from its official repo. Safe to re-run;
`--dry-run` previews.

```bash
mkdir -p /home/greg/development && cd /home/greg/development
git clone https://github.com/homebridge-fun/homebridge-prologic.git
cd homebridge-prologic
sudo deploy/hop-prereqs.sh
```

**2. Restore this project's state** — sidecar state, units, the Caddyfile with
the cockpit password. Read the dry run first.

```bash
cd /home/greg/development/homebridge-prologic
sudo deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --dry-run
sudo deploy/restore.sh ~/homebridge-prologic-backup-<date>.tar.gz --force
```

`--force` is for the one file a fresh card already has — Caddy's default
`Caddyfile` — kept as `Caddyfile.pre-restore`. The dry run should list nothing
else as existing. Restore prints the next commands, including the `--user` the
old sidecar ran as, and whether it had a bridge token (never the token).

**3. The sidecar** — after the restore, so it never starts on empty state.

```bash
cd /home/greg/development/homebridge-prologic
sudo bash sidecar/install.sh --backend rs485bridge --rs485bridge-host <pad-host> --user greg
```

`--user` must match the restored files' owner (the installer otherwise uses
`logname`). If restore said the old unit had a bridge token, add the same
`--rs485bridge-token`.

**4. DNS watchdog, Caddy, git hooks.**

```bash
cd /home/greg/development/homebridge-prologic
sudo systemctl daemon-reload
sudo systemctl enable --now pool-dnswatch.timer
sudo systemctl reload caddy
bash deploy/install-hooks.sh
```

**5. Build and link the plugin into Homebridge.** `npm ci`, not `npm
install`, so the lockfile decides versions. Homebridge's apt package brings its
own Node, which may not be on greg's `PATH`.

```bash
cd /home/greg/development/homebridge-prologic
command -v node >/dev/null || export PATH=/opt/homebridge/bin:$PATH
node -v
npm ci
npm run build
sudo ln -sfn /home/greg/development/homebridge-prologic /var/lib/homebridge/node_modules/homebridge-prologic
```

**6. The Tailscale pieces only this project knows about.** The machine
runbook brings Tailscale up; these two are the cockpit's and the pad's:

- **`tailscale serve`** — the cockpit's remote access lives in the old node's
  Tailscale state, not on disk, so nothing restores it. Re-create it from what
  was recorded on the old card (restore prints how to view it).
- **ACL** — if the policy lets the hop reach the pad bridge by **tag**, the new
  node only has it if it advertises it (`--advertise-tags=tag:…`). A `hosts:`
  alias or a `100.x` address names the *old* node and must be updated.

**7. Check.**

```bash
cd /home/greg/development/homebridge-prologic
sudo deploy/check-hop.sh
```

Read-only; prints PASS / WARN / FAIL per item and no secrets. Before the
Homebridge restore there should be no FAIL. Expected WARNs: the pad bridge not
connected while the pad is powered down, Homebridge's config not yet having the
ProLogic platform, and `tailscale serve` until step 6 is done.

**Then hand back to the machine runbook for the Homebridge UI restore.** The
sidecar is already running, which matters: the light-scene TVs fetch their
scene list from it when Homebridge starts. After the restore, run
`sudo deploy/check-hop.sh` again — the ProLogic platform line should now pass —
and check the pool tiles are back in their rooms in the Home app. If anything
ever has to start Homebridge before step 5's link exists, turn on "keep
orphans" (`-K`) for that start.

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
