"""Staff, Bot assignments, staff gift fund accounts/records, statistics, and reward reviews."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import (
    AssignmentRole,
    AssignmentStatus,
    RewardReviewStatus,
    StaffFundRecordType,
    StaffStatus,
    sql_in_clause,
)


class StaffMember(Base):
    """Staff member linked to a unified platform User."""

    __tablename__ = "staff_members"
    __table_args__ = (
        CheckConstraint(sql_in_clause("staff_status", StaffStatus), name="staff_status_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    staff_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=StaffStatus.ACTIVE.value,
        server_default=StaffStatus.ACTIVE.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BotAssignment(Base):
    """Assignment of staff to a group interaction Bot (1 active PRIMARY per Bot)."""

    __tablename__ = "bot_assignments"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("assignment_role", AssignmentRole), name="assignment_role_valid"
        ),
        CheckConstraint(sql_in_clause("status", AssignmentStatus), name="status_valid"),
        Index(
            "uq_bot_assignments_active_primary",
            "bot_id",
            unique=True,
            postgresql_where=text("assignment_role = 'PRIMARY' AND status = 'ACTIVE'"),
        ),
        Index(
            "uq_bot_assignments_active_bot_staff",
            "bot_id",
            "staff_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    assignment_role: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=AssignmentStatus.ACTIVE.value,
        server_default=AssignmentStatus.ACTIVE.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StaffFundAccount(Base):
    """Independent staff gift fund account (default funding source for staff normal packets)."""

    __tablename__ = "staff_fund_accounts"
    __table_args__ = (
        CheckConstraint("available_balance >= 0", name="available_balance_non_negative"),
        CheckConstraint("frozen_balance >= 0", name="frozen_balance_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    available_balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    frozen_balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class StaffFundRecord(Base):
    """Append-only staff gift fund ledger (8 frozen record types)."""

    __tablename__ = "staff_fund_records"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("record_type", StaffFundRecordType), name="record_type_valid"
        ),
        CheckConstraint("available_before >= 0", name="available_before_non_negative"),
        CheckConstraint("available_after >= 0", name="available_after_non_negative"),
        CheckConstraint("frozen_before >= 0", name="frozen_before_non_negative"),
        CheckConstraint("frozen_after >= 0", name="frozen_after_non_negative"),
        Index("ix_staff_fund_records_account_created", "fund_account_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    record_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    fund_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_fund_accounts.id", ondelete="RESTRICT"), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    operator_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    record_type: Mapped[str] = mapped_column(String(40), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    available_before: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    available_after: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    frozen_before: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    frozen_after: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    reference_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reference_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StaffStatistic(Base):
    """Aggregated non-gambling performance metrics per staff, Bot, group, and date."""

    __tablename__ = "staff_statistics"
    __table_args__ = (
        UniqueConstraint(
            "staff_id", "bot_id", "group_id", "stat_date", name="staff_bot_group_date"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=False
    )
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    stat_date: Mapped[date] = mapped_column(Date, nullable=False)
    invite_visits_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    new_users_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    active_users_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    packets_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    packet_participants_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class StaffRewardReview(Base):
    """Manual administrator review record for staff performance (no auto-commission)."""

    __tablename__ = "staff_reward_reviews"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("review_status", RewardReviewStatus),
            name="review_status_valid",
        ),
        CheckConstraint("reward_points >= 0", name="reward_points_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    reward_points: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    review_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=RewardReviewStatus.PENDING.value,
        server_default=RewardReviewStatus.PENDING.value,
    )
    reviewer_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
