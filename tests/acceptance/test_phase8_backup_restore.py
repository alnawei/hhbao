"""Phase 8 real PostgreSQL backup and restore disaster-recovery acceptance test."""

import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings
from app.core.database import create_session_factory
from app.models import (
    AdminAuditLog,
    BotAssignment,
    GroupBotConfig,
    GroupPermission,
    PointAccount,
    PointTransaction,
    RedPacket,
    RedPacketClaim,
    StaffFundAccount,
    StaffFundRecord,
    StaffMember,
    SystemSetting,
    TelegramBot,
    TelegramGroup,
    User,
)
from app.models.enums import (
    AdminRole,
    AssignmentRole,
    BotType,
    GroupPermissionCode,
    GroupRoleName,
    PacketType,
    PermissionEffect,
)
from app.repositories.statistics_repository import StatisticsRepository
from app.services.claim_service import ClaimService
from app.services.packet_service import PacketService
from app.services.permission_service import PermissionService
from app.services.point_service import PointService
from app.services.staff_fund_service import StaffFundService
from app.services.staff_service import StaffService
from scripts.bootstrap_admin import bootstrap_admin
from tests.acceptance.test_phase8_e2e_platform_acceptance import _cleanup_all_entities

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP_SCRIPT = REPO_ROOT / "scripts" / "backup_db.sh"
RESTORE_SCRIPT = REPO_ROOT / "scripts" / "restore_db.sh"


class _NoopPublisher:
    async def send_group_packet_message(self, **_: object) -> int:
        return 9901

    async def edit_group_packet_message(self, **_: object) -> bool:
        return True


def _swap_db_name(database_url: str, target_db: str) -> str:
    return make_url(database_url).set(database=target_db).render_as_string(hide_password=False)


