from datetime import date, datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index,
                        Integer, event, false,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    discord_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    language: Mapped[str] = mapped_column(String(2), default="ar")
    risk_preference: Mapped[str] = mapped_column(String(10), default="medium")
    bankroll: Mapped[float] = mapped_column(Float, default=0.0)
    daily_loss_limit: Mapped[float] = mapped_column(Float, default=0.0)
    weekly_loss_limit: Mapped[float] = mapped_column(Float, default=0.0)
    max_stake_pct: Mapped[float] = mapped_column(Float, default=0.02)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DataSource(Base):
    __tablename__ = "data_sources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    reliability: Mapped[float] = mapped_column(Float, default=0.5)
    successes: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(24))
    last_fixture_count: Mapped[int | None] = mapped_column(Integer)


class ApiQuotaUsage(Base):
    __tablename__ = "api_quota_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), unique=True)
    quota_date: Mapped[date] = mapped_column(Date)
    requests_used: Mapped[int] = mapped_column(Integer, default=0)
    daily_limit: Mapped[int | None] = mapped_column(Integer)
    requests_remaining: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class League(Base):
    __tablename__ = "leagues"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    country: Mapped[str | None] = mapped_column(String(64))


class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    normalized_name: Mapped[str] = mapped_column(String(128), unique=True)
    elo: Mapped[float] = mapped_column(Float, default=1500.0)


class Fixture(Base):
    __tablename__ = "fixtures"
    __table_args__ = (UniqueConstraint("source", "external_id"),
                      Index("ix_fixtures_kickoff", "kickoff"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str] = mapped_column(String(64))
    league_id: Mapped[int | None] = mapped_column(ForeignKey("leagues.id"))
    home_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    away_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    kickoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="SCHEDULED")
    home_goals: Mapped[int | None] = mapped_column(Integer)
    away_goals: Mapped[int | None] = mapped_column(Integer)
    # Shots and shots on target of finished matches (football-data.co.uk); a less noisy
    # strength signal than goals for the scoring model.
    home_shots: Mapped[int | None] = mapped_column(Integer)
    away_shots: Mapped[int | None] = mapped_column(Integer)
    home_shots_target: Mapped[int | None] = mapped_column(Integer)
    away_shots_target: Mapped[int | None] = mapped_column(Integer)
    # Corners, cards and fouls of finished matches (football-data.co.uk): descriptive match
    # statistics for team form and the corners/cards tools.
    home_corners: Mapped[int | None] = mapped_column(Integer)
    away_corners: Mapped[int | None] = mapped_column(Integer)
    home_yellows: Mapped[int | None] = mapped_column(Integer)
    away_yellows: Mapped[int | None] = mapped_column(Integer)
    home_reds: Mapped[int | None] = mapped_column(Integer)
    away_reds: Mapped[int | None] = mapped_column(Integer)
    home_fouls: Mapped[int | None] = mapped_column(Integer)
    away_fouls: Mapped[int | None] = mapped_column(Integer)
    # Score at half time: lets the halves engine model each half separately.
    home_half_goals: Mapped[int | None] = mapped_column(Integer)
    away_half_goals: Mapped[int | None] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    league: Mapped[League | None] = relationship()
    home_team: Mapped[Team] = relationship(foreign_keys=[home_team_id])
    away_team: Mapped[Team] = relationship(foreign_keys=[away_team_id])


class MatchStatistic(Base):
    __tablename__ = "match_statistics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    stats: Mapped[dict] = mapped_column(JSON, default=dict)  # xg, shots, corners...
    source: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlayerStatistic(Base):
    __tablename__ = "player_statistics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    player_name: Mapped[str] = mapped_column(String(128))
    stats: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Injury(Base):
    __tablename__ = "injuries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    player_name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16), default="injury")  # injury|suspension
    source: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lineup(Base):
    __tablename__ = "lineups"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    players: Mapped[list] = mapped_column(JSON, default=list)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Bookmaker(Base):
    __tablename__ = "bookmakers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(64), unique=True)


