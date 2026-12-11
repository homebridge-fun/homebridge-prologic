#!/usr/bin/env python3
"""Back up and restore homebridge-prologic's state on the HOP (everything not in git).

  deploy/backup.sh [--out DIR]          # -> ~/homebridge-prologic-backup-<YYYYMMDD-HHMM>.tar.gz
  deploy/restore.sh ARCHIVE --dry-run
  deploy/restore.sh ARCHIVE [--force]

Run as greg, never with sudo in front (the hop standard, HOP-STANDARD.md in
homebridge-fun/bedjet-dynamic-control): the wrappers elevate themselves.

What it covers, on the Homebridge host only (the pad has its own runbook,
deploy/README-PAD.md, and is rebuilt from it rather than restored):

  /opt/pool-sidecar/*.json        the sidecar's state: backend.json (backend +
                                  hosts, cockpit circuits/labels, light config),
                                  temperature history, state cache, the LCD
                                  frame-shape ledger, fault candidates
  /etc/systemd/system/pool-sidecar.service, pool-dnswatch.service/.timer
  /etc/caddy/Caddyfile            with the cockpit password hash
  Caddy's local CA                only if it exists (`tls internal`); without it
                                  every device that trusted the old CA would
                                  have to be re-trusted

Each file is recorded with its owner, group and mode, and restored with them.
Nothing else: the Homebridge config, accessory cache and HomeKit pairing are
covered by the Homebridge UI's own backup; the checkout comes back with a
clone; the venv is rebuilt by sidecar/install.sh. See README.md.

The state lives in system folders owned by several users, so the wrappers run
this as root. Backup only reads -- it changes nothing on the live system -- and
the archive is still written to, and owned by, the user who ran the wrapper.
It refuses to write an archive with nothing in it.

Restore is for a fresh install: after deploy/prereqs.sh, BEFORE
deploy/install.sh, and it ends by printing that next command. It never
replaces a file that is already there unless --force, and then keeps the old
one as <file>.pre-restore. A file whose owner does not exist yet (Caddy's,
before Caddy is installed) is skipped and named, never left root-owned.
--dry-run says what it would do and changes nothing.

The archive holds the cockpit password hash and possibly a bridge token and
Caddy's CA key, so it is written owner-only (600). Keep it off GitHub and out
of chat. Nothing printed shows a file's contents. Standard library only, so a
fresh OS's python3 runs it -- no venv.

The manifest records, besides each file's path, mode, owner and size, the
non-secret facts a rebuild needs (`notes`): the old sidecar's user, whether a
bridge token existed -- never the token -- and tool versions.

Follows the hop standard every project on the Pi follows.
"""
from __future__ import annotations

import argparse
import datetime as dt
import grp
import io
import json
import os
import pathlib
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile

PROJECT = "homebridge-prologic"
REPO = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = "MANIFEST.json"

SIDECAR_DIR = "opt/pool-sidecar"
UNITS = (
    "etc/systemd/system/pool-sidecar.service",
    "etc/systemd/system/pool-dnswatch.service",
    "etc/systemd/system/pool-dnswatch.timer",
)
CADDYFILE = "etc/caddy/Caddyfile"
CADDY_CA = "var/lib/caddy/.local/share/caddy/pki/authorities/local"
# Directories restore may have to create, whose owner and mode matter. Any
# other missing parent is created root:root 0755.
TRACKED_DIRS = (
    SIDECAR_DIR,
    "var/lib/caddy/.local",
    "var/lib/caddy/.local/share",
    "var/lib/caddy/.local/share/caddy",
    "var/lib/caddy/.local/share/caddy/pki",
    "var/lib/caddy/.local/share/caddy/pki/authorities",
    CADDY_CA,
)

_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
# The ONLY places a restore may write. Anything else in an archive refuses the
# whole archive before a single byte is written.
_ALLOWED = (
    re.compile(rf"^{re.escape(SIDECAR_DIR)}/{_NAME}\.json(\.bak)?$"),
    re.compile(rf"^{re.escape(CADDY_CA)}/{_NAME}$"),
)

UNIT_NAMES = [pathlib.PurePosixPath(u).name for u in UNITS]


def allowed(rel: str) -> bool:
    parts = pathlib.PurePosixPath(rel).parts
    if not parts or rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
        return False
    return rel in UNITS or rel == CADDYFILE or any(r.match(rel) for r in _ALLOWED)


