# TG Hongbao 2.0 (v1.0.0)

基于 Telegram Bot 的娱乐积分红包互动系统。所有业务规则、状态机、账务与架构约束严格遵循 `docs/` 目录下 7 份冻结正式文档，**零博彩功能、零浮点数计算、单源群组权限、统一不可篡改积分账本**。

## 项目进度（Phase 1 – Phase 8）

- **Phase 1：基础架构** — 项目结构、配置、UTC JSON 日志、Fernet 加密、PostgreSQL 16 + Redis 7、27 张表模型与初始 Alembic 迁移（`c57a81a50bbb`）。
- **Phase 2：Bot 管理架构** — 1 管理 Bot + 1 用户服务 Bot + N 群互动 Bot 动态管理、Token 加密、Webhook 密钥校验与群组 1:1 绑定。
- **Phase 3：用户及积分系统** — 跨 Bot 统一身份、严格 `Decimal(18,2)` 账本、`PointService`（含 `ADMIN_DEDUCT` 负向流水与关联审计）、`PermissionService` 单一权限源、`UserDisplayService` 脱敏快照展示。
- **Phase 4：群组及红包系统** — 9 步发包校验、随机拆包（最小 `0.01`）、角色精度差异、定时预冻结、失败 3 次重试（`2s/5s/10s`）及直接到账/并发防重。
- **Phase 5：最佳领取者及礼包轮次** — 8 主状态（含 `BEST_LOCKED`、`COMPLETED`）与 6 下一轮状态独立分离、18 类追加式事件、双重参与资格锁账户校验、固定总额接龙确认与超时原路退款。
- **Phase 6：工作人员及邀请系统** — 管理 Bot 受限菜单、单 Bot 1 名负责人 + 默认最多 5 名协助人员、独立礼包资金账户、专属邀请链接与首次归属永久锁定、人工奖励审核。
- **Phase 7：管理功能及运营统计** — 平台/福利统计、全链路账本对账、操作审计、系统设置、`TaskRecoveryService` 崩溃恢复扫描与 7 类告警去重推送。
- **Phase 8：测试及上线** — 生产配置强校验、`POST /api/v1/rounds/{id}/expire` 管理员鉴权加固、运维脚本（`bootstrap_admin.py` / `backup_db.sh` / `restore_db.sh` / `smoke_check.py`）、端到端与真实备份恢复验收测试、完整交付手册。

## 目录结构

```text
app/
├── main.py              # FastAPI 入口 (v1.0.0)、/health 与 /ready 探针
├── config.py            # Pydantic v2 配置（含 production 启动强校验）
├── bots/                # 3 类独立 Bot 角色 (management / user_service / group_interaction)
├── core/                # database / redis / security / permissions / exceptions / logging
├── models/              # 27 张 SQLAlchemy 2 模型与冻结枚举
├── schemas/             # Pydantic 请求/响应模型
├── repositories/        # 数据访问层
├── services/            # 领域服务层（与 Bot Handler 解耦）
├── tasks/               # 定时发布、重试、过期结算与崩溃恢复调度
├── api/                 # 75 条路由 / 88 个操作（含 Webhook）
└── utils/               # Decimal 校验、随机拆包、历史数据兼容工具
migrations/              # Alembic 异步迁移（head: c57a81a50bbb）
scripts/                 # bootstrap_admin.py / backup_db.sh / restore_db.sh / smoke_check.py
tests/                   # unit / integration / concurrency / acceptance
guides/                  # API、部署运维、管理员使用、Bot 配置手册
docs/                    # 7 份冻结正式规范文档（不可擅改）
```

## 文档索引

### 交付手册（`guides/`）
- [API 文档](guides/API.md)
- [部署与运维说明](guides/DEPLOYMENT.md)
- [管理员与工作人员使用说明](guides/ADMIN_GUIDE.md)
- [Bot 配置说明](guides/BOT_SETUP.md)

### 冻结规范（`docs/`）
- `docs/PRD.md`、`docs/DATABASE.md`、`docs/BOT_FLOW.md`、`docs/DEVELOPMENT.md`、`docs/GIFT_ROUND_RULES.md`、`docs/BUSINESS_RULES.md`、`docs/EXCLUDED_FEATURES.md`

## 快速启动

```bash
# 1. 配置环境变量并生成真实密钥
cp .env.example .env
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

# 2. 启动 PostgreSQL 16 + Redis 7 并执行迁移
docker compose up -d --wait postgres redis
docker compose --profile migrate run --rm migrate

# 3. 构建启动应用并验证探针
docker compose up -d --build --wait app
python3 scripts/smoke_check.py --base-url http://localhost:8000 --expected-version 1.0.0

# 4. 初始化首位超级管理员（幂等）
docker compose exec app python -m scripts.bootstrap_admin \
  --telegram-user-id <YOUR_TG_ID> \
  --first-name "系统管理员" \
  --role SUPER_ADMIN

# 5. 运行全量自动化测试与迁移一致性校验
.venv/bin/pytest -v
.venv/bin/alembic check

# 6. 数据库备份与隔离恢复演练
scripts/backup_db.sh --mode docker --output-dir ./backups
scripts/restore_db.sh --mode docker --dump-file ./backups/<file>.dump --target-db hhbao_restore_drill --create-db --verify-checksum
```
