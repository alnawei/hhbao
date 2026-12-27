"""Red packet and claim models enforcing idempotency, snapshots, and single claim per user."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import (
    ClaimStatus,
    FundingSourceType,
    PacketStatus,
    PacketType,
    sql_in_clause,
)


class RedPacket(Base):
    """Red packet record storing creation-time config snapshot and funding source."""

    __tablename__ = "red_packets"
    __table_args__ = (
        CheckConstraint(sql_in_clause("packet_type", PacketType), name="packet_type_valid"),
        CheckConstraint(
            sql_in_clause("funding_source_type", FundingSourceType),
            name="funding_source_type_valid",
        ),
        CheckConstraint(sql_in_clause("status", PacketStatus), name="status_valid"),
        CheckConstraint("total_count >= 1", name="total_count_positive"),
        CheckConstraint(
            "total_points >= total_count * 0.01",
            name="min_share_amount_valid",
        ),
        CheckConstraint(
            "claimed_points >= 0 AND claimed_points <= total_points",
            name="claimed_points_in_range",
        ),
        CheckConstraint(
            "claimed_count >= 0 AND claimed_count <= total_count",
            name="claimed_count_in_range",
        ),
        CheckConstraint("retry_count >= 0 AND max_retries >= 0", name="retry_counts_non_negative"),
        Index("ix_red_packets_group_status", "group_id", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    packet_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=False
    )
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    creator_user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    packet_type: Mapped[str] = mapped_column(String(30), nullable=False)
    funding_source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    funding_source_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_points: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False)
    claimed_points: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    claimed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=PacketStatus.PENDING_PUBLISH.value,
        server_default=PacketStatus.PENDING_PUBLISH.value,
    )
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_retries: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class RedPacketClaim(Base):
    """Per-user claim record (max 1 claim per packet) with First Name snapshot."""

    __tablename__ = "red_packet_claims"
    __table_args__ = (
        UniqueConstraint("packet_id", "user_id", name="packet_id_user_id"),
        CheckConstraint(sql_in_clause("claim_status", ClaimStatus), name="claim_status_valid"),
        CheckConstraint("claim_points >= 0.01", name="claim_points_min_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    packet_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("red_packets.id", ondelete="RESTRICT"), nullable=False
    )
    round_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("gift_rounds.id", ondelete="RESTRICT"), nullable=True
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    first_name_snapshot: Mapped[str] = mapped_column(String(255), nullable=False)
    claim_points: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    claim_status: Mapped[str] = mapped_column(String(30), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
