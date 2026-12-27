"""Gift round, append-only event log, and immutable best claimant result models."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import (
    FundingSourceType,
    LockTriggerType,
    NextRoundOfferChannel,
    NextRoundStatus,
    RoundEventType,
    RoundStatus,
    sql_in_clause,
)


class GiftRound(Base):
    """Independent gift round separating round_status (8) and next_round_status (6)."""

    __tablename__ = "gift_rounds"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("funding_source_type", FundingSourceType),
            name="funding_source_type_valid",
        ),
        CheckConstraint("total_amount > 0", name="total_amount_positive"),
        CheckConstraint(sql_in_clause("round_status", RoundStatus), name="round_status_valid"),
        CheckConstraint(
            sql_in_clause("next_round_status", NextRoundStatus),
            name="next_round_status_valid",
        ),
        CheckConstraint(
            f"next_round_offer_channel IS NULL OR {sql_in_clause('next_round_offer_channel', NextRoundOfferChannel)}",
            name="offer_channel_valid",
        ),
        CheckConstraint(
            f"lock_trigger_type IS NULL OR {sql_in_clause('lock_trigger_type', LockTriggerType)}",
            name="lock_trigger_type_valid",
        ),
        Index("ix_gift_rounds_group_status", "group_id", "round_status"),
        Index("ix_gift_rounds_next_round_status", "next_round_status"),
        Index(
            "uq_gift_rounds_parent_round_id",
            "parent_round_id",
            unique=True,
            postgresql_where=text("parent_round_id IS NOT NULL"),
        ),
        Index(
            "uq_gift_rounds_next_round_id",
            "next_round_id",
            unique=True,
            postgresql_where=text("next_round_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    round_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    packet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("red_packets.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    funding_source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    funding_source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    round_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=RoundStatus.PENDING.value,
        server_default=RoundStatus.PENDING.value,
    )
    next_round_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=NextRoundStatus.NOT_AVAILABLE.value,
        server_default=NextRoundStatus.NOT_AVAILABLE.value,
    )
    next_round_offer_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_round_offer_channel: Mapped[str | None] = mapped_column(String(20), nullable=True)
    next_round_offer_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    lock_trigger_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    locked_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    parent_round_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("gift_rounds.id", ondelete="RESTRICT"), nullable=True
    )
    next_round_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("gift_rounds.id", ondelete="RESTRICT"), nullable=True
    )
    best_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    best_claim_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "red_packet_claims.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_gift_rounds_best_claim_id",
        ),
        nullable=True,
    )
    best_claim_points: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class GiftRoundEvent(Base):
    """Append-only round event log using unified 18 event enum values."""

    __tablename__ = "gift_round_events"
    __table_args__ = (
        UniqueConstraint("round_id", "idempotency_key", name="round_id_idempotency_key"),
        CheckConstraint(sql_in_clause("event_type", RoundEventType), name="event_type_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    round_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("gift_rounds.id", ondelete="RESTRICT"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    event_data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    point_transaction_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("point_transactions.id", ondelete="RESTRICT"), nullable=True
    )
    staff_fund_record_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("staff_fund_records.id", ondelete="RESTRICT"), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GiftRoundResult(Base):
    """Immutable final best claimant determination record (at most one per round)."""

    __tablename__ = "gift_round_results"
    __table_args__ = (
        CheckConstraint("best_claim_points >= 0.01", name="best_claim_points_min_valid"),
        CheckConstraint(
            sql_in_clause("lock_trigger_type", LockTriggerType),
            name="lock_trigger_type_valid",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    round_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("gift_rounds.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    best_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    best_claim_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("red_packet_claims.id", ondelete="RESTRICT"), nullable=False
    )
    best_claim_points: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    rule_version: Mapped[str] = mapped_column(
        String(30), nullable=False, default="V1.3", server_default="V1.3"
    )
    lock_trigger_type: Mapped[str] = mapped_column(String(30), nullable=False)
    locked_by_user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    lock_evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    determined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
