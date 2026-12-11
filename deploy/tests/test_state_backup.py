"""deploy/state_backup.py: the HOP's state survives a reimage, and a restore never clobbers.

Everything runs against a temporary root (--root), so these work unprivileged in
CI and as root alike. Ownership is recorded and checked by name; actually
changing it needs root, which the real restore runs as.
"""
import importlib.util
import io
import json
import os
import pathlib
import stat
import subprocess
import tarfile

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
TOOL = REPO / "deploy" / "state_backup.py"
spec = importlib.util.spec_from_file_location("state_backup", TOOL)
sb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sb)

P = sb.PROJECT
# Planted in every place a real secret lives. None may ever reach the output.
SECRETS = ("ZZHASHZZ", "ZZTOKENZZ", "ZZCAKEYZZ", "ZZHOSTZZ")


def mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


def write(p, text, m=0o644):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    os.chmod(p, m)


@pytest.fixture
def old(tmp_path):
    """A HOP as it is today: sidecar state, installer-owned files, units, Caddy."""
    r = tmp_path / "old"
    side = r / "opt/pool-sidecar"
    write(side / "backend.json", json.dumps({"backend": "rs485bridge",
                                            "rs485bridge_host": "pool.ZZHOSTZZ.ts.net"}))
    write(side / "temp_history.json", "[[1, 80]]")
    write(side / "temp_history.json.bak", "[]")
    write(side / "frame_shapes.json", "{}")
    write(side / "state_cache.json", "{}")
    write(side / "fault_candidates.json", "{}")
    # Installer-provided: must NOT be backed up -- install.sh puts them back.
    write(side / "pool_service.py", "print('code')")
    write(side / "requirements.txt", "flask")
    write(side / "web/index.html", "<html>")
    write(side / "venv/bin/python", "junk")
    write(side / "backend.json.tmp", "{half")          # a write in flight
    write(r / "etc/systemd/system/pool-sidecar.service",
          "[Service]\nUser=greg\nEnvironment=RS485_BRIDGE_TOKEN=ZZTOKENZZ\n")
    write(r / "etc/systemd/system/pool-dnswatch.service", "[Service]\n")
    write(r / "etc/systemd/system/pool-dnswatch.timer", "[Timer]\n")
    write(r / "etc/systemd/system/unrelated.service", "[Service]\n")
    write(r / "etc/caddy/Caddyfile", "basic_auth {\n greg $2a$14$ZZHASHZZ\n}\n", 0o640)
    write(r / sb.CADDY_CA / "root.key", "-----BEGIN EC PRIVATE KEY----- ZZCAKEYZZ", 0o600)
    write(r / sb.CADDY_CA / "root.crt", "cert")
    return r


def fresh(tmp_path, name="new"):
    r = tmp_path / name
    r.mkdir()
    return r


def names(arc):
    with tarfile.open(arc) as t:
        return t.getnames()


def assert_no_secrets(text):
    for s in SECRETS:
        assert s not in text, f"secret {s} leaked into the output"


# ── backup ──────────────────────────────────────────────────────────────────

def test_backup_takes_state_and_leaves_installer_files(old, tmp_path, capsys):
    arc = sb.backup(old, tmp_path, stamp="t", probe=False)
    assert arc.name == f"{P}-backup-t.tar.gz"
    assert mode(arc) == 0o600
    got = {n for n in names(arc) if "/files/" in n}
    want = {f"{P}/files/{rel}" for rel in (
        "opt/pool-sidecar/backend.json", "opt/pool-sidecar/temp_history.json",
        "opt/pool-sidecar/temp_history.json.bak", "opt/pool-sidecar/frame_shapes.json",
        "opt/pool-sidecar/state_cache.json", "opt/pool-sidecar/fault_candidates.json",
        "etc/systemd/system/pool-sidecar.service", "etc/systemd/system/pool-dnswatch.service",
        "etc/systemd/system/pool-dnswatch.timer", "etc/caddy/Caddyfile",
        f"{sb.CADDY_CA}/root.key", f"{sb.CADDY_CA}/root.crt")}
    assert got == want
    assert f"{P}/{sb.MANIFEST}" in names(arc)
    assert_no_secrets(capsys.readouterr().out)


