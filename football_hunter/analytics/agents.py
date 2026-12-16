"""Transparent local specialist checks; no paid LLM calls or invented evidence."""
from __future__ import annotations


def review_prediction(prediction: dict, historical_matches: int, data_age_hours: float) -> dict:
    """Audit evidence quality and consistency; this does not change model probabilities."""
    score = 100.0
    findings: list[str] = []

    if historical_matches < 30:
        score -= 45
        findings.append("العينة التاريخية أقل من الحد الأدنى الموصى به.")
    elif historical_matches < 60:
        score -= 20
        findings.append("العينة التاريخية متوسطة؛ الثقة محدودة.")
    else:
        findings.append("العينة التاريخية مقبولة مبدئياً.")

    if data_age_hours > 24:
        score -= 30
        findings.append("بيانات المباراة أقدم من 24 ساعة.")
    elif data_age_hours > 6:
        score -= 10
        findings.append("بيانات المباراة تحتاج تحديثاً قريباً.")
    else:
        findings.append("بيانات المباراة حديثة حسب وقت آخر جلب.")

    markets = prediction.get("markets", {})
    one_x_two = markets.get("1X2", {})
    if all(k in one_x_two for k in ("home", "draw", "away")):
        total = sum(float(one_x_two[k]) for k in ("home", "draw", "away"))
        if abs(total - 1.0) > 0.03:
            score -= 20
            findings.append("احتمالات فوز/تعادل/خسارة غير متوازنة؛ راجع النموذج.")
        else:
            findings.append("احتمالات 1X2 متوازنة حسابياً.")
    else:
        score -= 10
        findings.append("بيانات سوق 1X2 غير مكتملة.")

    score = max(0, min(100, round(score)))
    label = "جيدة" if score >= 80 else "متوسطة" if score >= 60 else "ضعيفة"
    return {"score": score, "label": label, "findings": findings}
