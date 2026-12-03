from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON, TypeDecorator

from packages.database.base import Base
from packages.database.clock import monotonic_utc_now


class PortableJSON(TypeDecorator[dict[str, Any]]):
    """Use JSONB in PostgreSQL and JSON for lightweight SQLite tests."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('ADMIN', 'TRADER', 'VIEWER')", name="ck_users_role"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16), default="VIEWER", server_default="VIEWER")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (Index("ix_auth_sessions_user_created", "user_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmailVerification(Base):
    """A pending or completed sign-up email check. A user with no row predates the check."""

    __tablename__ = "email_verifications"

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 of the link token
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint("lot_size > 0", name="ck_instruments_lot_size_positive"),
        CheckConstraint("tick_size > 0", name="ck_instruments_tick_size_positive"),
        CheckConstraint(
            "instrument_type IN ('INDEX', 'EQUITY', 'ETF', 'FUTURE', 'OPTION')",
            name="ck_instruments_type",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'INACTIVE', 'EXPIRED')", name="ck_instruments_status"
        ),
        CheckConstraint(
            "option_type IN ('CE', 'PE') OR option_type IS NULL", name="ck_instruments_option_type"
        ),
        CheckConstraint(
            "(instrument_type = 'OPTION' AND expiry IS NOT NULL AND strike IS NOT NULL "
            "AND option_type IN ('CE', 'PE')) OR "
            "(instrument_type IN ('INDEX', 'EQUITY', 'ETF') "
            "AND expiry IS NULL AND strike IS NULL AND option_type IS NULL) OR "
            "(instrument_type = 'FUTURE' AND expiry IS NOT NULL AND strike IS NULL "
            "AND option_type IS NULL)",
            name="ck_instruments_option_fields",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="ck_instruments_effective_range",
        ),
        UniqueConstraint(
            "exchange", "instrument_token", "effective_from", name="uq_instruments_token_version"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    exchange: Mapped[str] = mapped_column(String(16))
    segment: Mapped[str] = mapped_column(String(32))
    instrument_token: Mapped[str] = mapped_column(String(128))
    trading_symbol: Mapped[str] = mapped_column(String(128), index=True)
    underlying: Mapped[str] = mapped_column(String(32), index=True)
    instrument_type: Mapped[str] = mapped_column(String(32))
    expiry: Mapped[date | None] = mapped_column(Date)
    strike: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    option_type: Mapped[str | None] = mapped_column(String(2))
    lot_size: Mapped[int] = mapped_column(Integer)
    tick_size: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", server_default="ACTIVE")
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str] = mapped_column(String(64))


class WatchlistItem(Base):
    __tablename__ = "watchlist_items"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", "instrument_key", name="uq_watchlist_user_key"),
        Index("ix_watchlist_user_created", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str] = mapped_column(String(160))
    trading_symbol: Mapped[str] = mapped_column(String(128))
    name: Mapped[str | None] = mapped_column(String(256))
    exchange: Mapped[str] = mapped_column(String(16))
    segment: Mapped[str] = mapped_column(String(32))
    instrument_type: Mapped[str] = mapped_column(String(24))
    expiry: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index(
            "ix_audit_events_owner_correlation_type_created",
            "actor_user_id", "correlation_id", "event_type", "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    actor_user_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("users.id"))
    event_type: Mapped[str] = mapped_column(String(128))
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    details: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=monotonic_utc_now,
        server_default=func.now(),
    )


class PaperAccount(Base):
    __tablename__ = "paper_accounts"
    __table_args__ = (
        CheckConstraint("initial_cash > 0", name="ck_paper_initial_cash_positive"),
        CheckConstraint("cash_balance >= 0", name="ck_paper_cash_balance_nonnegative"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), unique=True)
    initial_cash: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    cash_balance: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    kill_switch_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperTrade(Base):
    __tablename__ = "paper_trades"
    __table_args__ = (
        CheckConstraint("lots > 0", name="ck_paper_trade_lots_positive"),
        CheckConstraint("lot_size > 0", name="ck_paper_trade_lot_size_positive"),
        CheckConstraint("max_loss >= 0", name="ck_paper_trade_max_loss_nonnegative"),
        CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_paper_trade_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("paper_accounts.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    strategy_key: Mapped[str] = mapped_column(String(64))
    strategy_name: Mapped[str] = mapped_column(String(128))
    underlying: Mapped[str] = mapped_column(String(32))
    expiry: Mapped[date] = mapped_column(Date)
    reference_strike: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    lots: Mapped[int] = mapped_column(Integer)
    lot_size: Mapped[int] = mapped_column(Integer)
    max_loss: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    entry_cash_flow: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    entry_rule_snapshot: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON, default=dict, server_default=text("'{}'")
    )
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    stop_loss_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    target_profit_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    trailing_stop_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    peak_unrealized_pnl: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal(0), server_default="0"
    )
    exit_reason: Mapped[str | None] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16), default="OPEN", server_default="OPEN")
    legs: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaperOrder(Base):
    __tablename__ = "paper_orders"
    __table_args__ = (
        CheckConstraint("action IN ('OPEN', 'CLOSE')", name="ck_paper_order_action"),
        CheckConstraint("status = 'EXECUTED'", name="ck_paper_order_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("paper_accounts.id"), index=True)
    trade_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("paper_trades.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16), default="EXECUTED", server_default="EXECUTED")
    net_cash_flow: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    fill_snapshot: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperCapitalAdjustment(Base):
    """Auditable positive-only simulated cash funding for an F&O paper account."""

    __tablename__ = "paper_capital_adjustments"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "idempotency_key", name="uq_paper_capital_adjustment_key"
        ),
        CheckConstraint("cash_delta > 0", name="ck_paper_capital_adjustment_positive"),
        CheckConstraint(
            "cash_after = cash_before + cash_delta",
            name="ck_paper_capital_adjustment_balance",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("paper_accounts.id"), index=True
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    cash_before: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    cash_delta: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    cash_after: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )


class UserNotification(Base):
    __tablename__ = "user_notifications"
    __table_args__ = (Index("ix_user_notifications_user_created", "user_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(160))
    message: Mapped[str] = mapped_column(String(512))
    details: Mapped[dict[str, Any]] = mapped_column(
        PortableJSON, default=dict, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BacktestRun(Base):
    __tablename__ = "backtest_runs"
    __table_args__ = (Index("ix_backtest_runs_user_created", "user_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    result_data: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperStrategyPreset(Base):
    __tablename__ = "paper_strategy_presets"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_paper_strategy_presets_user_name"),
        Index("ix_paper_strategy_presets_user_created", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    strategy_key: Mapped[str] = mapped_column(String(64))
    entry_conditions: Mapped[list[dict[str, Any]]] = mapped_column(PortableJSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StrategyVersion(Base):
    __tablename__ = "strategy_versions"
    __table_args__ = (
        UniqueConstraint("user_id", "name", "version_number", name="uq_strategy_version_number"),
        Index("ix_strategy_versions_user_name", "user_id", "name"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(64))
    version_number: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    definition_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperEntryCommand(Base):
    __tablename__ = "paper_entry_commands"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_paper_entry_command"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    trade_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("paper_trades.id"))
    response_data: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaperDeployment(Base):
    """An armed paper rule that waits for a later qualifying market check.

    Option fills link through trade_id; futures fills link through
    PaperFuturesTrade.deployment_id.
    """

    __tablename__ = "paper_deployments"
    __table_args__ = (
        UniqueConstraint("user_id", "command_key", name="uq_paper_deployment_command"),
        CheckConstraint(
            "instrument_kind IN ('OPTION', 'FUTURES')", name="ck_paper_deployment_instrument_kind"
        ),
        Index("ix_paper_deployment_status", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    command_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    request_data: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    instrument_kind: Mapped[str] = mapped_column(
        String(12), default="OPTION", server_default="OPTION"
    )
    status: Mapped[str] = mapped_column(String(24))
    detail: Mapped[str] = mapped_column(String(256))
    trade_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("paper_trades.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EquityAccount(Base):
    __tablename__ = "equity_accounts"

    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), primary_key=True)
    initial_cash: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal("1000000"), server_default="1000000.00"
    )
    cash: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("1000000"))


class EquityCashEvent(Base):
    """Append-only paper cash trail; a legacy checkpoint does not invent past fills."""

    __tablename__ = "equity_cash_events"
    __table_args__ = (
        UniqueConstraint("user_id", "event_key", name="uq_equity_cash_event_key"),
        Index("ix_equity_cash_user_id", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False)
    event_key: Mapped[str] = mapped_column(String(128), nullable=False)
    deployment_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    delta: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    cash_after: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc),
        server_default=func.now(), nullable=False,
    )


class EquityDeployment(Base):
    __tablename__ = "equity_deployments"
    __table_args__ = (
        UniqueConstraint("user_id", "command_key", name="uq_equity_command"),
        Index("ix_equity_user_status", "user_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"))
    command_key: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str] = mapped_column(String(160))
    symbol: Mapped[str] = mapped_column(String(128))
    strategy: Mapped[str] = mapped_column(String(32))
    version: Mapped[str] = mapped_column(String(32))
    budget: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    risk_budget: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    status: Mapped[str] = mapped_column(String(32))
    state: Mapped[dict[str, Any]] = mapped_column(PortableJSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EquityValidationStudy(Base):
    """Immutable account-scoped generations of equity validation evidence."""

    __tablename__ = "equity_validation_studies"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "provider", "instrument_key", "generation",
            name="uq_equity_validation_generation",
        ),
        UniqueConstraint("parent_study_id", name="uq_equity_validation_parent"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    parent_study_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("equity_validation_studies.id", name="fk_equity_validation_parent"),
        nullable=True,
    )
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str] = mapped_column(String(160))
    symbol: Mapped[str] = mapped_column(String(128))
    rule_version: Mapped[str] = mapped_column(String(32))
    allocation: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    risk_budget: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    dataset_digest: Mapped[str] = mapped_column(String(64))
    dataset_manifest: Mapped[dict[str, Any] | None] = mapped_column(
        PortableJSON, nullable=True
    )
    report_digest: Mapped[str] = mapped_column(String(64))
    report: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    frozen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EquityPolicyTrial(Base):
    """One immutable, predeclared exit-policy comparison per frozen study and rule."""

    __tablename__ = "equity_policy_trials"
    __table_args__ = (
        UniqueConstraint(
            "study_id", "strategy", "registry_version", name="uq_equity_policy_trial"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    study_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("equity_validation_studies.id")
    )
    strategy: Mapped[str] = mapped_column(String(32))
    registry_version: Mapped[str] = mapped_column(String(40))
    trial_manifest: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    manifest_digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    result_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyCatalogEntry(Base):
    """Curated, source-linked methods; paper eligibility is explicit."""

    __tablename__ = "strategy_catalog"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24))
    implementation_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer)
    catalog_version: Mapped[str] = mapped_column(String(24))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON)


class WorkerLease(Base):
    __tablename__ = "worker_leases"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    generation: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24))
    detail: Mapped[str] = mapped_column(String(512), default="")


class ResearchCandidate(Base):
    """Frozen account-owned hypotheses; never executable strategy deployments."""
    __tablename__ = "research_candidates"
    __table_args__ = (UniqueConstraint("user_id", "definition_digest",
                                       name="uq_research_candidate_definition"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    definition_digest: Mapped[str] = mapped_column(String(64))
    definition: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchTrial(Base):
    """Predeclared attempts with single-finalization evidence, including failures."""
    __tablename__ = "research_trials"
    __table_args__ = (UniqueConstraint("user_id", "candidate_id", "manifest_digest",
                                       name="uq_research_trial_manifest"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    candidate_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_candidates.id"))
    manifest_digest: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    result_digest: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[dict[str, Any] | None] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResearchExperiment(Base):
    """Frozen account/family budget and study scope; not a promotion decision."""
    __tablename__ = "research_experiments"
    __table_args__ = (
        UniqueConstraint("user_id", "family", name="uq_research_experiment_family"),
        CheckConstraint("budget >= 1 AND budget <= 10000", name="ck_research_budget"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    family: Mapped[str] = mapped_column(String(100))
    budget: Mapped[int] = mapped_column(Integer)
    scope_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchBudgetSlot(Base):
    """An occupied slot stays consumed after success, failure or interruption."""
    __tablename__ = "research_budget_slots"
    __table_args__ = (
        UniqueConstraint("trial_id", name="uq_research_budget_trial"),
        CheckConstraint("slot >= 1 AND slot <= 10000", name="ck_research_slot"),
    )
    experiment_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("research_experiments.id"), primary_key=True,
    )
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    trial_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_trials.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchEvaluation(Base):
    """Frozen typed replay binding and separate engine-owned research evidence."""
    __tablename__ = "research_evaluations"
    trial_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("research_trials.id"), primary_key=True,
    )
    adapter: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    adapter_digest: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any] | None] = mapped_column(PortableJSON)
    result_digest: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ResearchEvidence(Base):
    """Immutable reviewed evidence references; never a promotion decision."""
    __tablename__ = "research_evidence"
    __table_args__ = (
        UniqueConstraint("trial_id", "key", name="uq_research_evidence_trial_key"),
        CheckConstraint(
            "status IN ('PASS', 'FAIL', 'UNKNOWN', 'NOT_APPLICABLE')",
            name="ck_research_evidence_status",
        ),
        CheckConstraint(
            "allowed_use IN ('INSPECT_RESEARCH_RECORDS', 'RESEARCH_ONLY', 'QUALIFIED_PAPER')",
            name="ck_research_evidence_allowed_use",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    trial_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_trials.id"), index=True)
    key: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20))
    detail: Mapped[str] = mapped_column(String(1000))
    artifact_ref: Mapped[str] = mapped_column(String(500))
    artifact_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    artifact_version: Mapped[str] = mapped_column(String(128))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    allowed_use: Mapped[str] = mapped_column(String(32))
    evidence_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchStudy(Base):
    """Immutable account-scoped parent study contract and search budget."""
    __tablename__ = "research_studies"
    __table_args__ = (UniqueConstraint("user_id", "study_key",
                                       name="uq_research_study_key"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    study_key: Mapped[str] = mapped_column(String(100))
    manifest_digest: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchRecommendation(Base):
    """Immutable prospective review/abstention snapshot; never an order."""
    __tablename__ = "research_recommendations"
    __table_args__ = (
        UniqueConstraint("user_id", "snapshot_digest",
                         name="uq_research_recommendation_snapshot"),
        CheckConstraint(
            "decision IN ('ABSTAIN', 'REVIEW_CANDIDATE')",
            name="ck_research_recommendation_decision",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    study_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_studies.id"), index=True)
    decision: Mapped[str] = mapped_column(String(24))
    reason_code: Mapped[str] = mapped_column(String(48))
    snapshot: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    snapshot_digest: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchPolicySet(Base):
    """One frozen, research-only policy comparison bound to a parent study."""
    __tablename__ = "research_policy_sets"
    __table_args__ = (UniqueConstraint("study_id", name="uq_research_policy_set_study"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    study_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_studies.id"), index=True)
    manifest: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    manifest_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchOpportunityEvent(Base):
    """Append-only, unqualified outcome evidence for a research opportunity."""
    __tablename__ = "research_opportunity_events"
    __table_args__ = (
        UniqueConstraint("recommendation_id", "event_key",
                         name="uq_research_opportunity_event_key"),
        CheckConstraint(
            "status IN ('UNRESOLVED', 'SHADOW_NO_FILL', 'SHADOW_REJECTED')",
            name="ck_research_opportunity_event_status",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    recommendation_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("research_recommendations.id"), index=True)
    event_key: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    payload_digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyDrawdownBaseline(Base):
    """Backtest maximum drawdown per lot that paper drawdown is compared against."""

    __tablename__ = "strategy_drawdown_baselines"
    __table_args__ = (
        CheckConstraint("max_drawdown_per_lot >= 0", name="ck_drawdown_baseline_nonnegative"),
        CheckConstraint("trades > 0", name="ck_drawdown_baseline_trades_positive"),
        Index("ix_strategy_drawdown_baselines_key", "strategy_key", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    strategy_key: Mapped[str] = mapped_column(String(64))
    max_drawdown_per_lot: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    trades: Mapped[int] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(128))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StrategyDemotion(Base):
    """An automatic pause on new paper entries for one strategy; exits are never blocked."""

    __tablename__ = "strategy_demotions"
    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'REINSTATED')", name="ck_strategy_demotion_status"),
        Index("ix_strategy_demotions_user_key", "user_id", "strategy_key", "demoted_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    strategy_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(32))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    demoted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reinstated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StrategyEligibilityEvent(Base):
    """Append-only log of every demotion, probation step and promotion of a strategy."""

    __tablename__ = "strategy_eligibility_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('DEMOTED', 'PROBATION_STARTED', 'PROBATION_FAILED', 'PROMOTED', "
            "'REINSTATED')",
            name="ck_strategy_eligibility_event_type",
        ),
        Index("ix_strategy_eligibility_events_user_time", "user_id", "occurred_at"),
        Index("ix_strategy_eligibility_events_demotion", "demotion_id", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"))
    strategy_key: Mapped[str] = mapped_column(String(64))
    demotion_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("strategy_demotions.id"))
    event_type: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(256))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchRuleVersion(Base):
    """One frozen version of a research rule and where the rule engine has it now."""

    __tablename__ = "research_rule_versions"
    __table_args__ = (
        UniqueConstraint("rule_key", "version", name="uq_research_rule_version"),
        CheckConstraint(
            "stage IN ('SHADOW', 'PAPER_APPROVED', 'SUPERSEDED', 'DEMOTED', 'RETIRED')",
            name="ck_research_rule_stage",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    rule_key: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    params: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    forward_from: Mapped[date] = mapped_column(Date)
    stage: Mapped[str] = mapped_column(String(16))
    stage_since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latest_check: Mapped[dict[str, Any]] = mapped_column(PortableJSON, default=dict)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchShadowTrade(Base):
    """A simulated trade of a frozen rule on a session after it was frozen. Never a fill."""

    __tablename__ = "research_shadow_trades"
    __table_args__ = (
        UniqueConstraint("rule_version_id", "session", name="uq_research_shadow_trade_session"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    rule_version_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_rule_versions.id"))
    session: Mapped[date] = mapped_column(Date)
    expiry: Mapped[date] = mapped_column(Date)
    gross_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    charges: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResearchRuleEvent(Base):
    """Append-only trail of every rule engine decision, with the evidence it used."""

    __tablename__ = "research_rule_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('REGISTERED', 'PROMOTED', 'SUPERSEDED', 'DEMOTED', 'ROLLED_BACK', "
            "'RETIRED')",
            name="ck_research_rule_event_type",
        ),
        Index("ix_research_rule_events_time", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    rule_version_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("research_rule_versions.id"))
    rule_key: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(256))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


LEARNING_STAGES = ("UNDERPOWERED", "SHADOW", "PROBATION", "APPROVED", "SUPERSEDED", "DEMOTED",
                   "RETIRED", "BASELINE", "REJECTED")
LEARNING_EVENTS = ("REGISTERED", "REFUSED", "TO_PROBATION", "APPROVED", "SUPERSEDED",
                   "DEMOTED", "ROLLED_BACK", "RETIRED")


class LearningHypothesis(Base):
    """One frozen forward hypothesis of the v2 loop, with its slice of the error budget."""

    __tablename__ = "learning_hypotheses"
    __table_args__ = (
        UniqueConstraint("key", name="uq_learning_hypothesis_key"),
        UniqueConstraint("budget_sequence", name="uq_learning_budget_sequence"),
        CheckConstraint("stage IN ('" + "', '".join(LEARNING_STAGES) + "')",
                        name="ck_learning_stage"),
        CheckConstraint("origin IN ('HUMAN', 'GRID', 'LLM')", name="ck_learning_origin"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    key: Mapped[str] = mapped_column(String(96))
    family: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(32))
    params: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    forward_from: Mapped[date] = mapped_column(Date)
    origin: Mapped[str] = mapped_column(String(8))
    override: Mapped[bool] = mapped_column(Boolean, default=False)
    baseline_key: Mapped[str | None] = mapped_column(String(96))
    rationale: Mapped[str] = mapped_column(Text)
    preregistration: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    budget_sequence: Mapped[int | None] = mapped_column(Integer)
    alpha: Mapped[float | None] = mapped_column(Float)
    stage: Mapped[str] = mapped_column(String(16))
    stage_since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latest_check: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LearningObservation(Base):
    """One forward trade of a hypothesis: simulated in shadow, or filled in paper probation."""

    __tablename__ = "learning_observations"
    __table_args__ = (
        UniqueConstraint("hypothesis_id", "session", "source", name="uq_learning_observation"),
        CheckConstraint("source IN ('SHADOW', 'PAPER')", name="ck_learning_source"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    hypothesis_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("learning_hypotheses.id"),
                                                index=True)
    session: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(8))
    net_pnl: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    max_loss: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    max_gain: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LearningEvent(Base):
    """Append-only trail of every v2 decision, with the evidence it used."""

    __tablename__ = "learning_events"
    __table_args__ = (
        CheckConstraint("event_type IN ('" + "', '".join(LEARNING_EVENTS) + "')",
                        name="ck_learning_event_type"),
        Index("ix_learning_events_time", "occurred_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    hypothesis_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("learning_hypotheses.id"))
    key: Mapped[str] = mapped_column(String(96))
    event_type: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(String(256))
    details: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LiveHaltEvent(Base):
    """Append-only live kill switch: the latest row decides; no row means halted."""

    __tablename__ = "live_halt_events"
    __table_args__ = (Index("ix_live_halt_events_time", "occurred_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    halted: Mapped[bool] = mapped_column(Boolean)
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(256))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                  default=monotonic_utc_now)


class LiveRelease(Base):
    """Owner-signed permission naming one strategy, its lots and loss caps. Revoke, never edit."""

    __tablename__ = "live_releases"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    strategy_key: Mapped[str] = mapped_column(String(64))
    max_lots: Mapped[int] = mapped_column(Integer)
    max_trade_loss: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    daily_loss_cap: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    valid_until: Mapped[date] = mapped_column(Date)
    signature: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=monotonic_utc_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LiveArmEvent(Base):
    """Append-only owner arm per release: the latest row decides; no row means disarmed."""

    __tablename__ = "live_arm_events"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    release_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("live_releases.id"), index=True)
    armed: Mapped[bool] = mapped_column(Boolean)
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(256))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                  default=monotonic_utc_now)


class LiveOrder(Base):
    """One live broker order, kept apart from the paper ledger."""

    __tablename__ = "live_orders"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    release_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("live_releases.id"), index=True)
    tag: Mapped[str] = mapped_column(String(40), unique=True)
    instrument_key: Mapped[str] = mapped_column(String(64))
    side: Mapped[str] = mapped_column(String(4))
    quantity: Mapped[int] = mapped_column(Integer)
    limit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    state: Mapped[str] = mapped_column(String(16))
    filled_quantity: Mapped[int] = mapped_column(Integer, default=0)
    average_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=monotonic_utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=monotonic_utc_now)


class LiveOrderEvent(Base):
    """Append-only trail of every live order state change."""

    __tablename__ = "live_order_events"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("live_orders.id"), index=True)
    state: Mapped[str] = mapped_column(String(16))
    filled_quantity: Mapped[int] = mapped_column(Integer)
    broker_status: Mapped[str | None] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                  default=monotonic_utc_now)


WINGSPAN_FORECAST_STATUSES = ("ISSUED", "ABSTAINED")


class WingspanForecast(Base):
    """One issued research forecast (or abstention): append-only, never edited after issue.

    Simulated statistical estimate for research; nothing reads it for trading, ranking,
    sizing or risk.
    """

    __tablename__ = "wingspan_forecasts"
    __table_args__ = (
        UniqueConstraint("index_code", "target_session", "model_version",
                         name="uq_wingspan_forecast"),
        CheckConstraint("status IN ('ISSUED', 'ABSTAINED')", name="ck_wingspan_forecast_status"),
        Index("ix_wingspan_forecasts_target", "target_session"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    index_code: Mapped[str] = mapped_column(String(16))
    target_session: Mapped[date] = mapped_column(Date)
    model_version: Mapped[str] = mapped_column(String(48))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    inputs_as_of: Mapped[date | None] = mapped_column(Date)
    data_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dataset_digest: Mapped[str | None] = mapped_column(String(64))
    spec_digest: Mapped[str] = mapped_column(String(64))
    code_digest: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12))
    abstention_reason: Mapped[str | None] = mapped_column(String(64))
    outputs: Mapped[dict[str, Any]] = mapped_column(PortableJSON)


class WingspanOutcome(Base):
    """The realized session and scores for one forecast, attached later; append-only."""

    __tablename__ = "wingspan_outcomes"
    __table_args__ = (
        UniqueConstraint("forecast_id", name="uq_wingspan_outcome_forecast"),
        CheckConstraint("status IN ('SCORED', 'UNAVAILABLE')", name="ck_wingspan_outcome_status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    forecast_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("wingspan_forecasts.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(12))
    outcome: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
    scores: Mapped[dict[str, Any]] = mapped_column(PortableJSON)
