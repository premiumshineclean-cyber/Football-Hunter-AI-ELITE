"""R0.5: the football-data.co.uk download script (cache and retry come from football/sources)."""
import importlib.util
from pathlib import Path

import pytest

from football.sources import _http as H

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "download_data.py"


@pytest.fixture
def script():
    spec = importlib.util.spec_from_file_location("download_data", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # must not download anything on import
    return mod


def test_import_has_no_side_effects(script):
    assert callable(script.main)


def test_saves_each_season_and_the_fixtures(script, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(script.UK, "season_bytes", lambda div, s: calls.append((div, s)) or f"{div}{s}".encode())
    monkeypatch.setattr(script.UK, "fixtures_bytes", lambda: b"fx")
    assert script.main(["--div", "SP2", "--seasons", "2425", "2526"], out=tmp_path) == 0
    assert calls == [("SP2", "2425"), ("SP2", "2526")]
    assert (tmp_path / "SP2_2425.csv").read_bytes() == b"SP22425"
    assert (tmp_path / "fixtures.csv").read_bytes() == b"fx"


def test_a_failed_season_is_reported_and_the_rest_still_saved(script, tmp_path, monkeypatch, capsys):
    def season(div, s):
        if s == "1516":
            raise H.SourceError("https://www.football-data.co.uk/mmz4281/1516/E0.csv: HTTP 404")
        return b"ok"
    monkeypatch.setattr(script.UK, "season_bytes", season)
    monkeypatch.setattr(script.UK, "fixtures_bytes", lambda: b"fx")
    assert script.main(["--seasons", "1516", "2526"], out=tmp_path) == 1
    assert (tmp_path / "E0_2526.csv").exists() and not (tmp_path / "E0_1516.csv").exists()
    assert "HTTP 404" in capsys.readouterr().out
