"""Telegram bots, groups, business configs, and single-source permission models."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import (
    AdminPermissionCode,
    BotRuntimeStatus,
    BotStatus,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    GroupStatus,
    PermissionEffect,
    sql_in_clause,
)


class TelegramBot(Base):
    """Registered Telegram Bot (encrypted token only, never plaintext)."""

    __tablename__ = "telegram_bots"
    __table_args__ = (
        CheckConstraint(sql_in_clause("bot_type", BotType), name="bot_type_valid"),
        CheckConstraint(sql_in_clause("status", BotStatus), name="status_valid"),
        CheckConstraint(
            sql_in_clause("runtime_status", BotRuntimeStatus),
            name="runtime_status_valid",
        ),
        Index(
            "uq_telegram_bots_singleton_active_type",
            "bot_type",
            unique=True,
            postgresql_where=text(
                "bot_type IN ('MANAGEMENT', 'USER_SERVICE') AND status = 'ACTIVE'"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_bot_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    bot_name: Mapped[str] = mapped_column(String(255), nullable=False)
    bot_username: Mapped[str] = mapped_column(String(255), nullable=False)
    bot_type: Mapped[str] = mapped_column(String(30), nullable=False)
    encrypted_token: Mapped[str] = mapped_column(Text, nullable=False)
    webhook_secret: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=BotStatus.ACTIVE.value, server_default=BotStatus.ACTIVE.value
    )
    runtime_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=BotRuntimeStatus.STOPPED.value,
        server_default=BotRuntimeStatus.STOPPED.value,
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TelegramGroup(Base):
    """Telegram group bound to at most one active group interaction Bot."""

    __tablename__ = "telegram_groups"
    __table_args__ = (
        CheckConstraint(sql_in_clause("status", GroupStatus), name="status_valid"),
        Index(
            "uq_telegram_groups_active_interaction_bot",
            "interaction_bot_id",
            unique=True,
            postgresql_where=text(
                "status = 'ACTIVE' AND interaction_bot_id IS NOT NULL"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    group_name: Mapped[str] = mapped_column(String(255), nullable=False)
    interaction_bot_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=GroupStatus.ACTIVE.value, server_default=GroupStatus.ACTIVE.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class GroupBotConfig(Base):
    """Group business parameters and feature toggles only (NO permission flags)."""

    __tablename__ = "group_bot_configs"
    __table_args__ = (
        CheckConstraint("min_packet_amount > 0", name="min_packet_amount_positive"),
        CheckConstraint(
            "min_packet_amount <= max_packet_amount",
            name="packet_amount_range_valid",
        ),
        CheckConstraint("min_packet_count >= 1", name="min_packet_count_positive"),
        CheckConstraint(
            "min_packet_count <= max_packet_count",
            name="packet_count_range_valid",
        ),
        CheckConstraint(
            "default_packet_count >= min_packet_count AND default_packet_count <= max_packet_count",
            name="default_packet_count_in_range",
        ),
        CheckConstraint(
            "min_expire_minutes >= 1 AND max_expire_minutes <= 1440 "
            "AND min_expire_minutes <= default_expire_minutes "
            "AND default_expire_minutes <= max_expire_minutes",
            name="expire_minutes_range_valid",
        ),
        CheckConstraint(
            "participation_balance_threshold >= 0",
            name="participation_threshold_non_negative",
        ),
        CheckConstraint("config_version >= 1", name="config_version_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    min_packet_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("1.00"), server_default="1.00"
    )
    max_packet_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("100.00"), server_default="100.00"
    )
    default_packet_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default="10"
    )
    min_packet_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    max_packet_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default="20"
    )
    default_expire_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default="10"
    )
    min_expire_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    max_expire_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1440, server_default="1440"
    )
    participation_balance_threshold: Mapped[Decimal] = mapped_column(
        Numeric(18, 2), nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    enable_normal_packet: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enable_welfare_packet: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enable_scheduled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enable_best_claimant: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    enable_gift_round: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    config_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class GroupPermission(Base):
    """Single source of truth for all group-level permissions."""

    __tablename__ = "group_permissions"
    __table_args__ = (
        CheckConstraint(
            "role_name IS NOT NULL OR user_id IS NOT NULL",
            name="target_required",
        ),
        CheckConstraint(
            f"role_name IS NULL OR {sql_in_clause('role_name', GroupRoleName)}",
            name="role_name_valid",
        ),
        CheckConstraint(
            sql_in_clause("permission_code", GroupPermissionCode),
            name="permission_code_valid",
        ),
        CheckConstraint(
            sql_in_clause("effect", PermissionEffect),
            name="effect_valid",
        ),
        Index(
            "ix_group_permissions_lookup",
            "group_id",
            "role_name",
            "user_id",
            "permission_code",
        ),
        Index(
            "uq_group_permissions_role_default",
            "group_id",
            "role_name",
            "permission_code",
            unique=True,
            postgresql_where=text("user_id IS NULL AND role_name IS NOT NULL"),
        ),
        Index(
            "uq_group_permissions_user_override",
            "group_id",
            "user_id",
            "permission_code",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    role_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    permission_code: Mapped[str] = mapped_column(String(100), nullable=False)
    effect: Mapped[str] = mapped_column(String(10), nullable=False)
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AdminPermission(Base):
    """Independent platform-level permissions for POINT_GRANT and POINT_DEDUCT."""

    __tablename__ = "admin_permissions"
    __table_args__ = (
        CheckConstraint(
            "role_name IS NOT NULL OR user_id IS NOT NULL",
            name="target_required",
        ),
        CheckConstraint(
            sql_in_clause("permission_code", AdminPermissionCode),
            name="permission_code_valid",
        ),
        CheckConstraint(
            sql_in_clause("effect", PermissionEffect),
            name="effect_valid",
        ),
        Index(
            "uq_admin_permissions_role_default",
            "role_name",
            "permission_code",
            unique=True,
            postgresql_where=text("user_id IS NULL AND role_name IS NOT NULL"),
        ),
        Index(
            "uq_admin_permissions_user_override",
            "user_id",
            "permission_code",
            unique=True,
            postgresql_where=text("user_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    role_name: Mapped[str | None] = mapped_column(String(50), nullable=True)
    user_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    permission_code: Mapped[str] = mapped_column(String(100), nullable=False)
    effect: Mapped[str] = mapped_column(String(10), nullable=False)
    updated_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