# ── backup ──────────────────────────────────────────────────────────────────

def _candidates(root: pathlib.Path) -> list[str]:
    out = []
    side = root / SIDECAR_DIR
    if side.is_dir():
        for p in sorted(side.iterdir()):
            if p.name.endswith((".json", ".json.bak")):
                out.append(f"{SIDECAR_DIR}/{p.name}")
    out += [u for u in UNITS if os.path.lexists(root / u)]
    if os.path.lexists(root / CADDYFILE):
        out.append(CADDYFILE)
    ca = root / CADDY_CA
    try:
        if ca.is_dir():
            out += [f"{CADDY_CA}/{p.name}" for p in sorted(ca.iterdir())]
    except PermissionError:
        out.append(CADDY_CA)          # reported as unreadable below
    return out


def _owner(st: os.stat_result) -> tuple[str, str]:
    try:
        user = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        user = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    return user, group


def _stable_read(path: pathlib.Path, is_json: bool, tries: int = 5) -> bytes:
    """Read a file the sidecar may be rewriting, and only accept a whole copy.

    Most of the sidecar's state is written to a temp file and renamed into
    place, so any single read is already whole -- but backend.json is written in
    place. Two identical consecutive reads (and, for JSON, one that parses) is
    the consistency check; there is no database here to snapshot.
    """
    last = None
    for _ in range(tries):
        data = path.read_bytes()
        if data == last:
            if is_json:
                json.loads(data)      # raises if it was caught mid-write
            return data
        last = data
    raise ValueError("kept changing while being read")


def _probe(cmd: list[str]) -> str | None:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 or r.stdout.strip() else None


