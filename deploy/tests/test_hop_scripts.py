"""The hop standard's five scripts: prereqs.sh, install.sh, check.sh, and the
backup.sh / restore.sh wrappers (their logic is tested in test_state_backup.py).

These act on a real Homebridge host -- apt, systemd, Caddy, Tailscale -- so CI
cannot run them end to end. What it pins is what would otherwise rot between
reimages that are years apart: they parse, they keep their names and flags,
--help and --dry-run never reach for root, and check.sh exits non-zero on a
FAIL (the standard requires both).

A fake `sudo` goes first on PATH and records every call, so "never needed root
for this" is a checked fact rather than a hope.
"""
import os
import pathlib
import re
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
D = REPO / "deploy"
FIVE = ["backup.sh", "prereqs.sh", "restore.sh", "install.sh", "check.sh"]


@pytest.fixture
def no_root(tmp_path):
    """PATH with a `sudo` that records its use and fails."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "sudo.log"
    fake = bindir / "sudo"
    fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\nexit 97\n')
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    return env, log


def run(script, *args, env=None):
    return subprocess.run([str(D / script), *map(str, args)],
                          capture_output=True, text=True, env=env)


@pytest.mark.parametrize("script", FIVE)
def test_the_five_scripts_exist_parse_and_are_executable(script):
    assert (D / script).exists(), f"the hop standard requires deploy/{script}"
    assert os.access(D / script, os.X_OK), f"{script} lost its executable bit"
    assert subprocess.run(["bash", "-n", str(D / script)]).returncode == 0


@pytest.mark.parametrize("script", FIVE)
def test_help_works_without_root(script, no_root):
    env, log = no_root
    r = run(script, "--help", env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip()
    assert not log.exists(), f"{script} --help called sudo"


@pytest.mark.skipif(shutil.which("dpkg-query") is None, reason="needs a Debian-family system")
def test_prereqs_dry_run_only_previews(no_root):
    env, log = no_root
    r = run("prereqs.sh", "--dry-run", env=env)
    assert r.returncode == 0, r.stderr
    assert "Dry run: nothing was changed." in r.stdout
    for line in r.stdout.splitlines():
        if "apt-get" in line:
            assert line.strip().startswith("would run:"), line
    assert not log.exists(), "prereqs.sh --dry-run called sudo"


@pytest.mark.parametrize("script", ["prereqs.sh", "install.sh", "check.sh"])
def test_unknown_arguments_are_refused(script):
    assert run(script, "--frobnicate").returncode == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="as root it refuses for a different reason")
def test_install_refuses_without_restored_state(no_root):
    # CI has no /opt/pool-sidecar: install.sh must stop and say what to do,
    # not install a guessed configuration.
    env, _ = no_root
    r = run("install.sh", env=env)
    assert r.returncode == 1
    assert "run deploy/restore.sh first" in r.stderr


def test_install_refuses_to_run_as_root_owned_user():
    if os.geteuid() != 0:
        pytest.skip("checks the as-root refusal")
    env = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
    r = run("install.sh", env=env)
    if "run this as greg" not in r.stderr:
        # A restored unit on this machine names a real user: nothing to check.
        pytest.skip("a restored unit names the sidecar user here")
    assert r.returncode == 1


def test_check_exits_non_zero_on_a_fail(no_root):
    # Nothing of the hop exists on a CI runner, so some items must FAIL -- and
    # the standard requires a FAIL to make check.sh exit non-zero.
    env, _ = no_root
    r = run("check.sh", env=env)
    assert r.returncode != 0
    items = [ln for ln in r.stdout.splitlines() if re.match(r"^(PASS|WARN|FAIL)\b", ln)]
    assert items, r.stdout
    assert any(ln.startswith("FAIL") for ln in items)
    for ln in items:
        assert re.match(r"^(PASS|WARN|FAIL)  \S", ln), f"not one item with a reason: {ln!r}"
    assert re.search(r"\d+ passed, \d+ warnings, \d+ failed\.", r.stdout)


def test_check_prints_no_secret(no_root, tmp_path):
    env, _ = no_root
    r = run("check.sh", env=env)
    assert "$2a$" not in r.stdout + r.stderr          # a bcrypt hash would start so


# ── check.sh: the Caddyfile holds the password hash ─────────────────────────

def _caddy_lines(env, path):
    r = run("check.sh", env={**env, "CHECK_CADDYFILE": str(path)})
    # The missing-file line names the path itself, not the word "Caddyfile".
    return [ln for ln in r.stdout.splitlines() if "Caddyfile" in ln or str(path) in ln]


def test_check_warns_when_the_caddyfile_is_world_readable(no_root, tmp_path):
    # Found on the real hop: restore faithfully kept a 0644 Caddyfile, so any
    # local user could read the cockpit password's hash. Worth a WARN, with the fix.
    env, _ = no_root
    cf = tmp_path / "Caddyfile"
    cf.write_text("basic_auth {\n greg $2a$14$NOTAREALHASH\n}\n")
    cf.chmod(0o644)
    lines = _caddy_lines(env, cf)
    assert any(ln.startswith("WARN") and "readable by every local user" in ln
               and "deploy/install.sh sets root:caddy 0640" in ln for ln in lines), lines

    cf.chmod(0o640)
    lines = _caddy_lines(env, cf)
    assert any(ln.startswith("PASS") and "not readable by every local user" in ln
               for ln in lines), lines
    assert not any("readable by every local user and holds" in ln for ln in lines)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read it, so there is nothing to misreport")
def test_check_doesnt_call_an_unreadable_caddyfile_missing(no_root, tmp_path):
    # Without sudo it can't read the contents -- that must not be reported as
    # the file being absent, which sends someone off to reinstall Caddy.
    env, _ = no_root
    cf = tmp_path / "Caddyfile"
    cf.write_text("x")
    cf.chmod(0o640)
    lines = _caddy_lines(env, cf)
    assert not any("is missing" in ln for ln in lines), lines
    assert any("couldn't read the Caddyfile" in ln for ln in lines), lines


def test_check_fails_on_a_missing_caddyfile(no_root, tmp_path):
    env, _ = no_root
    lines = _caddy_lines(env, tmp_path / "nope")
    assert any(ln.startswith("FAIL") and "is missing" in ln for ln in lines), lines
