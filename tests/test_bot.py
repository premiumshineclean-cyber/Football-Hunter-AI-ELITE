from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from football_hunter import service as S
from football_hunter.db import models as D
from football_hunter.db.session import session_scope
from football_hunter.vision import ocr
from tests.conftest import make_future, make_history
from tests.test_discord_fixtures import interaction, setup_bot


def seed(with_odds=True):
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(120) + make_future())
        if with_odds:
            now = datetime.now(timezone.utc)
            for fx in S.fixtures_between(s, now, now + timedelta(days=3)):
                for selection, odds in (("home", 1.8), ("draw", 3.6), ("away", 4.5)):
                    S.add_odds(s, fx.id, "1X2", selection, odds)
                S.add_odds(s, fx.id, "OU1.5", "over", 1.45)


@pytest.mark.parametrize("command", ["start", "help", "menu", "history", "performance",
                                     "valuebets", "sources", "lossreview"])
async def test_discord_commands_reply_on_empty_database(monkeypatch, command):
    bot = setup_bot(monkeypatch, [])
    i = interaction()
    await bot.tree.commands[command](i)
    assert i.response.send_message.await_count + i.followup.send.await_count == 1


async def test_discord_commands_reject_unauthorized_user(monkeypatch):
    bot = setup_bot(monkeypatch, [])
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "42")
    i = interaction(user_id=7)
    await bot.tree.commands["start"](i)
    assert "غير مسموح" in i.response.send_message.await_args.args[0]
    with session_scope() as s:
        assert s.query(D.User).count() == 0


async def test_analyze_persists_prediction_and_reports_evidence(monkeypatch):
    seed()
    bot = setup_bot(monkeypatch, [])
    with session_scope() as s:
        now = datetime.now(timezone.utc)
        fid = S.fixtures_between(s, now, now + timedelta(days=3))[0].id
    i = interaction()
    await bot.tree.commands["analyze"](i, fid)
    text = i.followup.send.await_args.args[0]
    assert "1X2" in text and "xG" in text
    with session_scope() as s:
        assert s.query(D.Prediction).count() >= 1


async def test_ticket_and_value_commands_do_not_invent_data(monkeypatch):
    bot = setup_bot(monkeypatch, [])
    i = interaction()
    await bot.tree.commands["ticket"](i, SimpleNamespace(value="medium", name="متوسط"), 2)
    assert "لا توجد بيانات كافية" in i.followup.send.await_args.args[0]
    i = interaction()
    await bot.tree.commands["valuebets"](i)
    assert "لا توجد فرص" in i.followup.send.await_args.args[0]


def test_stale_odds_do_not_produce_candidates():
    seed()
    with session_scope() as s:
        for odds in s.query(D.OddsHistory):
            odds.captured_at = datetime.now(timezone.utc) - timedelta(days=3)
        candidates = S.build_candidates(s)
        # Stale bookmaker prices are excluded, not returned as value candidates.
        assert candidates == []


def test_bankroll_overdraw_does_not_change_balance():
    with session_scope() as s:
        user = S.get_user(s, 1)
        S.bankroll_move(s, user, "deposit", 100)
        with pytest.raises(ValueError):
            S.bankroll_move(s, user, "withdraw", 500)
        assert user.bankroll == 100


async def test_ticket_upload_confirmation_saves_once(monkeypatch, tmp_path):
    bot = setup_bot(monkeypatch, [])
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(ocr, "run_ocr", lambda image: ("mock", 90))
    monkeypatch.setattr(ocr, "parse_ticket", lambda *args: ocr.ExtractedTicket(
        bets=[ocr.ExtractedBet(home_team="A", away_team="B", market="1X2",
                               selection="home", odds=1.8, result="lost")]))
    ok, encoded = cv2.imencode(".png", np.zeros((4, 4, 3), dtype=np.uint8))
    assert ok
    image = SimpleNamespace(size=len(encoded), content_type="image/png",
                            read=AsyncMock(return_value=encoded.tobytes()))
    i = interaction()
    await bot.tree.commands["upload"](i, image)
    view = i.followup.send.await_args.kwargs["view"]
    confirmation = interaction()
    confirmation.response.edit_message = AsyncMock()
    await view.children[0].callback(confirmation)
    await view.children[0].callback(confirmation)
    with session_scope() as s:
        assert s.query(D.HistoricalBet).count() == 1
        assert s.query(D.ExtractedTicket).one().verification == "confirmed"


def test_model_performance_summary_is_idempotent():
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(1))
        fixture = s.query(D.Fixture).one()
        s.add(D.Prediction(
            fixture_id=fixture.id, market="1X2", selection="home",
            probability=0.6, model_version="idempotency-test",
        ))
        s.flush()
        assert S.evaluate_predictions(s) == 1
        assert S.evaluate_predictions(s) == 0
        summaries = s.query(D.ModelPerformance).filter_by(model_version="idempotency-test").all()
        assert len(summaries) == 1
        assert summaries[0].n == 1


async def test_simulation_and_team_dna_commands_handle_missing_evidence(monkeypatch):
    bot = setup_bot(monkeypatch, [])
    assert "simulate" in bot.tree.commands
    assert "teamdna" in bot.tree.commands

    simulation_interaction = interaction()
    await bot.tree.commands["simulate"](simulation_interaction, 987654)
    assert "لم أجد هذه المباراة" in simulation_interaction.followup.send.await_args.args[0]

    dna_interaction = interaction()
    await bot.tree.commands["teamdna"](dna_interaction, "Unknown Team")
    assert "لا تتوفر 5 مباريات تاريخية" in dna_interaction.followup.send.await_args.args[0]
