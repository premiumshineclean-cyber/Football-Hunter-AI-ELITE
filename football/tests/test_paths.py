"""R0.4: default data paths do not depend on the folder the tools are run from."""
import subprocess
import sys
from pathlib import Path

from tools import bet_tracker as BT
from tools import news_monitor as NM

ROOT = Path(__file__).resolve().parents[1]


def test_default_paths_are_anchored_on_the_package():
    assert BT.DEFAULT_LOG == ROOT / "data" / "bets.csv"
    assert NM.SEEN == ROOT / "data" / "news_seen.json"
    assert NM.DEFAULT_CONFIG == ROOT / "config" / "sources.json" and NM.DEFAULT_CONFIG.exists()


def test_bet_tracker_report_runs_from_another_folder(tmp_path):
    log = tmp_path / "bets.csv"
    out = subprocess.run([sys.executable, "-m", "tools.bet_tracker", "--log", str(log), "report"],
                         cwd=tmp_path, env={"PYTHONPATH": f"{ROOT}:{ROOT.parent}"}, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert not (tmp_path / "data").exists()  # nothing written relative to the working folder
