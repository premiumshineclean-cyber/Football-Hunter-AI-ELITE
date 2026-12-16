"""R0.3: every setting the code reads is named in .env.example (names only; never real values)."""
import re
from pathlib import Path

from football_hunter.config import Settings

SECRET = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$")


def _example() -> dict[str, str]:
    text = Path(__file__).resolve().parents[1].joinpath(".env.example").read_text()
    return dict(re.findall(r"^\s*#?\s*([A-Z][A-Z0-9_]+)=(.*)$", text, re.M))


def test_every_setting_is_listed():
    missing = sorted(n.upper() for n in Settings.model_fields if n.upper() not in _example())
    assert missing == []


def test_listed_secrets_are_empty():
    filled = [k for k, v in _example().items() if SECRET.search(k) and v.strip() not in ("", '""', "''")]
    assert filled == []