def test_backup_changes_nothing_on_the_live_system(old, tmp_path):
    before = {p: (p.read_bytes(), mode(p)) for p in old.rglob("*") if p.is_file()}
    sb.backup(old, tmp_path, stamp="ro", probe=False)
    after = {p: (p.read_bytes(), mode(p)) for p in old.rglob("*") if p.is_file()}
    assert before == after


def test_a_half_written_json_is_reported_not_archived(old, tmp_path, capsys):
    # backend.json is written in place; a copy caught mid-write must never be
    # archived as if it were the state.
    (old / "opt/pool-sidecar/backend.json").write_text('{"backend": "rs48')
    arc = sb.backup(old, tmp_path, stamp="torn", probe=False)
    assert f"{P}/files/opt/pool-sidecar/backend.json" not in names(arc)
    out = capsys.readouterr().out
    assert "NOT TAKEN /opt/pool-sidecar/backend.json" in out


def test_refuses_to_write_an_empty_backup(tmp_path):
    # Run on a machine with none of this project's state (the wrong host, or a
    # checkout that isn't the hop), it used to write an archive holding nothing
    # and announce it -- a backup that looks like cover and protects nothing.
    empty = fresh(tmp_path, "not-the-hop")
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(SystemExit, match="Nothing backed up.*Is this the Homebridge host"):
        sb.backup(empty, out, stamp="e", probe=False)
    assert list(out.iterdir()) == []                    # no archive, not even an empty one


def test_secrets_warning_names_only_what_the_archive_holds(old, tmp_path, capsys):
    sb.backup(old, tmp_path, stamp="all", probe=False)
    out = capsys.readouterr().out
    for held in ("the cockpit password hash", "the bridge token", "Caddy's CA private key"):
        assert held in out
    assert_no_secrets(out)

    # Without a Caddyfile, a token or a CA, it must not claim to hold them.
    for rel in ("etc/caddy/Caddyfile", "etc/systemd/system/pool-sidecar.service"):
        (old / rel).unlink()
    for p in (old / sb.CADDY_CA).iterdir():
        p.unlink()
    sb.backup(old, tmp_path, stamp="none", probe=False)
    out = capsys.readouterr().out
    assert "password hash" not in out and "token" not in out and "CA private key" not in out
    assert "copy it off the Pi" in out


def test_never_overwrites_an_existing_backup(old, tmp_path):
    sb.backup(old, tmp_path, stamp="same", probe=False)
    with pytest.raises(SystemExit):
        sb.backup(old, tmp_path, stamp="same", probe=False)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_files_are_named_not_silently_dropped(old, tmp_path, capsys):
    os.chmod(old / "etc/caddy/Caddyfile", 0)
    try:
        sb.backup(old, tmp_path, stamp="perm", probe=False)
    finally:
        os.chmod(old / "etc/caddy/Caddyfile", 0o640)
    assert "NOT TAKEN /etc/caddy/Caddyfile: not readable - run with sudo" in capsys.readouterr().out


# ── restore ─────────────────────────────────────────────────────────────────

def test_round_trip_to_a_fresh_install(old, tmp_path, capsys):
    arc = sb.backup(old, tmp_path, stamp="rt", probe=False)
    new = fresh(tmp_path)
    assert sb.restore(arc, new) == 0
    for rel in ("opt/pool-sidecar/backend.json", "opt/pool-sidecar/temp_history.json",
                "etc/systemd/system/pool-sidecar.service", "etc/caddy/Caddyfile",
                f"{sb.CADDY_CA}/root.key"):
        assert (new / rel).read_bytes() == (old / rel).read_bytes(), rel
        assert mode(new / rel) == mode(old / rel), rel
    assert mode(new / "etc/caddy/Caddyfile") == 0o640
    assert mode(new / sb.CADDY_CA / "root.key") == 0o600
    assert not (new / "opt/pool-sidecar/pool_service.py").exists()
    assert not (new / "etc/systemd/system/unrelated.service").exists()
    assert_no_secrets(capsys.readouterr().out)


def test_restore_ends_by_printing_the_next_command(old, tmp_path, capsys):
    # The hop standard: restore's last line is the next command to run.
    arc = sb.backup(old, tmp_path, stamp="ns", probe=False)
    new = fresh(tmp_path)
    capsys.readouterr()
    sb.restore(arc, new, dry_run=True)
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"Next: deploy/restore.sh {arc}"

    write(new / "etc/caddy/Caddyfile", "package default\n")     # what a fresh card has
    sb.restore(arc, new, dry_run=True)
    assert capsys.readouterr().out.strip().splitlines()[-1] == \
        f"Next: deploy/restore.sh {arc} --force"

    sb.restore(arc, new, force=True)
    out = capsys.readouterr().out
    assert out.strip().splitlines()[-1] == "Next: deploy/install.sh"
    assert_no_secrets(out)


