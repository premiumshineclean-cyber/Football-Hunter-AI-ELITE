"""Download football-data.co.uk CSVs (public, free) into football/data/.

    python scripts/download_data.py --div E0 --seasons 2324 2425 2526

Goes through football/sources (disk cache, 1 request/s, retry on 429/5xx): finished seasons are
fetched once. A season that cannot be fetched is reported and the others are still saved; the exit
code is 1 if anything failed.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # football/
sys.path[:0] = [str(ROOT.parent)]

from football.sources import _http as H  # noqa: E402
from football.sources import football_data_uk as UK  # noqa: E402


def main(argv=None, out: Path | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--div", default="E0")
    ap.add_argument("--seasons", nargs="+", default=["2425", "2526"])
    a = ap.parse_args(argv)
    out = out or ROOT / "data"
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    jobs = [(out / f"{a.div}_{s}.csv", lambda s=s: UK.season_bytes(a.div, s)) for s in a.seasons]
    jobs.append((out / "fixtures.csv", UK.fixtures_bytes))
    for dst, fetch in jobs:
        try:
            dst.write_bytes(fetch())
            print("saved", dst)
        except H.SourceError as exc:
            failed += 1
            print("failed", dst.name, "-", exc)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
