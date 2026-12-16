from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from football_hunter import intel_commands, service as S
from football_hunter.catalog import all_command_names
from football_hunter.data.news import NewsItem
from football_hunter.db.session import session_scope
from football_hunter.match_search import register_match_search
from football_hunter.ucl_cards import register_ucl_command
from football_hunter.web.extractor import ExtractionReport
from tests.conftest import make_future, make_history
from tests.test_discord_fixtures import interaction, setup_bot


def full_bot(monkeypatch):
    bot = setup_bot(monkeypatch, [])
    intel_commands.register_intel_commands(bot)
    register_match_search(bot)
    register_ucl_command(bot)
    bot.odds_providers = []
    monkeypatch.setattr(intel_commands, "datetime", datetime)
    return bot


def seed_market():
    with session_scope() as s:
        S.upsert_fixtures(s, make_history(160) + make_future())
        now = datetime.now(timezone.utc)
        for fx in S.fixtures_between(s, now, now + timedelta(days=3)):
            for book, prices in (("Pinnacle", (2.0, 3.5, 3.9)), ("Bet365", (2.2, 3.3, 3.6)), ("Unibet", (2.05, 3.4, 3.7))):
                for sel, price in zip(("home", "draw", "away"), prices):
                    S.add_odds(s, fx.id, "1X2", sel, price, bookmaker=book)
            for book, (over, under) in (("Pinnacle", (1.9, 1.95)), ("Bet365", (2.02, 1.8))):
                S.add_odds(s, fx.id, "OU2.5", "over", over, bookmaker=book)
                S.add_odds(s, fx.id, "OU2.5", "under", under, bookmaker=book)
            return fx.id


def text_of(i):
    call = i.followup.send.await_args or i.response.send_message.await_args
    if call.args:
        return call.args[0]
    embed = call.kwargs.get("embed")
    return (embed.title or "") + (embed.description or "") + " ".join(f.name + f.value for f in embed.fields)


async def test_every_registered_command_is_in_the_catalog_and_vice_versa(monkeypatch):
    bot = full_bot(monkeypatch)
    assert sorted(bot.tree.commands) == sorted(all_command_names())


