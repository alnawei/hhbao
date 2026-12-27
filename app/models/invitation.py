"""Invitation links, visit events, and immutable first-touch attribution models."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.enums import InviteLinkStatus, sql_in_clause


class InvitationLink(Base):
    """Per-staff, per-Bot, per-group main invitation link."""

    __tablename__ = "invitation_links"
    __table_args__ = (
        CheckConstraint(sql_in_clause("status", InviteLinkStatus), name="status_valid"),
        Index(
            "uq_invitation_links_active_scope",
            "staff_id",
            "bot_id",
            "group_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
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
    invite_code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=InviteLinkStatus.ACTIVE.value,
        server_default=InviteLinkStatus.ACTIVE.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class InvitationVisit(Base):
    """Invitation link visit log separated from effective new user attributions."""

    __tablename__ = "invitation_visits"
    __table_args__ = (
        Index("ix_invitation_visits_link_visited", "invite_link_id", "visited_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    invite_link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("invitation_links.id", ondelete="RESTRICT"), nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=False
    )
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    visitor_telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    visited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class InvitationAttribution(Base):
    """Permanent first valid invitation attribution per user (user_id UNIQUE)."""

    __tablename__ = "invitation_attributions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    staff_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("staff_members.id", ondelete="RESTRICT"), nullable=False
    )
    bot_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_bots.id", ondelete="RESTRICT"), nullable=False
    )
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("telegram_groups.id", ondelete="RESTRICT"), nullable=False
    )
    source_invite_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("invitation_links.id", ondelete="RESTRICT"), nullable=False
    )
    attributed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
