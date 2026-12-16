import cv2
import numpy as np
import pytest

from football_hunter.vision import ocr

TICKET = """Stake: 10.00
Real Madrid vs Barcelona 12/05/2024
1X2 Home 1.80
Arsenal vs Chelsea 12/05/2024
Both Teams To Score Yes 1.70
Total Odds 3.06
Potential Payout 30.60
WON"""


def test_parse_ticket_fields():
    t = ocr.parse_ticket(TICKET, 90)
    assert len(t.bets) == 2
    assert (t.bets[0].home_team, t.bets[0].away_team, t.bets[0].odds) == ("Real Madrid", "Barcelona", 1.80)
    assert t.bets[1].market == "BTTS" and t.bets[1].odds == 1.70
    assert t.stake == 10.0 and t.payout == 30.6 and t.status == "won"
    assert not t.needs_confirmation


def test_low_confidence_requires_confirmation():
    t = ocr.parse_ticket(TICKET, 40)
    assert t.needs_confirmation and "low_ocr_confidence" in t.warnings


def test_garbage_extracts_nothing():
    t = ocr.parse_ticket("hello world 123", 90)
    assert not t.bets and t.needs_confirmation


def test_real_ocr_roundtrip():
    pytest.importorskip("pytesseract")
    import shutil
    if not shutil.which("tesseract"):
        pytest.skip("tesseract not installed")
    img = np.full((700, 1100, 3), 255, np.uint8)
    for i, line in enumerate(["Stake: 10.00", "Arsenal vs Chelsea", "1X2 Home 1.80", "Total Odds 1.80", "WON"]):
        cv2.putText(img, line, (40, 100 + i * 110), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4)
    text, conf = ocr.run_ocr(img, langs="eng")
    t = ocr.parse_ticket(text, conf)
    assert conf > 50
    assert t.bets and t.bets[0].home_team.lower() == "arsenal" and t.bets[0].odds == 1.80
