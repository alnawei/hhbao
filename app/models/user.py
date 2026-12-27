"""User, platform administrator, and activity tracking models."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import (
    ActivityType,
    AdminRole,
    AdminStatus,
    UserStatus,
    sql_in_clause,
)


class User(Base):
    """Unified platform user identity keyed by Telegram User ID."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(sql_in_clause("status", UserStatus), name="status_valid"),
        Index("ix_users_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    avatar_file_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=UserStatus.ACTIVE.value, server_default=UserStatus.ACTIVE.value
    )
    frozen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    frozen_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AdminUser(Base):
    """Platform administrator record linked to a unified User account."""

    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint(sql_in_clause("admin_role", AdminRole), name="role_valid"),
        CheckConstraint(sql_in_clause("status", AdminStatus), name="status_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    admin_role: Mapped[str] = mapped_column(
        String(30), nullable=False, default=AdminRole.ADMIN.value, server_default=AdminRole.ADMIN.value
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=AdminStatus.ACTIVE.value, server_default=AdminStatus.ACTIVE.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class UserActivityLog(Base):
    """Per-period interaction active and service active user event log."""

    __tablename__ = "user_activity_logs"
    __table_args__ = (
        CheckConstraint(
            sql_in_clause("activity_type", ActivityType), name="activity_type_valid"
        ),
        Index("ix_user_activity_logs_user_created", "user_id", "created_at"),
        Index("ix_user_activity_logs_type_created", "activity_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="SET NULL"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="SET NULL"), nullable=True
    )
    activity_type: Mapped[str] = mapped_column(String(30), nullable=False)
    action_name: Mapped[str] = mapped_column(String(100), nullable=False)
    event_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
