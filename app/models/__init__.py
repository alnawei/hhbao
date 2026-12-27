"""SQLAlchemy 2 metadata registry importing all 27 domain models for Alembic."""

from app.core.database import Base
from app.models.bot import (
    AdminPermission,
    GroupBotConfig,
    GroupPermission,
    TelegramBot,
    TelegramGroup,
)
from app.models.invitation import (
    InvitationAttribution,
    InvitationLink,
    InvitationVisit,
)
from app.models.packet import RedPacket, RedPacketClaim
from app.models.point import PointAccount, PointTransaction
from app.models.round import GiftRound, GiftRoundEvent, GiftRoundResult
from app.models.staff import (
    BotAssignment,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    StaffRewardReview,
    StaffStatistic,
)
from app.models.system import AdminAuditLog, ScheduledTask, SystemSetting
from app.models.user import AdminUser, User, UserActivityLog

__all__ = [
    "AdminAuditLog",
    "AdminPermission",
    "AdminUser",
    "Base",
    "BotAssignment",
    "GiftRound",
    "GiftRoundEvent",
    "GiftRoundResult",
    "GroupBotConfig",
    "GroupPermission",
    "InvitationAttribution",
    "InvitationLink",
    "InvitationVisit",
    "PointAccount",
    "PointTransaction",
    "RedPacket",
    "RedPacketClaim",
    "ScheduledTask",
    "StaffFundAccount",
    "StaffFundRecord",
    "StaffMember",
    "StaffRewardReview",
    "StaffStatistic",
    "SystemSetting",
    "TelegramBot",
    "TelegramGroup",
    "User",
    "UserActivityLog",
]