@pytest.mark.asyncio
async def test_postgresql_backup_and_restore_preserves_full_ledger_consistency(
    settings: Settings,
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    """Backup live PostgreSQL via backup_db.sh, restore into isolated DB, verify exact ledger match."""
    sf = create_session_factory(db_engine)
    target_db = "hhbao_p8_restore_test"
    parsed = make_url(settings.database_url)
    pg_user = parsed.username or "hhbao"

    user_ids: list[int] = []
    staff_ids: list[int] = []
    bot_ids: list[int] = []
    group_ids: list[int] = []
    restored_engine: AsyncEngine | None = None

    try:
        # 1. Seed realistic multi-table state with ledger transactions & claims
        async with sf() as s:
            boot = await bootstrap_admin(
                s,
                telegram_user_id=98500001,
                first_name="备份超管",
                role=AdminRole.SUPER_ADMIN,
                grant_point_permissions=True,
            )
            admin_id = boot["user_id"]
            user_ids.append(admin_id)

            staff_u = User(telegram_user_id=98500002, first_name="备份员工")
            u1 = User(telegram_user_id=98500003, first_name="备份用户")
            s.add_all([staff_u, u1])
            await s.flush()
            for u in (staff_u, u1):
                user_ids.append(u.id)
                s.add(PointAccount(user_id=u.id))

            bot = TelegramBot(
                bot_type=BotType.GROUP_INTERACTION.value,
                bot_username="p8_bk_bot",
                bot_name="P8BackupBot",
                telegram_bot_id=850001,
                encrypted_token="enc_placeholder_p8_bk",
                webhook_secret="sec_p8_bk",
            )
            s.add(bot)
            await s.flush()
            bot_ids.append(bot.id)

            grp = TelegramGroup(
                telegram_chat_id=-100985001,
                group_name="备份测试群",
                interaction_bot_id=bot.id,
            )
            s.add(grp)
            await s.flush()
            group_ids.append(grp.id)
            s.add(
                GroupBotConfig(
                    group_id=grp.id,
                    enable_normal_packet=True,
                    enable_welfare_packet=True,
                    enable_gift_round=False,
                    participation_balance_threshold=Decimal("0.00"),
                )
            )
            await s.commit()

            await PermissionService(s).set_group_permission(
                group_id=grp.id,
                role_name=GroupRoleName.ADMIN,
                permission_code=GroupPermissionCode.WELFARE_PACKET_CREATE,
                effect=PermissionEffect.ALLOW,
                operator_id=admin_id,
            )
            st = await StaffService(s).add_staff(operator_id=admin_id, user_id=staff_u.id)
            staff_ids.append(st.id)
            await StaffService(s).assign_bot_staff(
                bot_id=bot.id,
                staff_id=st.id,
                assignment_role=AssignmentRole.PRIMARY,
                operator_id=admin_id,
            )
            await StaffFundService(s).allocate_funds(
                staff_id=st.id,
                amount="123.45",
                operator_id=admin_id,
                reason="备份资金分配",
                idempotency_key="p8-bk-staff-alloc",
            )
            ps = PointService(s)
            await ps.admin_grant_points(
                operator_id=admin_id,
                user_id=admin_id,
                amount="100.00",
                reason="备份福利金",
                idempotency_key="p8-bk-adm-grant",
            )
            await ps.admin_grant_points(
                operator_id=admin_id,
                user_id=u1.id,
                amount="50.50",
                reason="备份测试发放",
                idempotency_key="p8-bk-u1-grant",
            )
            await ps.admin_deduct_points(
                operator_id=admin_id,
                user_id=u1.id,
                amount="10.25",
                reason="备份测试扣除",
                idempotency_key="p8-bk-u1-deduct",
            )
            wp = await PacketService(s, publisher=_NoopPublisher()).create_packet(
                creator_user_id=admin_id,
                group_id=grp.id,
                packet_type=PacketType.WELFARE,
                total_points="20.00",
                total_count=2,
                idempotency_key="p8-bk-welfare",
                auto_publish=True,
            )
            await ClaimService(s, publisher=_NoopPublisher(), offer_notifier=None).claim_packet(
                packet_id=wp.id,
                claimer_user_id=u1.id,
                idempotency_key="p8-bk-claim-u1",
            )

            primary_rec = await StatisticsRepository(s).run_ledger_reconciliation(now=datetime.now(UTC))
            assert primary_rec.is_consistent is True
            assert primary_rec.issues == []

            primary_counts = {}
            for model in (
                PointAccount,
                PointTransaction,
                StaffFundAccount,
                StaffFundRecord,
                RedPacket,
                RedPacketClaim,
                AdminAuditLog,
                SystemSetting,
            ):
                primary_counts[model.__tablename__] = int(
                    (await s.execute(select(func.count()).select_from(model))).scalar_one()
                )
            primary_u1_acct = (
                await s.execute(select(PointAccount).where(PointAccount.user_id == u1.id))
            ).scalar_one()
            primary_u1_bal = (primary_u1_acct.available_balance, primary_u1_acct.frozen_balance)
            primary_sf_acct = (
                await s.execute(select(StaffFundAccount).where(StaffFundAccount.staff_id == st.id))
            ).scalar_one()
            primary_sf_bal = (primary_sf_acct.available_balance, primary_sf_acct.frozen_balance)
            primary_u1_id = u1.id
            primary_st_id = st.id

        # 2. Run backup_db.sh
        backup_proc = subprocess.run(
            [str(BACKUP_SCRIPT), "--mode", "docker", "--output-dir", str(tmp_path)],
            cwd=str(REPO_ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        dump_line = next(
            ln for ln in backup_proc.stdout.splitlines() if ln.startswith("BACKUP_FILE=")
        )
        sha_line = next(
            ln for ln in backup_proc.stdout.splitlines() if ln.startswith("CHECKSUM_FILE=")
        )
        dump_path = Path(dump_line.split("=", 1)[1].strip())
        sha_path = Path(sha_line.split("=", 1)[1].strip())
        assert dump_path.is_file() and dump_path.stat().st_size > 0
        assert sha_path.is_file() and sha_path.stat().st_size > 0

        # 3. Restore into isolated target database with checksum verification
        restore_proc = subprocess.run(
            [
                str(RESTORE_SCRIPT),
                "--mode",
                "docker",
                "--dump-file",
                str(dump_path),
                "--target-db",
                target_db,
                "--create-db",
                "--verify-checksum",
            ],
            cwd=str(REPO_ROOT),
            check=True,
            capture_output=True,
            text=True,
        )
        assert "RESTORE_OK" in restore_proc.stdout

        # 4. Query restored DB independently and verify schema, balances, counts & reconciliation
        restored_engine = create_async_engine(_swap_db_name(settings.database_url, target_db))
        restored_sf = create_session_factory(restored_engine)
        async with restored_sf() as rs:
            alembic_ver = (
                await rs.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
            ).scalar_one()
            assert alembic_ver == "c57a81a50bbb"

            table_count = (
                await rs.execute(
                    text(
                        "SELECT count(*) FROM pg_tables "
                        "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
                    )
                )
            ).scalar_one()
            assert table_count == 27

            for model in (
                PointAccount,
                PointTransaction,
                StaffFundAccount,
                StaffFundRecord,
                RedPacket,
                RedPacketClaim,
                AdminAuditLog,
                SystemSetting,
            ):
                restored_cnt = int(
                    (await rs.execute(select(func.count()).select_from(model))).scalar_one()
                )
                assert restored_cnt == primary_counts[model.__tablename__], model.__tablename__

            r_u1 = (
                await rs.execute(select(PointAccount).where(PointAccount.user_id == primary_u1_id))
            ).scalar_one()
            assert (r_u1.available_balance, r_u1.frozen_balance) == primary_u1_bal

            r_sf = (
                await rs.execute(
                    select(StaffFundAccount).where(StaffFundAccount.staff_id == primary_st_id)
                )
            ).scalar_one()
            assert (r_sf.available_balance, r_sf.frozen_balance) == primary_sf_bal

            restored_rec = await StatisticsRepository(rs).run_ledger_reconciliation(
                now=datetime.now(UTC)
            )
            assert restored_rec.is_consistent is True
            assert restored_rec.issues == []
    finally:
        if restored_engine is not None:
            await restored_engine.dispose()
        subprocess.run(
            [
                "docker",
                "exec",
                "hhbao-postgres",
                "psql",
                "-U",
                pg_user,
                "-d",
                "postgres",
                "-c",
                f'DROP DATABASE IF EXISTS "{target_db}" WITH (FORCE);',
            ],
            check=False,
            capture_output=True,
        )
        await _cleanup_all_entities(
            sf,
            user_ids=user_ids,
            staff_ids=staff_ids,
            bot_ids=bot_ids,
            group_ids=group_ids,
        )
