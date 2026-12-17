from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    discord_token: str = ""
    database_url: str = "sqlite:///football_hunter.db"
    discord_allowed_user_ids: str = ""
    football_data_api_key: str = ""
    sportmonks_api_key: str = ""
    api_football_key: str = ""
    pinnfeed_key: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    cerebras_api_key: str = ""
    openrouter_api_key: str = ""
    ai_daily_request_budget: int = 50
    mistral_api_key: str = ""
    github_models_token: str = ""
    sambanova_api_key: str = ""
    nvidia_api_key: str = ""
    huggingface_api_key: str = ""
    mistral_model: str = "mistral-small-latest"
    github_models_model: str = "openai/gpt-4o-mini"
    sambanova_model: str = "Meta-Llama-3.3-70B-Instruct"
    nvidia_model: str = "meta/llama-3.3-70b-instruct"
    huggingface_model: str = "meta-llama/Llama-3.3-70B-Instruct"
    gemini_model: str = "gemini-3.8-flash"
    groq_model: str = "llama-3.3-70b-versatile"
    cerebras_model: str = "llama3.1-8b"
    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    default_language: str = "ar"
    max_data_age_hours: int = 24
    ocr_min_confidence: float = 60.0
    redis_url: str = ""
    bridge_api_token: str = ""

    # Additional market and football data sources
    odds_api_key: str = ""
    odds_api_sports: str = ("soccer_epl,soccer_spain_la_liga,soccer_germany_bundesliga,soccer_italy_serie_a,"
                            "soccer_france_ligue_one,soccer_uefa_champs_league")
    odds_api_regions: str = "eu,uk"
    odds_api_markets: str = "h2h,totals"
    odds_api_reserve: int = 50
    odds_api_min_interval_hours: float = 24.0
    oddspapi_key: str = ""
    oddspapi_bookmakers: str = "bet365,1xbet,sbobet"
    oddspapi_tournaments: str = "england/premier-league,spain/laliga,germany/bundesliga,italy/serie-a,france/ligue-1"
    oddspapi_min_interval_hours: float = 12.0
    oddspapi_reserve: int = 20
    oddspapi_monthly_limit: int = 250  # free plan
    oddspapi_cache_dir: str = "data/cache/oddspapi"
    oddspapi_usage_path: str = "data/oddspapi_usage.json"
    football_data_uk_enabled: bool = True
    football_data_uk_leagues: str = "E0,E1,E2,E3,EC,SP1,SP2,D1,D2,I1,I2,F1,F2,N1,P1,B1,T1,G1,SC0,SC1,SC2,SC3,ARG,AUT,BRA,CHN,DNK,FIN,IRL,JPN,MEX,NOR,POL,ROU,SWE,SWZ,USA"
    football_data_uk_history_seasons: int = 3
    # OpenLigaDB is a public, keyless fixture/results source.
    openligadb_enabled: bool = True
    openligadb_leagues: str = "bl1,bl2,bl3"
    openligadb_season: int = 0  # 0 = infer current season start year
    espn_enabled: bool = True
    espn_leagues: str = ""  # empty = built-in list: top flights, second/third tiers, cups, UEFA
    clubelo_enabled: bool = True
    news_enabled: bool = True
    odds_refresh_minutes: int = 60
    # How far ahead fixtures are stored. Odds providers quote up to two weeks out, and a
    # price whose fixture is not stored yet is discarded, so this must not be shorter than
    # the odds horizon. Widening it costs no extra API calls: one request carries the range.
    fixture_window_days: int = 10

    # Smart web extractor (public pages only; no login, paywall or anti-bot bypass)
    web_extract_enabled: bool = True
    web_extract_allowed_domains: str = ""
    web_extract_max_bytes: int = 3_000_000

    # Intelligence engine thresholds and automatic alerts
    strongest_min_score: int = 65
    strongest_min_conservative_ev: float = 0.02
    strongest_min_probability: float = 0.60
    alerts_channel_id: str = ""

    # Sudden sharp price moves (steam alerts)
    steam_enabled: bool = True
    steam_refresh_minutes: int = 15  # how often the sharp feed (PinnFeed) is polled
    steam_min_move: float = 0.03  # no-vig probability points
    steam_window_hours: float = 6.0
    steam_alerts_channel_id: str = ""  # falls back to ALERTS_CHANNEL_ID

    # Daily elite picks posted automatically once a day
    daily_elite_channel_id: str = ""  # falls back to ALERTS_CHANNEL_ID
    daily_elite_hour: int = 10  # Europe/Amsterdam hour to post at
    daily_elite_limit: int = 10
    daily_elite_min_probability: int = 0  # percent; 0 = use STRONGEST_MIN_PROBABILITY

    # Web performance page (/performance on the bridge web server)
    performance_page_token: str = ""  # >= 16 characters; open the page with ?key=<token>
    performance_page_public: bool = False  # true = no key needed

    @property
    def allowed_ids(self) -> set[int]:
        raw = self.discord_allowed_user_ids or ""
        return {int(x) for x in raw.split(",") if x.strip().isdigit()}

    @property
    def sync_database_url(self) -> str:
        url = self.database_url
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql+psycopg2://", 1)
        elif url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