async def test_menu_offers_an_interactive_category_selector(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["menu"](i)
    kwargs = i.response.send_message.await_args.kwargs
    assert "/strongest" in " ".join(f.value for f in kwargs["embed"].fields)
    assert kwargs["view"].children[0].options[1].value == "intel"


async def test_strongest_on_empty_database_explains_instead_of_padding(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["strongest"](i, None, 2, None, 10)
    assert "لن أملأ القائمة" in i.followup.send.await_args.args[0]


async def test_strongest_returns_fused_cards_with_signal_breakdown(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["strongest"](i, SimpleNamespace(value="probability"), 2, None, 10)
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "قوة الإشارة" in embed.description and "🧩" in embed.description
    assert "نموذج الأهداف" in embed.description


async def test_market_command_shows_sharp_line_and_best_price(monkeypatch):
    fid = seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["market"](i, fid)
    text = text_of(i)
    assert "Pinnacle" in text and "أفضل 2.20 Bet365" in text and "جودة معلومات السوق" in text


async def test_sharpvalue_lists_soft_book_edges(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["sharpvalue"](i, 2.0, 3)
    assert "Bet365" in i.followup.send.await_args.args[0]


async def test_calculators(monkeypatch):
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["oddscalc"](i, 1.9, 3.5, 4.2)
    assert "هامش الشركة" in i.response.send_message.await_args.args[0]
    i = interaction()
    await bot.tree.commands["stakecalc"](i, 2.0, 40.0, 1000.0, 0.25)
    assert "لا يقترح أي رهان" in i.response.send_message.await_args.args[0]
    i = interaction()
    await bot.tree.commands["stakecalc"](i, 2.2, 55.0, 1000.0, 0.25)
    assert "المبلغ المقترح" in i.response.send_message.await_args.args[0]


async def test_admin_tools_require_explicit_allowlist(monkeypatch):
    bot = full_bot(monkeypatch)
    for name, args in (("webextract", ("https://example.com",)), ("syncall", ())):
        i = interaction()
        await bot.tree.commands[name](i, *args)
        assert "🔒" in i.response.send_message.await_args.args[0]


async def test_webextract_reports_layers_and_attaches_decoded_json(monkeypatch):
    bot = full_bot(monkeypatch)
    bot.settings = type("TestSettings", (), {"web_extract_enabled": True})()
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "1")
    report = ExtractionReport("https://x.example", "https://x.example", 200, datetime.now(timezone.utc),
                              layers={"json-ld": 1}, events=[{"home": "Alpha", "away": "Beta", "start": None}],
                              reliability=70, content_hash="abc", title="t", encoding="utf-8")
    bot.extractor = SimpleNamespace(extract=AsyncMock(return_value=report))
    i = interaction()
    await bot.tree.commands["webextract"](i, "https://x.example")
    kwargs = i.followup.send.await_args.kwargs
    assert kwargs["file"].filename == "extraction.json"
    assert "json-ld" in " ".join(f.value for f in kwargs["embed"].fields)


async def test_injuries_use_news_and_never_claim_absence(monkeypatch):
    fid = seed_market()
    bot = full_bot(monkeypatch)
    item = NewsItem("Alpha captain ruled out with knee injury", "https://bbc.co.uk/x", datetime.now(timezone.utc),
                    "BBC", "bbc.co.uk", ["injury"], False, 0.95)
    bot.news = SimpleNamespace(configured=True, team_news=AsyncMock(side_effect=[[item], []]))
    i = interaction()
    await bot.tree.commands["injuries"](i, fid)
    embed = i.followup.send.await_args.kwargs["embed"]
    assert "ruled out" in embed.fields[0].value
    assert "لا عناوين" in embed.fields[1].value and "غير مؤكدة" in embed.footer.text


async def test_elo_command_uses_internal_ratings(monkeypatch):
    seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["elo"](i, "Alpha FC")  # spelling variant of the stored "Alpha"
    text = i.followup.send.await_args.args[0]
    assert "Alpha" in text and "تصنيف Elo" in text and "المركز #" in text
    assert "1 " in text and "X " in text  # upcoming fixture probabilities from the internal model
    i = interaction()
    await bot.tree.commands["elo"](i, "Unknown United")
    assert "لم أجد" in i.followup.send.await_args.args[0]


async def test_matchreport_combines_model_form_market_and_verdict(monkeypatch):
    fid = seed_market()
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["matchreport"](i, fid, False)
    names = [f.name for f in i.followup.send.await_args.kwargs["embed"].fields]
    assert "🧮 نموذج الأهداف + المحاكاة" in names and "💹 السوق" in names
    assert "🏁 الحكم النهائي (محرك الدمج)" in names


async def test_arbitrage_and_movers_scan_stored_markets(monkeypatch):
    fid = seed_market()
    with session_scope() as s:
        S.add_odds(s, fid, "1X2", "home", 2.6, bookmaker="Generous")
        S.add_odds(s, fid, "1X2", "draw", 3.9, bookmaker="Generous")
        S.add_odds(s, fid, "1X2", "away", 4.4, bookmaker="Generous")
        S.add_odds(s, fid, "1X2", "home", 1.7, bookmaker="Pinnacle")
        S.add_odds(s, fid, "1X2", "away", 4.8, bookmaker="Pinnacle")
    bot = full_bot(monkeypatch)
    i = interaction()
    await bot.tree.commands["arbitrage"](i, 100.0)
    assert "ربح نظري" in i.followup.send.await_args.args[0] and "Generous" in i.followup.send.await_args.args[0]
    i = interaction()
    await bot.tree.commands["movers"](i)
    assert "🔥" in i.followup.send.await_args.args[0]


async def test_elite_alerts_are_posted_once(monkeypatch):
    rows = [{"group": (5,), "fixture": SimpleNamespace(id=5), "evaluation": SimpleNamespace(market="1X2", selection="home",
                                                                                            score=90)}]
    monkeypatch.setattr(S, "intelligence_scan", lambda *a, **k: [])
    monkeypatch.setattr(S, "strongest_picks", lambda *a, **k: rows)
    monkeypatch.setattr(intel_commands, "render_pick", lambda n, row: "card")
    recorded = []
    monkeypatch.setattr(intel_commands.TR, "record_picks", lambda s, picks, origin, mode: recorded.append(origin))
    sent = []

    class Channel:
        async def send(self, embed):
            sent.append(SimpleNamespace(author="bot", embeds=[embed]))

        def history(self, limit):
            async def gen():
                for message in list(sent):
                    yield message
            return gen()

    bot = SimpleNamespace(user="bot")
    channel = Channel()
    assert await intel_commands.publish_elite_alerts(bot, channel) == 1
    assert await intel_commands.publish_elite_alerts(bot, channel) == 0
    assert recorded and set(recorded) == {"alert"}  # published alerts enter the audited track record


async def test_strongest_scan_runs_off_the_event_loop_thread(monkeypatch):
    import threading

    bot = full_bot(monkeypatch)
    seen = []
    real = S.intelligence_scan
    monkeypatch.setattr(S, "intelligence_scan", lambda *a, **k: seen.append(threading.get_ident()) or real(*a, **k))
    await bot.tree.commands["strongest"](interaction(), None, 2, None, 10)
    assert seen and seen[0] != threading.get_ident()
