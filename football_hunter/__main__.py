import asyncio
import logging
import os
import threading
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

from football_hunter.config import get_settings
from football_hunter.db.session import init_db, session_scope
from football_hunter.data.clubelo import ClubElo
from football_hunter.data.news import NewsFeed
from football_hunter.data.providers import FootballDataOrg, build_providers, build_odds_providers
from football_hunter import service as S
from football_hunter import sync as SYNC

log = logging.getLogger("football_hunter.discord")


class FootballHunter(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.settings = get_settings()
        self.providers = build_providers(self.settings)
        self.odds_providers = build_odds_providers(self.settings, self.providers)
        self.odds_provider = self.odds_providers[0] if self.odds_providers else None
        self.clubelo = ClubElo(enabled=self.settings.clubelo_enabled)
        self.news = NewsFeed(enabled=self.settings.news_enabled)
        self.extractor = None  # created lazily by /webextract with the configured limits
        self.sync_lock = asyncio.Lock()
        self.last_window_sync = {}
        self.last_history_sync: datetime | None = None

    async def refresh_fixtures(self, start, end, live=False):
        async with self.sync_lock:
            with session_scope() as session:
                errors, retrieved = await S.sync_fixture_window(session, self.providers, start, end, live=live)
            self.last_window_sync["live" if live else (start, end)] = {
                "at": datetime.now(timezone.utc), "count": len(retrieved), "errors": errors,
            }
            return errors, retrieved

    async def setup_hook(self):
        from football_hunter.discord_bot import register_commands
        from football_hunter.intel_commands import register_intel_commands
        from football_hunter.match_search import register_match_search
        from football_hunter.ucl_cards import register_ucl_command

        register_commands(self)
        register_intel_commands(self)
        register_match_search(self)
        register_ucl_command(self)
        await self.tree.sync()
        self.sync_data.start()
        self.refresh_live_fixtures.start()
        self.daily_ucl_cards.start()
        self.refresh_odds.change_interval(minutes=max(10, self.settings.odds_refresh_minutes))
        self.refresh_odds.start()
        self.elite_alerts.start()
        self.steam_watch.change_interval(minutes=max(5, self.settings.steam_refresh_minutes))
        self.steam_watch.start()
        self.daily_elite_post.start()
        log.info("Discord application commands synced")

    @tasks.loop(minutes=20)
    async def refresh_live_fixtures(self):
        """Refresh live scores using configured live providers only."""
        live_providers = [
            p for p in self.providers
            if callable(getattr(p, "live_fixtures", None))
            and getattr(p, "configured", False)
        ]
        if not live_providers:
            return

        try:
            now = datetime.now(timezone.utc)
            errors, retrieved = await self.refresh_fixtures(
                now - timedelta(hours=3),
                now + timedelta(hours=3),
                live=True,
            )
            log.info("Live fixture refresh: %s fixtures retrieved", len(retrieved))
            for error in errors:
                log.warning("Live fixture refresh: %s", error)
        except Exception:
            log.exception("Live fixture refresh failed")

    @refresh_live_fixtures.before_loop
    async def before_refresh_live_fixtures(self):
        await self.wait_until_ready()

    @tasks.loop(hours=6)
    async def sync_data(self):
        try:
            now = datetime.now(timezone.utc)
            if self.providers:
                errors, _ = await self.refresh_fixtures(
                    now - timedelta(days=1), now + timedelta(days=self.settings.fixture_window_days))
                for error in errors:
                    log.warning("fixture sync: %s", error)
            for provider in self.providers:
                if not isinstance(provider, FootballDataOrg):
                    continue  # season files are imported in one pass below
                end = now - timedelta(days=1)
                first = now - timedelta(days=60)
                while end > first:
                    start = max(first, end - timedelta(days=9))
                    # Commit each history window independently. This prevents a
                    # previous write transaction from remaining open during the
                    # next provider's network request.
                    async with self.sync_lock:
                        with session_scope() as session:
                            errors, _ = await S.sync_fixture_window(session, [provider], start, end)
                    if errors:
                        log.warning("historical fixture sync: %s", "; ".join(errors))
                        break
                    end = start
            statsbomb_provider = next(
                (p for p in self.providers
                 if p.name == "StatsBomb Open Data" and p.configured),
                None,
            )
            last_statsbomb_sync = getattr(self, "last_statsbomb_sync", None)
            if statsbomb_provider and (
                last_statsbomb_sync is None
                or now - last_statsbomb_sync > timedelta(hours=20)
            ):
                try:
                    from football_hunter.data.statsbomb_import import sync_statsbomb_enrichment

                    async with self.sync_lock:
                        with session_scope() as session:
                            historical_errors, historical_ids = await S.sync_fixture_window(
                                session,
                                [statsbomb_provider],
                                datetime(2000, 1, 1, tzinfo=timezone.utc),
                                now + timedelta(days=1),
                            )
                            enriched, enrichment_errors = await sync_statsbomb_enrichment(
                                session, statsbomb_provider, limit=10
                            )

                    log.info(
                        "StatsBomb history: %s fixtures imported; %s matches enriched",
                        len(historical_ids), enriched,
                    )
                    for error in historical_errors + enrichment_errors:
                        log.warning("StatsBomb sync: %s", error)
                    self.last_statsbomb_sync = now
                except Exception:
                    log.exception("StatsBomb historical enrichment failed")
                    self.last_statsbomb_sync = now

            if self.last_history_sync is None or now - self.last_history_sync > timedelta(hours=20):
                for line in await SYNC.sync_history(self, self.settings.football_data_uk_history_seasons):
                    log.info("history sync: %s", line)
                self.last_history_sync = now
            for line in await SYNC.sync_odds_all(self):
                log.info("odds sync: %s", line)
            for line in await SYNC.sync_elo(self):
                log.info("elo sync: %s", line)
            with session_scope() as session:
                S.evaluate_predictions(session)
            for line in await SYNC.journal_and_settle(self):
                log.info("track record: %s", line)
        except Exception:
            log.exception("scheduled data sync failed")

    @sync_data.before_loop
    async def before_sync(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=60)
    async def refresh_odds(self):
        """Keep prices fresh between full syncs (provider caches protect paid quotas)."""
        try:
            for line in await SYNC.sync_odds_all(self):
                log.info("odds refresh: %s", line)
        except Exception:
            log.exception("odds refresh failed")

    @refresh_odds.before_loop
    async def before_refresh_odds(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=60)
    async def elite_alerts(self):
        """Post new elite-tier selections to ALERTS_CHANNEL_ID once each."""
        from football_hunter.intel_commands import publish_elite_alerts

        raw_channel_id = (self.settings.alerts_channel_id or os.getenv("ALERTS_CHANNEL_ID", "")).strip()
        if not raw_channel_id.isdigit():
            return
        try:
            channel = self.get_channel(int(raw_channel_id)) or await self.fetch_channel(int(raw_channel_id))
            posted = await publish_elite_alerts(self, channel)
            if posted:
                log.info("Published %s elite alerts", posted)
        except (discord.Forbidden, discord.NotFound):
            log.error("Cannot access ALERTS_CHANNEL_ID; check the channel ID and bot permissions")
        except Exception:
            log.exception("Elite alert generation failed")

    @elite_alerts.before_loop
    async def before_elite_alerts(self):
        await self.wait_until_ready()

    async def _channel(self, *candidates: str):
        for raw in candidates:
            raw = (raw or "").strip()
            if raw.isdigit():
                return self.get_channel(int(raw)) or await self.fetch_channel(int(raw))
        return None

    @tasks.loop(minutes=15)
    async def steam_watch(self):
        """Poll the sharp feed often and alert on sudden moves of the sharp line."""
        from football_hunter.intel_commands import publish_steam_alerts

        if not self.settings.steam_enabled:
            return
        for provider in self.odds_providers:
            if not getattr(provider, "live_sharp", False):
                continue
            try:
                async with self.sync_lock:
                    with session_scope() as session:
                        count, errors = await S.sync_odds(session, provider)
                if errors:
                    log.warning("steam watch %s: %s", provider.name, "; ".join(errors))
            except Exception:
                log.exception("steam watch could not refresh %s", provider.name)
        try:
            channel = await self._channel(self.settings.steam_alerts_channel_id, self.settings.alerts_channel_id,
                                          os.getenv("ALERTS_CHANNEL_ID", ""))
        except (discord.Forbidden, discord.NotFound):
            log.error("Cannot access the steam alerts channel; check the channel ID and bot permissions")
            channel = None
        try:
            posted = await publish_steam_alerts(self, channel)
            if posted:
                log.info("Published %s steam alerts", posted)
        except Exception:
            log.exception("Steam alert generation failed")
        try:  # keep /record, /steam and the web page current between the 6-hour syncs
            from football_hunter import steam as STEAM
            from football_hunter import track_record as TR

            async with self.sync_lock:
                with session_scope() as session:
                    TR.settle_picks(session)
                    STEAM.settle_alerts(session)
        except Exception:
            log.exception("Settlement between syncs failed")

    @steam_watch.before_loop
    async def before_steam_watch(self):
        await self.wait_until_ready()

    @tasks.loop(minutes=20)
    async def daily_elite_post(self):
        """Post the day's elite picks once, at the configured Amsterdam hour."""
        from zoneinfo import ZoneInfo

        from football_hunter.intel_commands import publish_daily_elite

        if datetime.now(ZoneInfo("Europe/Amsterdam")).hour < int(self.settings.daily_elite_hour):
            return
        try:
            channel = await self._channel(self.settings.daily_elite_channel_id, self.settings.alerts_channel_id,
                                          os.getenv("ALERTS_CHANNEL_ID", ""))
        except (discord.Forbidden, discord.NotFound):
            log.error("Cannot access the daily elite channel; check the channel ID and bot permissions")
            return
        if channel is None:
            return
        try:
            posted = await publish_daily_elite(self, channel)
            if posted:
                log.info("Published %s daily elite picks", posted)
        except Exception:
            log.exception("Daily elite publication failed")

    @daily_elite_post.before_loop
    async def before_daily_elite(self):
        await self.wait_until_ready()



    @tasks.loop(minutes=15)
    async def daily_ucl_cards(self):
        """Prepare tomorrow's UCL cards daily after 18:00 Amsterdam time."""
        from zoneinfo import ZoneInfo
        from football_hunter.ucl_cards import publish_daily_ucl_cards

        raw_channel_id = os.getenv("UCL_CARDS_CHANNEL_ID", "").strip()
        if not raw_channel_id.isdigit():
            return

        local_now = datetime.now(ZoneInfo("Europe/Amsterdam"))
        if local_now.hour < 18:
            return

        try:
            channel_id = int(raw_channel_id)
            channel = self.get_channel(channel_id)
            if channel is None:
                channel = await self.fetch_channel(channel_id)
            posted = await publish_daily_ucl_cards(self, channel)
            if posted:
                log.info("Daily Champions League cards published for tomorrow")
        except discord.Forbidden:
            log.error("Cannot access UCL_CARDS_CHANNEL_ID; check bot channel permissions")
        except discord.NotFound:
            log.error("UCL_CARDS_CHANNEL_ID does not identify an accessible channel")
        except Exception:
            log.exception("Daily Champions League card generation failed")

    @daily_ucl_cards.before_loop
    async def before_daily_ucl_cards(self):
        await self.wait_until_ready()

def bridge_port() -> int:
    """The web server port: PORT from the environment, 8080 when unset or empty.

    .env.example ships an empty "PORT=", and dotenv passes it on as "", so a plain
    int(os.getenv("PORT", "8080")) crashed the bot on a fresh .env.
    """
    return int(os.getenv("PORT", "").strip() or "8080")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    token = settings.discord_token.strip()
    if not token:
        raise SystemExit("DISCORD_TOKEN is required. Create a Discord application and add its bot token in Railway.")
    init_db(settings.sync_database_url, create_all=False)
    bot = FootballHunter()
    from football_hunter.performance import page_enabled

    if os.getenv("BRIDGE_API_TOKEN", "").strip() or page_enabled():
        import uvicorn
        port = bridge_port()
        thread = threading.Thread(target=uvicorn.run, args=("football_hunter.bridge:app",), kwargs={"host": "0.0.0.0", "port": port, "log_level": "warning"}, daemon=True, name="football-hunter-bridge")
        thread.start()
        log.info("Authenticated Custom GPT bridge starting on port %s", port)
        log.info("Web performance page %s", "enabled at /performance" if page_enabled()
                 else "disabled; set PERFORMANCE_PAGE_TOKEN to enable it")
    else:
        log.info("Custom GPT bridge disabled; set BRIDGE_API_TOKEN to enable it")
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
