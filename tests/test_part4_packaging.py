"""Part 4 tests: packaging, lockfile, platform guards, .gitignore, make-transfer.ps1, CI."""
from __future__ import annotations

import builtins
import ctypes
import subprocess
import tomllib
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conftest import ROOT
from showwatch.app import keep_awake
from showwatch.notify.desktop import DesktopNotifier
from showwatch.web.server import is_pid_alive


# ---------------------------------------------------------------------------
# 1. pyproject.toml single source of truth & lockfile
# ---------------------------------------------------------------------------
def test_pyproject_is_single_source_of_truth_with_rich_upper_bounds_and_lockfile():
    assert not (ROOT / "requirements.txt").exists(), "requirements.txt should be removed"
    lock_file = ROOT / "requirements.lock"
    assert lock_file.is_file() and lock_file.stat().st_size > 0

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps: list[str] = data["project"]["dependencies"]
    dep_names = {d.split(">=")[0].split("<")[0].split("==")[0].strip().lower() for d in deps}
    assert "rich" in dep_names
    for dep in deps:
        assert "<" in dep, f"Dependency missing upper bound: {dep}"

    dev_deps: list[str] = data["project"]["optional-dependencies"]["dev"]
    for dep in dev_deps:
        assert "<" in dep, f"Dev dependency missing upper bound: {dep}"

    assert "ruff" in data["tool"]
    assert "mypy" in data["tool"]


# ---------------------------------------------------------------------------
# 2. Cross-platform guards (mocking sys.platform)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("plat", ["linux", "darwin"])
def test_keep_awake_is_noop_on_non_windows(monkeypatch, plat):
    monkeypatch.setattr("showwatch.app.sys.platform", plat)
    monkeypatch.delattr(ctypes, "windll", raising=False)
    with keep_awake():
        pass


def test_keep_awake_safe_when_win32_lacks_windll(monkeypatch):
    monkeypatch.setattr("showwatch.app.sys.platform", "win32")
    monkeypatch.delattr(ctypes, "windll", raising=False)
    with keep_awake():
        pass


@pytest.mark.parametrize("plat", ["linux", "darwin"])
def test_is_pid_alive_uses_posix_os_kill_on_non_windows(monkeypatch, plat):
    monkeypatch.setattr("showwatch.web.server.sys.platform", plat)
    monkeypatch.delattr(ctypes, "windll", raising=False)

    assert is_pid_alive(None) is False
    assert is_pid_alive(0) is False
    assert is_pid_alive(-5) is False

    with patch("showwatch.web.server.os.kill") as mock_kill:
        assert is_pid_alive(12345) is True
        mock_kill.assert_called_once_with(12345, 0)

    with patch("showwatch.web.server.os.kill", side_effect=ProcessLookupError):
        assert is_pid_alive(12345) is False

    with patch("showwatch.web.server.os.kill", side_effect=PermissionError):
        assert is_pid_alive(12345) is True


def test_desktop_notifier_skips_powershell_on_non_windows(monkeypatch):
    monkeypatch.setattr("showwatch.notify.desktop.sys.platform", "linux")
    fake_plyer = MagicMock()
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "plyer":
            return fake_plyer
        return real_import(name, *args, **kwargs)

    with patch("showwatch.notify.desktop.subprocess.run") as mock_subproc, \
         patch("builtins.__import__", side_effect=fake_import):
        ok = DesktopNotifier()._send_sync("Test Title", "Test Body")

    assert ok is True
    mock_subproc.assert_not_called()
    fake_plyer.notification.notify.assert_called_once()


def test_run_sh_exists_and_targets_cli():
    run_sh = ROOT / "run.sh"
    assert run_sh.is_file()
    txt = run_sh.read_text(encoding="utf-8")
    assert "showwatch.cli run" in txt


