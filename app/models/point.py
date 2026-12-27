"""Unified point account and append-only point transaction ledger models."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import PointTransactionType, sql_in_clause


class PointAccount(Base):
    """Unified per-user internal entertainment point account (DECIMAL(18,2))."""

    __tablename__ = "point_accounts"
    __table_args__ = (
        CheckConstraint("available_balance >= 0", name="available_balance_non_negative"),
        CheckConstraint("frozen_balance >= 0", name="frozen_balance_non_negative"),
        CheckConstraint("total_earned >= 0", name="total_earned_non_negative"),
        CheckConstraint("total_spent >= 0", name="total_spent_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    available_balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    frozen_balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    total_earned: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    total_spent: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class PointTransaction(Base):
    """Append-only immutable point ledger with idempotency and audit metadata."""

    __tablename__ = "point_transactions"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("transaction_type", PointTransactionType),
            name="transaction_type_valid",
        ),
        CheckConstraint("available_before >= 0", name="available_before_non_negative"),
        CheckConstraint("available_after >= 0", name="available_after_non_negative"),
        CheckConstraint("frozen_before >= 0", name="frozen_before_non_negative"),
        CheckConstraint("frozen_after >= 0", name="frozen_after_non_negative"),
        CheckConstraint(
            "transaction_type <> 'ADMIN_DEDUCT' OR ("
            "amount < 0 "
            "AND operator_id IS NOT NULL "
            "AND reason IS NOT NULL "
            "AND btrim(reason) <> '' "
            "AND frozen_before = frozen_after"
            ")",
            name="admin_deduct_rules",
        ),
        Index("ix_point_transactions_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    transaction_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    operator_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    transaction_type: Mapped[str] = mapped_column(String(40), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    available_before: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    available_after: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    frozen_before: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    frozen_after: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reference_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reference_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
