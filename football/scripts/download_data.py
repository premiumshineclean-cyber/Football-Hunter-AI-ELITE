"""Download free football-data.co.uk files into football/data/.

    python scripts/download_data.py --div E0 --seasons 2425 2526 2627

Writes data/<DIV>_<SEASON>.csv for each season and data/fixtures.csv (upcoming matches with prices).
Finished seasons go through the disk cache shared with the app, so nothing is downloaded twice.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    if str(ROOT.parent) not in sys.path:  # project root: football.* and football_hunter.*
        sys.path.insert(0, str(ROOT.parent))
    from football._paths import football_dir
    from football.sources import _http as H
    from football.sources import football_data_uk as UK
    from football_hunter.data.football_data_uk import BASE

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--div", nargs="+", default=["E0"])
    ap.add_argument("--seasons", nargs="+", required=True)
    ap.add_argument("--no-fixtures", action="store_true")
    a = ap.parse_args(argv)
    out = football_dir() / "data"
    out.mkdir(parents=True, exist_ok=True)
    failures = 0
    for div in a.div:
        for season in a.seasons:
            try:
                body = UK.season_bytes(div, season)
            except (OSError, ValueError) as exc:
                print(f"! {div} {season}: {exc}")
                failures += 1
                continue
            (out / f"{div}_{season}.csv").write_bytes(body)
            print(f"ok {div} {season} ({len(body) // 1024} KB)")
    if not a.no_fixtures:
        try:
            (out / "fixtures.csv").write_bytes(H.fetch_bytes(f"{BASE}/fixtures.csv"))
            print("ok fixtures.csv")
        except OSError as exc:
            print(f"! fixtures.csv: {exc}")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
