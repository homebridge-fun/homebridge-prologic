"""deploy/hop-prereqs.sh and deploy/check-hop.sh: the new-hop section's scripts.

Both act on a real Homebridge host (apt, systemd, Caddy, Tailscale), so CI
cannot run them end to end. What it can pin: they parse, they refuse to act
without root, and the prereqs dry run previews without changing anything --
the parts that would otherwise break silently between reimages, which are
years apart.
"""
import os
import pathlib
import shutil
import subprocess

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
PREREQS = REPO / "deploy" / "hop-prereqs.sh"
CHECK = REPO / "deploy" / "check-hop.sh"


def run(*args):
    return subprocess.run(["bash", *map(str, args)], capture_output=True, text=True)


@pytest.mark.parametrize("script", [PREREQS, CHECK])
def test_scripts_parse(script):
    assert run("-n", script).returncode == 0


@pytest.mark.parametrize("script", [PREREQS, CHECK])
def test_scripts_are_executable(script):
    assert os.access(script, os.X_OK), f"{script.name} lost its executable bit"


@pytest.mark.skipif(os.geteuid() == 0, reason="checks the unprivileged refusal")
def test_prereqs_refuses_to_install_without_root():
    r = run(PREREQS)
    assert r.returncode == 1 and "sudo" in r.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="checks the unprivileged refusal")
def test_check_refuses_without_root():
    r = run(CHECK)
    assert r.returncode == 1 and "sudo" in r.stderr


@pytest.mark.skipif(shutil.which("dpkg-query") is None, reason="needs a Debian-family system")
def test_prereqs_dry_run_previews_and_changes_nothing():
    r = run(PREREQS, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "Dry run: nothing was changed." in r.stdout
    # Every action is a preview, never an actual apt or curl invocation.
    for line in r.stdout.splitlines():
        if "apt-get" in line:
            assert line.strip().startswith("would run:"), line
    assert "Caddy" in r.stdout


def test_prereqs_rejects_unknown_arguments():
    r = run(PREREQS, "--frobnicate")
    assert r.returncode == 2