def test_manifest_notes_say_what_a_rebuild_needs_and_never_the_token(old, tmp_path):
    # install.sh needs the old sidecar's user and whether there was a bridge
    # token; the manifest records both as facts -- and must never hold the
    # token itself, because a manifest is the part people read.
    arc = sb.backup(old, tmp_path, stamp="n", probe=False)
    with tarfile.open(arc) as t:
        raw = t.extractfile(f"{P}/{sb.MANIFEST}").read().decode()
    man = json.loads(raw)
    for key in ("project", "created", "host", "commit", "files", "notes"):
        assert key in man, key
    assert all({"path", "mode", "owner", "size"} <= set(f) for f in man["files"])
    assert man["notes"]["sidecar_user"] == "greg"
    assert man["notes"]["bridge_token_present"] is True
    assert man["notes"]["backend"] == "rs485bridge"
    assert_no_secrets(raw)


def test_restore_keeps_existing_files_unless_forced(old, tmp_path):
    arc = sb.backup(old, tmp_path, stamp="k", probe=False)
    new = fresh(tmp_path)
    write(new / "etc/caddy/Caddyfile", "package default\n")
    assert sb.restore(arc, new) == 0
    assert (new / "etc/caddy/Caddyfile").read_text() == "package default\n"
    assert (new / "opt/pool-sidecar/backend.json").exists()      # the rest still restored

    sb.restore(arc, new, force=True)
    assert (new / "etc/caddy/Caddyfile").read_bytes() == (old / "etc/caddy/Caddyfile").read_bytes()
    assert (new / "etc/caddy/Caddyfile.pre-restore").read_text() == "package default\n"


def test_dry_run_changes_nothing(old, tmp_path, capsys):
    arc = sb.backup(old, tmp_path, stamp="d", probe=False)
    new = fresh(tmp_path)
    capsys.readouterr()
    assert sb.restore(arc, new, dry_run=True) == 0
    assert list(new.iterdir()) == []
    out = capsys.readouterr().out
    assert "would restore /etc/caddy/Caddyfile" in out
    assert_no_secrets(out)


