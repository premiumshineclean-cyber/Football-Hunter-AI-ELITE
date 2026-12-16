"""Bankroll and responsible-gambling controls. Bets are always placed manually by the user."""
from dataclasses import dataclass

WARNING = {
    "ar": "⚠️ القمار ينطوي على مخاطر خسارة المال. لا توجد نتائج مضمونة. لا تراهن بأكثر مما تتحمل خسارته ولا تحاول تعويض الخسائر.",
    "en": "⚠️ Gambling involves risk of loss. No outcome is guaranteed. Never bet more than you can afford and never chase losses.",
}


@dataclass
class StakeCheck:
    allowed: bool
    reason: str = ""


def check_stake(stake: float, bankroll: float, max_pct: float, today_loss: float = 0.0,
                week_loss: float = 0.0, daily_limit: float = 0.0, weekly_limit: float = 0.0,
                last_bet_lost: bool = False, previous_stake: float | None = None) -> StakeCheck:
    if stake <= 0:
        return StakeCheck(False, "invalid_stake")
    if bankroll <= 0 or stake > bankroll:
        return StakeCheck(False, "exceeds_bankroll")
    if stake > bankroll * max_pct:
        return StakeCheck(False, "exceeds_max_stake")
    if daily_limit and today_loss + stake > daily_limit:
        return StakeCheck(False, "daily_limit")
    if weekly_limit and week_loss + stake > weekly_limit:
        return StakeCheck(False, "weekly_limit")
    if last_bet_lost and previous_stake and stake > previous_stake:
        return StakeCheck(False, "chasing_losses")
    return StakeCheck(True)


def suggested_stake(bankroll: float, max_pct: float, kelly: float = 0.0) -> float:
    return round(bankroll * min(max_pct, kelly if kelly > 0 else max_pct), 2)
