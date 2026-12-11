from pathlib import Path

from typer.testing import CliRunner

from showwatch.cli import app

runner = CliRunner()


def test_preflight_passes_on_valid_config(monkeypatch):
    from showwatch import paths

    monkeypatch.chdir(paths.ROOT)
    result = runner.invoke(app, ["preflight"])
    assert result.exit_code == 0
    assert "Preflight Checklist" in result.output
    assert "VERDICT: GO" in result.output


def test_preflight_fails_on_missing_config(tmp_path: Path):
    missing_config = tmp_path / "does_not_exist.yaml"
    result = runner.invoke(app, ["preflight", "-c", str(missing_config)])
    assert result.exit_code != 0
    assert "FAIL" in result.output