def _tamper(arc, edit_manifest=None, extra=()):
    """Rewrite an archive: optionally edit its manifest, optionally add members."""
    out = arc.with_name("tampered.tar.gz")
    with tarfile.open(arc) as src, tarfile.open(out, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read() if m.isfile() else None
            if m.name.endswith(sb.MANIFEST) and edit_manifest:
                man = json.loads(data)
                edit_manifest(man)
                data = json.dumps(man).encode()
                m.size = len(data)
            dst.addfile(m, io.BytesIO(data) if data is not None else None)
        for info, data in extra:
            dst.addfile(info, io.BytesIO(data) if data is not None else None)
    return out


def test_a_missing_owner_skips_the_file_instead_of_leaving_it_root_owned(old, tmp_path, capsys):
    arc = sb.backup(old, tmp_path, stamp="o", probe=False)

    def caddy_not_installed(man):
        for f in man["files"]:
            if f["path"] == "etc/caddy/Caddyfile":
                f["group"] = "no-such-group-hbp"
    bad = _tamper(arc, caddy_not_installed)
    new = fresh(tmp_path)
    assert sb.restore(bad, new) == 3
    assert not (new / "etc/caddy/Caddyfile").exists()
    assert (new / "opt/pool-sidecar/backend.json").exists()
    assert "SKIPPED /etc/caddy/Caddyfile: owner" in capsys.readouterr().out


def test_setuid_bits_are_never_restored(old, tmp_path):
    arc = sb.backup(old, tmp_path, stamp="s", probe=False)

    def setuid(man):
        for f in man["files"]:
            if f["path"] == "opt/pool-sidecar/backend.json":
                f["mode"] = "0o4755"
    new = fresh(tmp_path)
    sb.restore(_tamper(arc, setuid), new)
    assert mode(new / "opt/pool-sidecar/backend.json") == 0o755


def test_does_not_write_through_a_symlinked_folder(old, tmp_path):
    arc = sb.backup(old, tmp_path, stamp="l", probe=False)
    new = fresh(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (new / "opt").mkdir()
    (new / "opt/pool-sidecar").symlink_to(elsewhere)
    assert sb.restore(arc, new) == 3
    assert list(elsewhere.iterdir()) == []


BAD_NAMES = [
    "../escape.txt",
    "/etc/evil",
    f"{P}/../../escape",
    "other/file",
    f"{P}/files/etc/passwd",
    f"{P}/files/etc/systemd/system/evil.service",
    f"{P}/files/opt/pool-sidecar/../../etc/shadow",
    f"{P}/files/opt/pool-sidecar/sub/x.json",
    f"{P}/files/opt/pool-sidecar/pool_service.py",
    f"{P}/elsewhere/x",
]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_refuses_archives_that_point_outside_its_own_folders(old, tmp_path, name):
    arc = sb.backup(old, tmp_path, stamp="p", probe=False)
    info = tarfile.TarInfo(name)
    info.size = 1
    # List the bad entry in the manifest too, as a deliberately crafted archive
    # would. Otherwise "not in its manifest" refuses it first and the path
    # allow-list itself is never exercised -- which is what an earlier version
    # of this test did, passing even with the allow-list removed.
    prefix = f"{P}/files/"
    rel = name[len(prefix):] if name.startswith(prefix) else None

    def listed(man):
        if rel is not None:
            man["files"].append({"path": rel, "size": 1, "mode": "0o644",
                                 "owner": "root", "group": "root"})
    bad = _tamper(arc, listed, extra=[(info, b"x")])
    new = fresh(tmp_path)
    with pytest.raises(SystemExit, match="refusing this archive"):
        sb.restore(bad, new)
    assert list(new.iterdir()) == []                  # refused BEFORE writing anything
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE])
def test_refuses_links_and_devices(old, tmp_path, kind):
    arc = sb.backup(old, tmp_path, stamp="k", probe=False)
    info = tarfile.TarInfo(f"{P}/files/etc/caddy/Caddyfile")
    info.type = kind
    info.linkname = "/etc/shadow"
    bad = _tamper(arc, extra=[(info, None)])
    with pytest.raises(SystemExit, match="refusing this archive"):
        sb.restore(bad, fresh(tmp_path))


def test_refuses_a_file_its_manifest_does_not_list(old, tmp_path):
    arc = sb.backup(old, tmp_path, stamp="m", probe=False)

    def forget(man):
        man["files"] = [f for f in man["files"] if not f["path"].endswith("Caddyfile")]
    with pytest.raises(SystemExit, match="not in its manifest"):
        sb.restore(_tamper(arc, forget), fresh(tmp_path))


def test_refuses_an_archive_from_another_project(old, tmp_path):
    arc = tmp_path / "bedjet.tar.gz"
    with tarfile.open(arc, "w:gz") as t:
        info = tarfile.TarInfo("bedjet/secrets.yaml")
        info.size = 1
        t.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(SystemExit):
        sb.restore(arc, fresh(tmp_path))


# ── the wrappers, as they will be run on a fresh OS ─────────────────────────

def test_shell_wrappers_run_on_a_plain_python(old, tmp_path):
    # The wrappers elevate themselves on a real system (the hop standard: run
    # as greg, never with sudo in front) -- but never for a temporary --root.
    # A fake sudo that fails proves it.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "sudo").write_text("#!/bin/sh\nexit 97\n")
    (bindir / "sudo").chmod(0o755)
    env = {**os.environ, "PYTHONPATH": "", "PATH": f"{bindir}:{os.environ['PATH']}"}
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    b = subprocess.run([str(REPO / "deploy/backup.sh"), "--root", str(old), "--out", str(out_dir)],
                       capture_output=True, text=True, env=env, check=True)
    arc = next(out_dir.glob(f"{P}-backup-*.tar.gz"))
    new = fresh(tmp_path)
    d = subprocess.run([str(REPO / "deploy/restore.sh"), str(arc), "--root", str(new), "--dry-run"],
                       capture_output=True, text=True, env=env, check=True)
    assert list(new.iterdir()) == []
    r = subprocess.run([str(REPO / "deploy/restore.sh"), str(arc), "--root", str(new)],
                       capture_output=True, text=True, env=env, check=True)
    assert (new / "etc/caddy/Caddyfile").exists()
    for p in (b, d, r):
        assert_no_secrets(p.stdout + p.stderr)
