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
import json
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


@pytest.fixture
def fakes(tmp_path):
    """A bin dir that goes first on PATH, for stand-ins (ss, node, sudo)."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir()

    def put(name, body):
        f = bindir / name
        f.write_text("#!/bin/sh\n" + body)
        f.chmod(0o755)
        return f

    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    return env, put


def ss_listing(*names):
    """What `ss -Hltnp 'sport = :80'` prints with these processes on port 80
    (no names at all: what it shows a non-root user for another user's process)."""
    if not names:
        return "echo 'LISTEN 0 511 0.0.0.0:80 0.0.0.0:*'\n"
    users = ",".join(f'(\\"{n}\\",pid={100 + i},fd=6)' for i, n in enumerate(names))
    return f'echo "LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:({users})"\n'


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


# ── prereqs.sh: what a fresh Homebridge image gets wrong ────────────────────
# Both found on the reimaged hop (Homebridge image 2.0.28, Trixie): the image
# enables nginx on port 80, so Caddy couldn't start, and it ships Node 26.

needs_debian = pytest.mark.skipif(shutil.which("dpkg-query") is None,
                                  reason="needs a Debian-family system")


def _prereqs(no_root, fakes, ss_body, node_version="v24.1.0"):
    env, log = no_root
    fenv, put = fakes
    put("ss", ss_body)
    node = put("node-hb", f"echo {node_version}\n")
    env = {**env, "PATH": f"{fenv['PATH'].split(':')[0]}:{env['PATH']}",
           "PREREQS_HB_NODE": str(node)}
    r = run("prereqs.sh", "--dry-run", env=env)
    assert r.returncode == 0, r.stderr
    assert not log.exists(), "prereqs.sh --dry-run called sudo"
    return r.stdout


@needs_debian
def test_prereqs_names_what_holds_port_80_and_how_to_free_it(no_root, fakes):
    out = _prereqs(no_root, fakes, ss_listing("nginx", "nginx"))
    assert "Fix first:" in out
    assert "Port 80 is held by nginx, so Caddy" in out   # named once, not once per worker
    assert "sudo systemctl disable --now nginx" in out
    assert "not installed until port 80 is free" in out


@needs_debian
@pytest.mark.parametrize("ss_body, expect", [
    ("true\n", "   free"),
    (ss_listing("caddy"), "   Caddy has it"),
    # As greg, ss hides the names of caddy's sockets: a dry run must not call
    # that a conflict on a hop that is working.
    (ss_listing(), "can't name without root"),
])
def test_prereqs_is_quiet_when_port_80_is_fine(no_root, fakes, ss_body, expect):
    out = _prereqs(no_root, fakes, ss_body)
    assert expect in out
    assert "Fix first:" not in out


@needs_debian
def test_prereqs_names_the_node_fix(no_root, fakes):
    out = _prereqs(no_root, fakes, "true\n", node_version="v26.0.1")
    assert "Homebridge runs Node 26" in out
    assert "sudo hb-service update-node 24" in out
    assert "Node 24" in _prereqs(no_root, fakes, "true\n", node_version="v24.11.0")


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


def test_install_records_the_plugin_rather_than_bare_linking_it():
    # CI has no Homebridge, so the plugin step can't run here; it was tested
    # against real npm 10 and 11. This pins the decisions that test rested on.
    # A bare `ln -s` isn't in Homebridge's package.json, so the next npm run
    # there -- another plugin's install, the Homebridge UI restore -- prunes it.
    src = (D / "install.sh").read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert "ln -s" not in code
    assert 'install --install-links=false "$REPO"' in code
    # ...and it asks npm what that run would prune before letting it run.
    assert code.index("prune --dry-run") < code.index('install --install-links=false "$REPO"')
    # `hb-service add` installs name@version from the registry and rejects a path.
    assert "hb-service add" not in code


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


# ── check.sh: the plugin must be recorded, not only linked ──────────────────

def _plugin_lines(env, hb_dir):
    r = run("check.sh", env={**env, "CHECK_HB_DIR": str(hb_dir)})
    return [ln for ln in r.stdout.splitlines() if "package.json" in ln]


def _homebridge_dir(tmp_path, deps):
    hb = tmp_path / "homebridge"
    (hb / "node_modules").mkdir(parents=True)
    (hb / "node_modules" / "homebridge-prologic").symlink_to(REPO)
    if deps is not None:
        (hb / "package.json").write_text(json.dumps({"dependencies": deps}))
    return hb


def test_check_passes_when_package_json_records_this_checkout(no_root, tmp_path):
    env, _ = no_root
    # What npm writes: a path relative to Homebridge's folder.
    spec = "file:" + os.path.relpath(REPO, tmp_path / "homebridge")
    lines = _plugin_lines(env, _homebridge_dir(tmp_path, {"homebridge-prologic": spec}))
    assert any(ln.startswith("PASS") and "records the plugin" in ln for ln in lines), lines


@pytest.mark.parametrize("deps, expect", [
    # How 0.10.3 left it: linked, unrecorded -- the next npm run removes it.
    ({"homebridge-other": "^1.0.0"}, "FAIL  Homebridge's package.json doesn't record the plugin"),
    ({"homebridge-prologic": "^0.10.0"}, "FAIL  Homebridge's package.json takes homebridge-prologic from somewhere other"),
    ({"homebridge-prologic": "file:/somewhere/else"}, "FAIL  Homebridge's package.json takes homebridge-prologic from somewhere other"),
    # Points at this checkout, but isn't a file: dependency npm keeps (yarn's form).
    ({"homebridge-prologic": "link:{rel}"}, "FAIL  Homebridge's package.json takes homebridge-prologic from somewhere other"),
    (None, "WARN  Homebridge has no package.json yet"),
])
def test_check_flags_a_plugin_package_json_doesnt_record(no_root, tmp_path, deps, expect):
    env, _ = no_root
    rel = os.path.relpath(REPO, tmp_path / "homebridge")
    deps = deps and {k: v.replace("{rel}", rel) for k, v in deps.items()}
    lines = _plugin_lines(env, _homebridge_dir(tmp_path, deps))
    assert any(ln.startswith(expect) for ln in lines), lines


@pytest.mark.skipif(subprocess.run(["systemctl", "is-active", "--quiet", "caddy"],
                                   capture_output=True).returncode == 0
                    if shutil.which("systemctl") else False,
                    reason="caddy is running here, so there's no port-80 conflict to name")
def test_check_names_what_holds_port_80_when_caddy_is_down(fakes):
    env, put = fakes
    put("ss", ss_listing("nginx"))
    # A sudo that just runs the command, so `sudo -n ss` reaches the fake ss.
    put("sudo", 'while [ $# -gt 0 ]; do case "$1" in -n|-H) shift;; -u) shift 2;; *) break;; esac; done\nexec "$@"\n')
    r = run("check.sh", env=env)
    assert any(ln.startswith("FAIL  caddy is not running: port 80 is held by nginx")
               and "sudo systemctl disable --now nginx" in ln
               for ln in r.stdout.splitlines()), r.stdout