class OddsHistory(Base):
    __tablename__ = "odds_history"
    __table_args__ = (Index("ix_odds_fixture_market", "fixture_id", "market"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"))
    bookmaker_id: Mapped[int] = mapped_column(ForeignKey("bookmakers.id"))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    odds: Mapped[float] = mapped_column(Float)
    is_opening: Mapped[bool] = mapped_column(Boolean, default=False)
    # Mo Picks (plan 5.2 "odds_snapshots"): the snapshot taken ~5 minutes before kickoff for CLV.
    is_closing: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    source: Mapped[str] = mapped_column(String(64))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExternalSignal(Base):
    """Probability published by an external model (e.g. ClubElo) for a stored fixture."""
    __tablename__ = "external_signals"
    __table_args__ = (UniqueConstraint("fixture_id", "source", "market", "selection", name="uq_external_signal"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    source: Mapped[str] = mapped_column(String(64))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    probability: Mapped[float] = mapped_column(Float)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrackedPick(Base):
    """A selection the bot published, frozen at publication time and settled after the match.

    This is the bot's own audited track record: price taken, result, profit in units and
    closing-line value (CLV) against the sharp closing price.
    """
    __tablename__ = "tracked_picks"
    __table_args__ = (UniqueConstraint("fixture_id", "market", "selection", name="uq_tracked_pick"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    origin: Mapped[str] = mapped_column(String(16))  # strongest | alert | auto
    mode: Mapped[str] = mapped_column(String(16))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    label: Mapped[str] = mapped_column(String(64))
    tier: Mapped[str | None] = mapped_column(String(32))
    score: Mapped[int] = mapped_column(Integer)
    probability: Mapped[float] = mapped_column(Float)
    conservative: Mapped[float] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    bookmaker: Mapped[str | None] = mapped_column(String(64))
    conservative_ev: Mapped[float | None] = mapped_column(Float)
    market_probability: Mapped[float | None] = mapped_column(Float)
    kickoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(8), default="pending")  # pending | won | lost | void
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    home_goals: Mapped[int | None] = mapped_column(Integer)
    away_goals: Mapped[int | None] = mapped_column(Integer)
    profit: Mapped[float | None] = mapped_column(Float)
    closing_probability: Mapped[float | None] = mapped_column(Float)
    clv: Mapped[float | None] = mapped_column(Float)
    clv_source: Mapped[str | None] = mapped_column(String(16))  # closing | pre_kickoff


class UploadedImage(Base):
    __tablename__ = "uploaded_images"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    path: Mapped[str] = mapped_column(String(256))
    ocr_text: Mapped[str | None] = mapped_column(Text)
    ocr_confidence: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExtractedTicket(Base):
    __tablename__ = "extracted_tickets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    image_id: Mapped[int | None] = mapped_column(ForeignKey("uploaded_images.id"))
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    # extracted = straight from OCR; confirmed = user checked; verified = matched to official result
    verification: Mapped[str] = mapped_column(String(16), default="extracted")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HistoricalBet(Base):
    __tablename__ = "historical_bets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("extracted_tickets.id"))
    home_team: Mapped[str | None] = mapped_column(String(128))
    away_team: Mapped[str | None] = mapped_column(String(128))
    league: Mapped[str | None] = mapped_column(String(128))
    market: Mapped[str | None] = mapped_column(String(32))
    selection: Mapped[str | None] = mapped_column(String(64))
    odds: Mapped[float | None] = mapped_column(Float)
    stake: Mapped[float | None] = mapped_column(Float)
    result: Mapped[str | None] = mapped_column(String(8))  # won|lost|void|pending
    is_accumulator: Mapped[bool] = mapped_column(Boolean, default=False)
    verification: Mapped[str] = mapped_column(String(16), default="confirmed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (UniqueConstraint("fixture_id", "market", "selection", "model_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    probability: Mapped[float] = mapped_column(Float)  # the final probability (plan 5.2 "p_final")
    model_version: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[bool | None] = mapped_column(Boolean)
    # Mo Picks (plan 3.3): the components blended into ``probability``. Null for older rows.
    p_pinnacle: Mapped[float | None] = mapped_column(Float)
    p_model: Mapped[float | None] = mapped_column(Float)
    p_elo: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GeneratedTicket(Base):
    __tablename__ = "generated_tickets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    risk: Mapped[str] = mapped_column(String(8))
    combined_odds: Mapped[float] = mapped_column(Float)
    combined_probability: Mapped[float] = mapped_column(Float)
    model_version: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    selections: Mapped[list["TicketSelection"]] = relationship(cascade="all, delete-orphan")


class TicketSelection(Base):
    __tablename__ = "ticket_selections"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("generated_tickets.id"), index=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    odds: Mapped[float] = mapped_column(Float)
    probability: Mapped[float] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(Text)


class ModelPerformance(Base):
    __tablename__ = "model_performance"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_version: Mapped[str] = mapped_column(String(32), index=True)
    market: Mapped[str] = mapped_column(String(32))
    n: Mapped[int] = mapped_column(Integer)
    brier: Mapped[float] = mapped_column(Float)
    log_loss: Mapped[float] = mapped_column(Float)
    accuracy: Mapped[float] = mapped_column(Float)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BankrollTransaction(Base):
    __tablename__ = "bankroll_transactions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # deposit|withdraw|stake|payout
    amount: Mapped[float] = mapped_column(Float)  # signed: negative reduces bankroll
    note: Mapped[str | None] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    sent: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceAlert(Base):
    """A sudden move of the sharp line (steam), frozen when detected and audited after kickoff.

    Answers whether the bot's steam alerts carry information: did the line keep moving
    to the close, did the selection win as often as the new price implied, and what did
    taking the lagging price return.
    """
    __tablename__ = "price_alerts"
    __table_args__ = (UniqueConstraint("fixture_id", "market", "selection", "level", name="uq_price_alert"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    level: Mapped[int] = mapped_column(Integer)  # 1 = first threshold crossed, 2 = move doubled, ...
    book: Mapped[str] = mapped_column(String(64))
    price_before: Mapped[float] = mapped_column(Float)
    price_now: Mapped[float] = mapped_column(Float)
    prob_before: Mapped[float] = mapped_column(Float)
    prob_now: Mapped[float] = mapped_column(Float)
    reference_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    moved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    best_price: Mapped[float | None] = mapped_column(Float)  # a soft book still offering more than the new line
    best_book: Mapped[str | None] = mapped_column(String(64))
    kickoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    posted: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(8), default="pending")  # pending | won | lost | void
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    home_goals: Mapped[int | None] = mapped_column(Integer)
    away_goals: Mapped[int | None] = mapped_column(Integer)
    closing_probability: Mapped[float | None] = mapped_column(Float)
    clv_source: Mapped[str | None] = mapped_column(String(16))


# --------------------------------------------------------------------------- Mo Picks (MO_MASTER_PLAN.md 5.2)
# Additive tables for the value-picks engine. They live next to the existing ones and do not
# replace ``tracked_picks`` (the Discord bot's own track record), which keeps working unchanged.

PICK_RESULTS = ("win", "loss", "push", "void")


class Pick(Base):
    """A value pick, frozen at creation. Updates and deletes are refused by the ORM and the database."""
    __tablename__ = "picks"
    __table_args__ = (UniqueConstraint("fixture_id", "market", "selection", name="uq_pick_selection"),
                      CheckConstraint("odds_taken > 1", name="ck_pick_odds"),
                      CheckConstraint("strength >= 0 AND strength <= 100", name="ck_pick_strength"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    odds_taken: Mapped[float] = mapped_column(Float)
    bookmaker: Mapped[str] = mapped_column(String(64))
    p_final: Mapped[float] = mapped_column(Float)
    ev: Mapped[float] = mapped_column(Float)
    edge: Mapped[float] = mapped_column(Float)
    strength: Mapped[float] = mapped_column(Float)
    tier: Mapped[str] = mapped_column(String(8))  # gold | silver | bronze
    stake_suggested: Mapped[float] = mapped_column(Float)
    low_confidence: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    model_version: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class PickImmutableError(RuntimeError):
    pass


@event.listens_for(Pick, "before_update")
def _refuse_pick_update(mapper, connection, target):
    raise PickImmutableError("picks are immutable: a pick cannot be changed after it is created")


@event.listens_for(Pick, "before_delete")
def _refuse_pick_delete(mapper, connection, target):
    raise PickImmutableError("picks are immutable: a pick cannot be deleted")


@event.listens_for(Pick.__table__, "after_create")
def _install_pick_triggers(table, connection, **kw):
    from football_hunter.db import immutability
    immutability.install(connection)


class PickResult(Base):
    """Settlement of a pick, written after the match (the pick itself never changes)."""
    __tablename__ = "pick_results"
    __table_args__ = (CheckConstraint("result IN ('win', 'loss', 'push', 'void')", name="ck_pick_result"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pick_id: Mapped[int] = mapped_column(ForeignKey("picks.id"), unique=True)
    result: Mapped[str] = mapped_column(String(8))
    profit_units: Mapped[float] = mapped_column(Float)
    closing_odds: Mapped[float | None] = mapped_column(Float)
    clv_pct: Mapped[float | None] = mapped_column(Float)
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserBet(Base):
    """'I placed this bet': what the user actually staked, at what price."""
    __tablename__ = "user_bets"
    __table_args__ = (CheckConstraint("stake_actual > 0", name="ck_user_bet_stake"),
                      CheckConstraint("odds_actual > 1", name="ck_user_bet_odds"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pick_id: Mapped[int] = mapped_column(ForeignKey("picks.id"), index=True)
    stake_actual: Mapped[float] = mapped_column(Float)
    odds_actual: Mapped[float] = mapped_column(Float)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AppSetting(Base):
    """Key/value user settings (bankroll, Kelly multiplier, caps, favourite leagues, ...)."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PriceSnapshot(Base):
    """One bookmaker price at one moment (Unibet edge): the raw material for margin, lag and
    draw-pricing studies. Rows are only ever added; a re-read of a cached fetch adds nothing."""
    __tablename__ = "price_snapshots"
    __table_args__ = (
        UniqueConstraint("bookmaker", "market", "selection", "home_key", "away_key", "kickoff",
                         "captured_at", name="uq_price_snapshot"),
        Index("ix_price_snapshots_match", "home_key", "away_key", "kickoff"),
        Index("ix_price_snapshots_captured", "captured_at"),
        CheckConstraint("odds > 1", name="ck_price_snapshot_odds"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32), default="oddspapi")
    league: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tournament_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kickoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    home: Mapped[str] = mapped_column(String(128))
    away: Mapped[str] = mapped_column(String(128))
    home_key: Mapped[str] = mapped_column(String(128))
    away_key: Mapped[str] = mapped_column(String(128))
    bookmaker: Mapped[str] = mapped_column(String(64))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    odds: Mapped[float] = mapped_column(Float)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UnibetBet(Base):
    """A bet the user placed at Unibet NL, with its closing-line value against Pinnacle's close."""
    __tablename__ = "unibet_bets"
    __table_args__ = (CheckConstraint("odds_taken > 1", name="ck_unibet_bet_odds"),
                      CheckConstraint("stake > 0", name="ck_unibet_bet_stake"),
                      Index("ix_unibet_bets_match", "home_key", "away_key", "kickoff"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    league: Mapped[str | None] = mapped_column(String(16), nullable=True)
    kickoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    home: Mapped[str] = mapped_column(String(128))
    away: Mapped[str] = mapped_column(String(128))
    home_key: Mapped[str] = mapped_column(String(128))
    away_key: Mapped[str] = mapped_column(String(128))
    market: Mapped[str] = mapped_column(String(32))
    selection: Mapped[str] = mapped_column(String(32))
    odds_taken: Mapped[float] = mapped_column(Float)
    stake: Mapped[float] = mapped_column(Float)
    fair_prob_at_bet: Mapped[float | None] = mapped_column(Float, nullable=True)
    ev_at_bet: Mapped[float | None] = mapped_column(Float, nullable=True)
    close_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fair_close_prob: Mapped[float | None] = mapped_column(Float, nullable=True)
    clv: Mapped[float | None] = mapped_column(Float, nullable=True)
    result: Mapped[str | None] = mapped_column(String(8), nullable=True)  # won / lost
    profit: Mapped[float | None] = mapped_column(Float, nullable=True)
