"""Image preprocessing, OCR and structured ticket extraction."""
import re
from dataclasses import dataclass, field

import cv2
import numpy as np

TEAM_SEP = re.compile(r"^(?P<home>.+?)\s+(?:vs\.?|v|-|–|—|ضد)\s+(?P<away>.+)$", re.I)
NUM = r"(\d{1,6}(?:[.,]\d{1,2})?)"
MARKETS = {
    "1X2": ["1x2", "match result", "full time result", "نتيجة المباراة"],
    "BTTS": ["both teams to score", "btts", "الفريقان يسجلان"],
    "OU": ["over/under", "total goals", "over", "under", "أكثر من", "أقل من"],
    "DC": ["double chance", "الفرصة المزدوجة"],
    "DNB": ["draw no bet"],
    "AH": ["handicap", "هانديكاب"],
}
WON = ["won", "win", "winner", "ربح", "رابحة", "فائز"]
LOST = ["lost", "lose", "خسارة", "خاسرة", "خسر"]
VOID = ["void", "cancelled", "refund", "ملغاة"]
DATE_RE = re.compile(r"\b(\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}|\d{4}-\d{2}-\d{2})\b")


@dataclass
class ExtractedBet:
    home_team: str | None = None
    away_team: str | None = None
    date: str | None = None
    market: str | None = None
    selection: str | None = None
    odds: float | None = None
    result: str | None = None


@dataclass
class ExtractedTicket:
    bets: list[ExtractedBet] = field(default_factory=list)
    stake: float | None = None
    payout: float | None = None
    total_odds: float | None = None
    status: str | None = None
    confidence: float = 0.0
    needs_confirmation: bool = True
    warnings: list[str] = field(default_factory=list)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def preprocess(img: np.ndarray) -> np.ndarray:
    """Grayscale, upscale small images, denoise, adaptive threshold."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    if gray.shape[1] < 1000:
        scale = 1000 / gray.shape[1]
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.fastNlMeansDenoising(gray, None, 10)
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15)


def run_ocr(img: np.ndarray, langs: str = "ara+eng") -> tuple[str, float]:
    """Return (text, mean word confidence 0-100). Raises RuntimeError if Tesseract is missing."""
    import pytesseract
    try:
        data = pytesseract.image_to_data(preprocess(img), lang=langs, output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractNotFoundError as e:
        raise RuntimeError("Tesseract OCR is not installed") from e
    except pytesseract.TesseractError:
        data = pytesseract.image_to_data(preprocess(img), lang="eng", output_type=pytesseract.Output.DICT)
    lines: dict[tuple, list[str]] = {}
    confs = []
    for i, w in enumerate(data["text"]):
        if not w.strip():
            continue
        lines.setdefault((data["block_num"][i], data["par_num"][i], data["line_num"][i]), []).append(w)
        c = float(data["conf"][i])
        if c >= 0:
            confs.append(c)
    return "\n".join(" ".join(v) for v in lines.values()), (sum(confs) / len(confs) if confs else 0.0)


def _find_after(text: str, labels: list[str]) -> float | None:
    for lab in labels:
        m = re.search(rf"{lab}\D{{0,15}}{NUM}", text, re.I)
        if m:
            return _f(m.group(1))
    return None


def _kw(text: str, words: list[str]) -> bool:
    low = text.lower()
    return any(w in low for w in words)


def parse_ticket(text: str, confidence: float, min_conf: float = 60.0) -> ExtractedTicket:
    t = ExtractedTicket(confidence=confidence)
    t.stake = _find_after(text, ["stake", "wager", "المبلغ", "الرهان"])
    t.payout = _find_after(text, ["potential payout", "potential win", "payout", "return", "العائد", "الربح المحتمل"])
    t.total_odds = _find_after(text, ["total odds", "combined odds", "odds", "الأودز الكلي", "المعدل"])
    status = "lost" if _kw(text, LOST) else "won" if _kw(text, WON) else "void" if _kw(text, VOID) else None
    t.status = status
    current_market = None
    pending: ExtractedBet | None = None
    for line in (raw.strip() for raw in text.splitlines()):
        if not line:
            continue
        for mk, keys in MARKETS.items():
            if any(k in line.lower() for k in keys):
                current_market = mk
                if pending is not None and pending.odds is None and pending.market is None:
                    pending.market = mk
        m = TEAM_SEP.match(re.sub(DATE_RE, "", line).strip())
        if m and not re.search(r"\d{2,}", m.group("home") + m.group("away")):
            pending = ExtractedBet(home_team=m.group("home").strip(), away_team=m.group("away").strip(),
                                   market=current_market, result=status)
            d = DATE_RE.search(line)
            pending.date = d.group(1) if d else None
            t.bets.append(pending)
            current_market = None  # markets are per-bet; a header must follow or precede its own match
            continue
        if pending is not None and pending.odds is None:
            o = re.search(r"(?<![\d.])(\d{1,3}[.,]\d{2})(?![\d])", line)
            if o and 1.01 <= _f(o.group(1)) <= 1000:
                pending.odds = _f(o.group(1))
                sel = line
                for k in sorted((k for ks in MARKETS.values() for k in ks), key=len, reverse=True):
                    sel = re.sub(re.escape(k), "", sel, flags=re.I)
                sel = re.sub(r"[\d.,]+", "", sel).strip(" :-@")
                pending.selection = sel or None
                pending.market = pending.market or current_market
                current_market = None
    if t.total_odds is None and t.bets and all(b.odds for b in t.bets):
        t.total_odds = float(np.prod([b.odds for b in t.bets]))
    if not t.bets:
        t.warnings.append("no_matches_found")
    if confidence < min_conf:
        t.warnings.append("low_ocr_confidence")
    if any(b.odds is None for b in t.bets):
        t.warnings.append("missing_odds")
    if t.stake and t.payout and t.total_odds and abs(t.stake * t.total_odds - t.payout) / t.payout > 0.05:
        t.warnings.append("payout_mismatch")
    # Never trust OCR output blindly: confirmation is skipped only for clean, high-confidence reads.
    t.needs_confirmation = bool(t.warnings) or confidence < 85
    return t
