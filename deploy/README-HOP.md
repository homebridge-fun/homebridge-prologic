# The Homebridge host (HOP): homebridge-prologic's part

The pad has its own runbook, [`README-PAD.md`](README-PAD.md). This is the
Homebridge host: the plugin, the sidecar and cockpit, Caddy, and the DNS
watchdog. It follows the **hop standard**
([`HOP-STANDARD.md`](https://github.com/homebridge-fun/bedjet-dynamic-control/blob/main/deploy/HOP-STANDARD.md)
in bedjet-dynamic-control), which fixes the five commands, what the machine
already provides, and the order projects run in. Everything here runs **as
greg, never with `sudo` in front** — the scripts call `sudo` themselves.

## On the old system: back up

```bash
cd /home/greg/development/homebridge-prologic
git fetch origin
git status -sb
git checkout main
git merge --ff-only origin/main
deploy/backup.sh
```

Update the checkout first: a system set up before the backup tool existed
doesn't have `deploy/backup.sh`, and the step would fail on its first command.
`git status -sb` is there to catch local changes — `merge --ff-only` refuses
rather than tangles if there are any.

It prints every file it took, never their contents, and refuses to write an
empty archive — if it says "Nothing backed up", it isn't on the Homebridge
host. It also records the cockpit's `tailscale serve` config and which units
were enabled; write the serve config down as well (`sudo tailscale serve
status`), because nothing restores it. The machine runbook copies every
project's archive off the Pi together.

## On the new system: homebridge-prologic

> **Assumes** the machine runbook's work — the hop standard's section 1:
> Trixie, greg with passwordless sudo and `chmod o+x ~`, Tailscale up with
> MagicDNS under the hop's old name, Homebridge installed from apt and
> **not yet restored**, this checkout on `main`, and this project's archive
> in `/home/greg`.
>
> **Must come before** the Homebridge UI restore. Homebridge removes cached
> accessories whose plugin isn't loaded; restoring it first drops every pool
> tile from HomeKit with its room and automations. The sidecar must also be up
> when Homebridge restarts, or the light-scene TVs miss their scene list.

```bash
cd /home/greg/development/homebridge-prologic
deploy/prereqs.sh
deploy/restore.sh ~/homebridge-prologic-backup-<YYYYMMDD-HHMM>.tar.gz --dry-run
```

`prereqs.sh` stops, with the command that fixes it, if something other than
Caddy holds port 80 (the Homebridge image enables nginx there) or if Homebridge
runs a Node other than 22 or 24 (the image may ship a newer one). It changes
neither itself: both belong to the machine.

The restore dry run ends by printing the real restore command. On a fresh system the
one file already present is Caddy's default `Caddyfile`, so that command has
`--force`, and the default is kept as `Caddyfile.pre-restore`. Run it, then:

```bash
cd /home/greg/development/homebridge-prologic
deploy/install.sh
deploy/check.sh
```

`install.sh` reads what to install from the restored state: the backend and
the pad's host from `backend.json`, the old sidecar's user and any bridge
token from its restored unit. The token goes through the environment, never a
command line, and is never printed. It is safe to re-run, which is also how to
upgrade after a `git pull`.

It installs the plugin the way Homebridge installs plugins: with npm, in
`/var/lib/homebridge`, recorded in its `package.json` as a `file:` link to this
checkout. A bare link isn't enough. npm removes anything `package.json`
doesn't record, and it runs there for every plugin install and update, and for
each plugin the Homebridge UI restore reinstalls, just before that restore
restarts Homebridge. For the same reason `install.sh` stops if its own npm run
would remove another plugin, and names it. To record a plugin that lives in a
checkout, as `install.sh` does for this one (on the HOP):

```bash
cd /var/lib/homebridge
sudo -u homebridge env PATH=/opt/homebridge/bin:/usr/bin:/bin \
  npm --prefix /var/lib/homebridge install --install-links=false /home/greg/development/<that-checkout>
```

It also gives Caddy a restart-on-failure drop-in, so a crash doesn't leave the
cockpit down.

`check.sh` should show no `FAIL` at this point. Expected `WARN`s: the pad bridge
not connected while the pad is powered down, Homebridge's config not yet having
the ProLogic platform, and `tailscale serve` until it is re-created below.

**This project's own Tailscale pieces** — the machine brings Tailscale up,
but only this project knows about these:

- **`tailscale serve`** — the cockpit's remote access lives in Tailscale's
  state, not on disk. Re-create it from what was recorded; restore prints how
  to see what it was.
- **The ACL** — if the policy lets the hop reach the pad bridge by **tag**, the
  new node only has it if it advertises it (`--advertise-tags=tag:…`). A
  `hosts:` alias or `100.x` address names the old node and must be updated.

**After the machine runbook's Homebridge UI restore**, run `deploy/check.sh`
again: the ProLogic platform line now passes, and the pool tiles should be back
in their rooms in the Home app.

## What is on the host that is not in git

| What | Where | Comes back from |
|---|---|---|
| Sidecar state: backend + hosts, cockpit circuits/labels, light config, temperature history, state cache, frame-shape ledger, fault candidates | `/opt/pool-sidecar/*.json` | the archive |
| Sidecar unit, with its `User=` and any bridge token | `/etc/systemd/system/pool-sidecar.service` | the archive; `install.sh` regenerates it from those facts |
| DNS watchdog unit + timer | `/etc/systemd/system/pool-dnswatch.{service,timer}` | the archive; `install.sh` installs the repo's copies |
| Cockpit password hash | `/etc/caddy/Caddyfile` (`root:caddy 0640`) | the archive |
| Caddy's local CA, only if `tls internal` is used | `/var/lib/caddy/.local/share/caddy/pki/authorities/local/` | the archive (absent otherwise) |
| Homebridge config, accessory cache, **HomeKit pairing** | `/var/lib/homebridge/` | the Homebridge UI's Backup/Restore |
| Caddy's restart-on-failure drop-in | `/etc/systemd/system/caddy.service.d/restart.conf` | `install.sh` |
| The plugin's link into Homebridge, and its record | `/var/lib/homebridge/node_modules/homebridge-prologic` → this checkout; `file:` entry in `/var/lib/homebridge/package.json` | `install.sh` (the Homebridge UI's backup leaves `package.json` out) |
| Sidecar venv, plugin build | `/opt/pool-sidecar/venv`, `dist/` | `install.sh` |
| Git hooks | `.git/config` `core.hooksPath` | `install.sh` |
| The cockpit's `tailscale serve` config | Tailscale's state | re-created by hand (above) |

Details of what restore will and won't do are at the top of
[`state_backup.py`](state_backup.py).