def _git_head() -> str:
    try:
        head = (REPO / ".git" / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            return (REPO / ".git" / head[5:]).read_text().strip()[:12]
        return head[:12]
    except OSError:
        return "?"


def _notes(root: pathlib.Path, taken: list, units_enabled: dict, meta: dict,
           probe: bool) -> dict:
    """Facts a rebuild needs that aren't files: never a secret's value."""
    notes: dict = {"units_enabled": units_enabled,
                   "tailscale_serve_recorded": "tailscale-serve.txt" in meta,
                   "python": sys.version.split()[0]}
    for m, data in taken:
        if m["path"] == UNITS[0]:
            user = re.search(rb"^User=(\S+)", data, re.M)
            notes["sidecar_user"] = user.group(1).decode() if user else None
            notes["bridge_token_present"] = bool(
                re.search(rb"^Environment=RS485_BRIDGE_TOKEN=\S", data, re.M))
        elif m["path"] == f"{SIDECAR_DIR}/backend.json":
            try:
                notes["backend"] = json.loads(data).get("backend")
            except ValueError:
                pass
    if probe:
        node = _probe(["/opt/homebridge/bin/node", "-v"]) or _probe(["node", "-v"])
        caddy = _probe(["caddy", "version"])
        notes["node"] = node.strip() if node else None
        notes["caddy"] = caddy.split()[0] if caddy and caddy.split() else None
    return notes


def default_out() -> pathlib.Path:
    """The home of whoever ran sudo, not root's."""
    user = os.environ.get("SUDO_USER")
    if user and os.geteuid() == 0:
        try:
            return pathlib.Path(pwd.getpwnam(user).pw_dir)
        except KeyError:
            pass
    return pathlib.Path.home()


def backup(root: pathlib.Path, out_dir: pathlib.Path, stamp: str | None = None,
           probe: bool | None = None) -> pathlib.Path:
    probe = (str(root) == "/") if probe is None else probe
    stamp = stamp or dt.datetime.now().strftime("%Y%m%d-%H%M")
    out = out_dir / f"{PROJECT}-backup-{stamp}.tar.gz"
    if out.exists():
        raise SystemExit(f"{out} already exists - not overwriting a backup")

    taken: list[tuple[dict, bytes]] = []
    not_taken: list[dict] = []
    for rel in _candidates(root):
        path = root / rel
        try:
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("not a regular file")
            data = _stable_read(path, rel.endswith((".json", ".json.bak")))
        except PermissionError:
            not_taken.append({"path": rel, "reason": "not readable - run with sudo"})
            continue
        except (OSError, ValueError) as e:
            reason = "not valid JSON" if isinstance(e, json.JSONDecodeError) else str(e)
            not_taken.append({"path": rel, "reason": reason})
            continue
        owner, group = _owner(st)
        taken.append(({"path": rel, "size": len(data), "mode": oct(stat.S_IMODE(st.st_mode)),
                       "owner": owner, "group": group}, data))

    dirs = []
    for rel in TRACKED_DIRS:
        try:
            st = (root / rel).stat()
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            owner, group = _owner(st)
            dirs.append({"path": rel, "mode": oct(stat.S_IMODE(st.st_mode)),
                         "owner": owner, "group": group})

    meta: dict[str, str] = {}
    units_enabled: dict[str, str] = {}
    if probe:
        for unit in UNIT_NAMES + ["caddy.service"]:
            state = _probe(["systemctl", "is-enabled", unit])
            if state:
                units_enabled[unit] = state.strip()
        serve = _probe(["tailscale", "serve", "status"])
        if serve and serve.strip() and "No serve config" not in serve:
            meta["tailscale-serve.txt"] = serve

    if not taken:
        # Refuse rather than write an empty archive. Run on the wrong machine
        # (the pad, a laptop), or without sudo on one where every file is
        # restricted, this used to print "Archive: ..." over a backup holding
        # nothing -- the most dangerous possible result, because it looks like
        # cover. Found by running the runbook's own step on a machine with none
        # of this project's state.
        for n in not_taken:
            print(f"   NOT TAKEN /{n['path']}: {n['reason']}")
        where = "readable " if not_taken else ""
        hint = ("Is this the Homebridge host, and was it run with sudo?" if not_taken
                else "Is this the Homebridge host?")
        raise SystemExit(f"Nothing backed up: found none of this project's {where}state "
                         f"under {root}. {hint} No archive was written.")

    manifest = {
        "project": PROJECT,
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "host": socket.gethostname(),
        "root": str(root),
        "commit": _git_head(),
        "files": [m for m, _ in taken],
        "notes": _notes(root, taken, units_enabled, meta, probe),
        "dirs": dirs,
        "not_taken": not_taken,
        "units_enabled": units_enabled,
        "meta": sorted(meta),
    }

    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar:
        def add(name: str, data: bytes, mode: int) -> None:
            info = tarfile.TarInfo(f"{PROJECT}/{name}")
            info.size, info.mode, info.mtime = len(data), mode, int(dt.datetime.now().timestamp())
            info.uid = info.gid = 0
            info.uname = info.gname = ""      # ownership lives in the manifest
            tar.addfile(info, io.BytesIO(data))
        for m, data in taken:
            add(f"files/{m['path']}", data, int(m["mode"], 8))
        for name, text in meta.items():
            add(f"meta/{name}", text.encode(), 0o600)
        add(MANIFEST, json.dumps(manifest, indent=1).encode(), 0o600)

    sudo_uid, sudo_gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if os.geteuid() == 0 and sudo_uid and sudo_gid:
        os.chown(out, int(sudo_uid), int(sudo_gid))   # still 600, but readable by its owner

    print(f"Backed up {len(taken)} file(s) from {root}:")
    for m, _ in taken:
        print(f"   /{m['path']}  ({m['size']} bytes, {m['mode']}, {m['owner']}:{m['group']})")
    for n in not_taken:
        print(f"   NOT TAKEN /{n['path']}: {n['reason']}")
    if units_enabled:
        print("Recorded unit state: " + ", ".join(f"{u}={s}" for u, s in units_enabled.items()))
    if meta:
        print("Recorded for reference (not restored): " + ", ".join(sorted(meta)))
    # Say which secrets are actually in THIS archive -- named, never shown.
    held = []
    for m, data in taken:
        if m["path"] == CADDYFILE:
            held.append("the cockpit password hash")
        elif m["path"] == UNITS[0] and re.search(rb"^Environment=RS485_BRIDGE_TOKEN=\S", data, re.M):
            held.append("the bridge token")
        elif m["path"].startswith(CADDY_CA) and m["path"].endswith(".key"):
            held.append("Caddy's CA private key")
    held = sorted(set(held))
    print(f"Archive: {out}  ({out.stat().st_size} bytes, owner-only).")
    print(("It holds " + " and ".join(held) + ": keep" if held else "Keep")
          + " it off GitHub and out of chat, and copy it off the Pi.")
    if not_taken:
        print("Some files were not taken - see above.")
    return out


# ── restore ─────────────────────────────────────────────────────────────────

def _check(tar: tarfile.TarFile) -> tuple[list[tuple[tarfile.TarInfo, str]], dict, dict]:
    """Validate the WHOLE archive before anything is written."""
    files, meta, manifest = [], {}, None
    for m in tar.getmembers():
        name = m.name
        parts = pathlib.PurePosixPath(name).parts
        if (name.startswith("/") or not parts or parts[0] != PROJECT
                or any(p in ("", ".", "..") for p in parts)):
            raise SystemExit(f"refusing this archive: unexpected entry {name!r}")
        if m.isdir():
            continue
        if not m.isfile():
            raise SystemExit(f"refusing this archive: {name!r} is not a regular file")
        rest = "/".join(parts[1:])
        if rest == MANIFEST:
            manifest = json.load(tar.extractfile(m))
        elif len(parts) == 3 and parts[1] == "meta":
            meta[parts[2]] = m
        elif len(parts) > 2 and parts[1] == "files":
            rel = "/".join(parts[2:])
            if not allowed(rel):
                raise SystemExit(f"refusing this archive: /{rel} is outside what this "
                                 "project backs up")
            files.append((m, rel))
        else:
            raise SystemExit(f"refusing this archive: unexpected entry {name!r}")
    if manifest is None or manifest.get("project") != PROJECT:
        raise SystemExit("refusing this archive: no homebridge-prologic manifest")
    recorded = {f["path"]: f for f in manifest.get("files", [])}
    for _, rel in files:
        if rel not in recorded:
            raise SystemExit(f"refusing this archive: /{rel} is not in its manifest")
    return files, meta, manifest


def _ids(owner: str, group: str) -> tuple[int, int] | None:
    try:
        return pwd.getpwnam(owner).pw_uid, grp.getgrnam(group).gr_gid
    except KeyError:
        return None


def _escapes(root_real: pathlib.Path, target: pathlib.Path) -> bool:
    """True if the nearest existing folder above target resolves outside root.

    The archive's paths are already checked; this catches the system side --
    e.g. a parent folder that is a symlink to somewhere else.
    """
    p = target.parent
    while not p.exists():
        if p == p.parent or not p.parent.resolve().is_relative_to(root_real):
            return False       # nothing exists below root yet: it will all be created inside
        p = p.parent
    return not p.resolve().is_relative_to(root_real)


def _make_dirs(root: pathlib.Path, rel_dir: str, dirs: dict, as_root: bool) -> None:
    parts = pathlib.PurePosixPath(rel_dir).parts
    for i in range(1, len(parts) + 1):
        rel = "/".join(parts[:i])
        path = root / rel
        if path.is_dir():
            continue
        info = dirs.get(rel)
        mode = int(info["mode"], 8) & 0o777 if info else 0o755
        path.mkdir(mode=mode)
        if as_root and info:
            ids = _ids(info["owner"], info["group"])
            if ids:
                os.chown(path, *ids)
        os.chmod(path, mode)          # after chown: chown can clear mode bits


def restore(archive: pathlib.Path, root: pathlib.Path, dry_run: bool = False,
            force: bool = False) -> int:
    verb = "would " if dry_run else ""
    as_root = os.geteuid() == 0
    if not root.is_dir():
        raise SystemExit(f"{root} is not a folder - nothing to restore into")
    root_real = root.resolve()
    written = kept = 0
    skipped: list[str] = []
    with tarfile.open(archive, "r:gz") as tar:
        files, meta, manifest = _check(tar)
        recorded = {f["path"]: f for f in manifest["files"]}
        dirs = {d["path"]: d for d in manifest.get("dirs", [])}
        print(f"Archive from {manifest.get('host', '?')} at {manifest.get('created', '?')} "
              f"(repo {manifest.get('commit') or manifest.get('repo_commit', '?')}): "
              f"{len(files)} file(s).")
        if not as_root and not dry_run:
            print("   note: not running as root - owners are not applied (use sudo for real restores)")
        for m, rel in sorted(files, key=lambda x: x[1]):
            info = recorded[rel]
            target = root / rel
            mode = int(info["mode"], 8) & 0o777          # never restore setuid/setgid/sticky
            owner, group = info["owner"], info["group"]
            if _escapes(root_real, target):
                skipped.append(f"/{rel}: its folder leads outside {root} (a symlinked parent)")
                continue
            if target.is_symlink():
                skipped.append(f"/{rel}: is a symlink on this system - not writing through it")
                continue
            ids = _ids(owner, group)
            if ids is None:
                skipped.append(f"/{rel}: owner {owner}:{group} does not exist yet - install what "
                               "creates it (e.g. Caddy), then re-run")
                continue
            existed = target.exists()
            if existed and not force:
                print(f"   kept existing /{rel} (--force replaces it)")
                kept += 1
                continue
            print(f"   {verb}restore /{rel} ({m.size} bytes, {oct(mode)}, {owner}:{group})"
                  + (" replacing the existing file" if existed else ""))
            written += 1
            if dry_run:
                continue
            _make_dirs(root, str(pathlib.PurePosixPath(rel).parent), dirs, as_root)
            if existed:
                keep = target.with_name(target.name + ".pre-restore")
                if keep.exists():
                    keep = target.with_name(target.name + ".pre-restore-"
                                            + dt.datetime.now().strftime("%Y%m%d%H%M%S"))
                shutil.copy2(target, keep)
                print(f"      previous version kept as {keep}")
            tmp = target.with_name(f".{target.name}.restoring")
            if tmp.exists() or tmp.is_symlink():
                tmp.unlink()
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(fd, "wb") as f:
                f.write(tar.extractfile(m).read())
                # chown BEFORE chmod: chown clears setuid/setgid as a side effect,
                # which would otherwise hide whether the mask above is doing its job.
                if as_root:
                    os.fchown(f.fileno(), *ids)
                os.fchmod(f.fileno(), mode)
            os.replace(tmp, target)

    for s in skipped:
        print(f"   SKIPPED {s}")
    print(f"{'Dry run: would restore' if dry_run else 'Restored'} {written} file(s); "
          f"{kept} kept, {len(skipped)} skipped.")
    _next_steps(manifest, meta, kept, dry_run, archive)
    return 3 if skipped else 0


def _next_steps(manifest: dict, meta: dict, kept: int, dry_run: bool,
                archive: pathlib.Path) -> None:
    """End with the next command (the hop standard). deploy/install.sh does the
    rest -- the sidecar with the old unit's user and token, daemon-reload, the
    DNS watchdog, Caddy -- so only what install.sh can't know is listed here."""
    if "tailscale-serve.txt" in meta:
        print("Note: the old system had a `tailscale serve` config (the cockpit's remote "
              "access). It lives in Tailscale's state, not on disk, so re-create it. "
              f"See what it was with:\n   tar -xOzf {archive} {PROJECT}/meta/tailscale-serve.txt")
    not_taken = manifest.get("not_taken", [])
    if not_taken:
        print("Note: the backup itself did not capture: "
              + ", ".join("/" + n["path"] for n in not_taken))
    if dry_run:
        # The real run: with --force only if something is already there (on a
        # fresh card, that is Caddy's default Caddyfile).
        print(f"Next: deploy/restore.sh {archive}" + (" --force" if kept else ""))
    else:
        print("Next: deploy/install.sh")


# ── cli ─────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup", help=f"write <out>/{PROJECT}-backup-<date>.tar.gz")
    b.add_argument("--out", type=pathlib.Path, default=None,
                   help="folder (default: the home of the user who ran sudo)")
    r = sub.add_parser("restore", help="put a backup back on a fresh install")
    r.add_argument("archive", type=pathlib.Path)
    r.add_argument("--dry-run", action="store_true", help="say what would happen, change nothing")
    r.add_argument("--force", action="store_true",
                   help="replace files already there (old ones kept as .pre-restore)")
    for p in (b, r):
        p.add_argument("--root", type=pathlib.Path, default=pathlib.Path("/"),
                       help="filesystem root to read/write (default /; tests use a temp dir)")
    args = ap.parse_args(argv)
    if args.cmd == "backup":
        backup(args.root, args.out or default_out())
        return 0
    return restore(args.archive, args.root, dry_run=args.dry_run, force=args.force)


if __name__ == "__main__":
    sys.exit(main())
