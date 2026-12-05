"""deploy/release.sh, its system commands replaced by stubs: switch, refuse, fail fast, return."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "deploy" / "release.sh"
UNITS = (
    "vagent.service",
    "vagent-prune.service",
    "vagent-prune.timer",
    "vagent-db-backup.service",
    "vagent-db-backup.timer",
    "vagent-catalog.service",
    "vagent-catalog.timer",
)


def stub(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


def release(tmp: Path, name: str) -> Path:
    folder = tmp / "releases" / name
    (folder / "deploy").mkdir(parents=True)
    stub(folder / "deploy", "install.sh", "exit 0\n")
    for unit in UNITS:
        (folder / "deploy" / unit).write_text("[Unit]\n", encoding="utf-8")
    return folder


def run(tmp: Path, target: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """The stub service is ready unless the live release is named "bad" or the drill is on;
    the stub preflight refuses a release named "refused"."""
    bin_dir, units, etc = tmp / "bin", tmp / "units", tmp / "etc"
    for d in (bin_dir, units, etc):
        d.mkdir(exist_ok=True)
    broken = f"[[ $(readlink {tmp}/current) == */bad || -f {etc}/drill.env ]]"
    stub(
        bin_dir,
        "systemctl",
        f"""echo "$*" >> {tmp}/systemctl.log
if [[ $1 == show ]]; then
  case $4 in NRestarts) echo 0 ;; ActiveState) {broken} && echo failed || echo active ;;
             Result) {broken} && echo exit-code || echo success ;; esac
fi
""",
    )
    stub(bin_dir, "curl", f"{broken} && exit 7 || exit 0\n")
    stub(bin_dir, "systemd-run", '[[ "$*" != */refused/* ]]\n')
    stub(bin_dir, "chown", f'echo "$*" >> {tmp}/chown.log\n')
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "VAGENT_HOME": str(tmp),
        "VAGENT_ETC": str(etc),
        "SYSTEMD_UNIT_DIR": str(units),
        "VAGENT_BACKUP_DIR": str(tmp / "backups"),
        "READY_WAIT_S": "20",
    }
    return subprocess.run(
        [str(SCRIPT), str(target), *args], env=env, capture_output=True, text=True, timeout=60
    )


def test_a_good_release_becomes_current_with_its_units(tmp_path: Path) -> None:
    good = release(tmp_path, "good")
    result = run(tmp_path, good)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "current").resolve() == good
    assert all((tmp_path / "units" / u).exists() for u in UNITS)
    # The dump folder exists, private to postgres, before the backup timer is enabled.
    backups = tmp_path / "backups"
    assert backups.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "chown.log").read_text().split() == ["postgres:postgres", str(backups)]


@pytest.mark.parametrize("drill", [False, True])
def test_a_failing_start_rolls_back_at_once(tmp_path: Path, drill: bool) -> None:
    good = release(tmp_path, "good")
    assert run(tmp_path, good).returncode == 0
    target = release(tmp_path, "next") if drill else release(tmp_path, "bad")
    result = run(tmp_path, target, *(["--drill-fail"] if drill else []))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "start failed" in result.stdout and "rolled back" in result.stdout
    assert (tmp_path / "current").resolve() == good
    # The drill's settings override is gone, so the next start is a normal one.
    assert not (tmp_path / "etc" / "drill.env").exists()
    assert not (tmp_path / "units" / "vagent.service.d" / "drill.conf").exists()


def test_a_release_its_preflight_refuses_never_touches_the_running_one(tmp_path: Path) -> None:
    good = release(tmp_path, "good")
    assert run(tmp_path, good).returncode == 0
    before = (tmp_path / "systemctl.log").read_text()
    result = run(tmp_path, release(tmp_path, "refused"))
    assert result.returncode == 1 and "nothing was changed" in result.stdout
    assert (tmp_path / "current").resolve() == good
    assert (tmp_path / "systemctl.log").read_text() == before  # no restart, no reload