# ---------------------------------------------------------------------------
# 3. .gitignore & CI / pre-commit presence
# ---------------------------------------------------------------------------
def test_gitignore_covers_all_required_sensitive_and_runtime_patterns():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for expected in (".env", "data/", "config.yaml", "logs/", "*.log", "*.jsonl", "dumps/", "*upi_qr*.png", "*.zip", ".venv/"):
        assert expected in gi, f"Missing from .gitignore: {expected}"

    assert (ROOT / ".pre-commit-config.yaml").is_file()
    ci_yml = ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_yml.is_file()
    ci_txt = ci_yml.read_text(encoding="utf-8")
    assert "ruff" in ci_txt and "mypy" in ci_txt and "pytest" in ci_txt


# ---------------------------------------------------------------------------
# 4. scripts/make-transfer.ps1 excludes secrets, config, data, caches, dumps
# ---------------------------------------------------------------------------
def test_make_transfer_ps1_excludes_secrets_and_dumps(tmp_path: Path):
    src_dir = tmp_path / "repo"
    (src_dir / "src" / "showwatch").mkdir(parents=True)
    (src_dir / "src" / "showwatch" / "__init__.py").write_text("__version__ = '0.1.0'\n", encoding="utf-8")
    (src_dir / "src" / "showwatch" / "__pycache__").mkdir()
    (src_dir / "src" / "showwatch" / "__pycache__" / "x.pyc").write_bytes(b"pyc")
    (src_dir / "tests").mkdir()
    (src_dir / "tests" / "test_ok.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (src_dir / "pyproject.toml").write_text("[project]\nname='showwatch'\n", encoding="utf-8")

    # Sensitive & excluded files that MUST NOT enter the zip
    secret_marker = "SECRET_UPI_DO_NOT_PACK@oksbi"
    (src_dir / ".env").write_text(f"BMS_UPI_ID={secret_marker}\nTELEGRAM_BOT_TOKEN=tok_secret\n", encoding="utf-8")
    (src_dir / "config.yaml").write_text("city: coimbatore\n", encoding="utf-8")
    (src_dir / "data" / "dumps").mkdir(parents=True)
    (src_dir / "data" / "showwatch.db").write_text("sqlite", encoding="utf-8")
    (src_dir / "data" / "dumps" / "latest_upi_qr.png").write_bytes(b"PNGDATA")
    (src_dir / "logs").mkdir()
    (src_dir / "logs" / "app.log").write_text("log", encoding="utf-8")
    (src_dir / "dumps").mkdir()
    (src_dir / "dumps" / "20261210-summary_failure.png").write_bytes(b"PNG")
    (src_dir / "latest_upi_qr.png").write_bytes(b"PNG")
    (src_dir / ".venv" / "Scripts").mkdir(parents=True)
    (src_dir / ".venv" / "Scripts" / "python.exe").write_bytes(b"EXE")
    (src_dir / ".pytest_cache").mkdir()
    (src_dir / ".pytest_cache" / "README.md").write_text("cache", encoding="utf-8")

    out_zip = tmp_path / "transfer.zip"
    ps1 = ROOT / "scripts" / "make-transfer.ps1"
    res = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps1),
            "-SourceRoot",
            str(src_dir),
            "-OutZip",
            str(out_zip),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "--- Manifest ---" in res.stdout
    assert "showwatch/pyproject.toml" in res.stdout
    assert ".env" not in res.stdout
    assert "config.yaml" not in res.stdout

    with zipfile.ZipFile(out_zip, "r") as zf:
        names = zf.namelist()
        assert "showwatch/pyproject.toml" in names
        assert "showwatch/src/showwatch/__init__.py" in names
        assert "showwatch/tests/test_ok.py" in names
        for forbidden in (".env", "config.yaml", "data/", ".venv/", "__pycache__", ".pytest_cache", "logs/", "dumps/", "latest_upi_qr.png", ".pyc"):
            assert not any(forbidden in n for n in names), f"Forbidden entry {forbidden} found in zip: {names}"
        for n in names:
            assert secret_marker.encode("utf-8") not in zf.read(n)
