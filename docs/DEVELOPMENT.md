TG Hongbao 2.0 — DEVELOPMENT
1. 开发目标

通过 Antigravity 分阶段完成 TG Hongbao 2.0。

要求：

严格遵循 docs 中的正式业务规则。
不擅自增加博彩相关功能。
不擅自改变积分结算规则。
不允许跳过数据库设计。
每个阶段完成后进行测试。
未通过验收不得进入下一阶段。
2. 建议技术栈
模块	技术
后端	Python 3.12+
API	FastAPI
Telegram	aiogram 3
数据库	PostgreSQL 16+
ORM	SQLAlchemy 2
数据迁移	Alembic
缓存	Redis
定时任务	Celery 或可靠任务队列
部署	Docker Compose
日志	Python logging / structlog
测试	pytest

技术选型可以根据现有仓库情况调整，但必须保持业务模块解耦。

3. 推荐项目目录
text
tg-hongbao-2.0/
│
├── docs/
│   ├── PRD.md
│   ├── DATABASE.md
│   ├── BOT_FLOW.md
│   ├── DEVELOPMENT.md
│   ├── GIFT_ROUND_RULES.md
│   ├── BUSINESS_RULES.md
│   └── EXCLUDED_FEATURES.md
│
├── app/
│   ├── main.py
│   ├── config.py
│   │
│   ├── bots/
│   │   ├── management/
│   │   ├── user_service/
│   │   └── group_interaction/
│   │
│   ├── core/
│   │   ├── database.py
│   │   ├── security.py
│   │   ├── permissions.py
│   │   ├── exceptions.py
│   │   └── logging.py
│   │
│   ├── models/
│   ├── schemas/
│   ├── repositories/
│   │
│   ├── services/
│   │   ├── user_service.py
│   │   ├── user_display_service.py
│   │   ├── permission_service.py
│   │   ├── point_service.py
│   │   ├── packet_service.py
│   │   ├── claim_service.py
│   │   ├── round_service.py
│   │   ├── staff_service.py
│   │   ├── invitation_service.py
│   │   ├── group_service.py
│   │   └── statistics_service.py
│   │
│   ├── tasks/
│   │   ├── packet_tasks.py
│   │   ├── round_tasks.py
│   │   └── scheduled_tasks.py
│   │
│   ├── api/
│   │   ├── users.py
│   │   ├── points.py
│   │   ├── packets.py
│   │   ├── groups.py
│   │   └── staff.py
│   │
│   └── utils/
│
├── migrations/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── concurrency/
│   └── acceptance/
│
├── scripts/
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md

4. 开发纪律

Antigravity 每次开发前必须：

阅读七份文档。
检查现有代码。
确认修改涉及哪些模块。
说明准备修改的文件。
不随意重建已有模块。
不修改已经确认的业务规则。
完成后运行测试。
汇报修改结果。

禁止：

把所有逻辑写在一个 Bot 文件里。
在 Handler 中直接修改数据库余额。
使用浮点数计算积分。
将 Bot Token 写入代码。
将所有群组配置写成全局常量。
通过直接修改余额绕过账本。
让多个 Bot 各自维护不同的用户积分账户。
直接通过 `group_bot_configs` 判断红包创建权限或任何用户权限。
在 Bot Handler 中硬编码角色权限（必须统一调用 `PermissionService`）。
在多个 Bot 中重复编写脱敏或公开姓名展示逻辑（必须统一调用 `UserDisplayService`）。
将 `next_round_status` 混入 `round_status` 主状态或使用已废弃的旧版单一锁定状态名（统一使用 `BEST_LOCKED`）。
使用已废弃的旧版礼包事件名称或直接删除历史事件记录。
仅在下一轮创建时才检查参与资格（必须在领取时于数据库事务内锁账户前置校验双重门槛）。
使用冻结积分（`frozen_balance`）或本次领取临时增加的冻结余额计算参与资格。
允许最佳领取者修改下一轮礼包总额（固定等于上一轮礼包总额）。
5. 开发阶段
Phase 1：基础架构

任务：

创建项目。
配置 Python 环境。
配置 PostgreSQL。
配置 Redis。
配置 Docker。
建立日志系统。
建立数据库迁移。
创建基础模型。

验收：

项目正常启动。
数据库连接正常。
迁移正常。
日志正常。
Docker 可以正常运行。
Phase 2：Bot 管理架构

任务：

管理 Bot 接入。
用户服务 Bot 接入。
群互动 Bot 动态注册。
Bot Token 加密。
Bot 运行状态管理。
群组绑定。
群组解绑。
Bot 停用。

验收：

一个管理 Bot 正常运行。
一个用户服务 Bot 正常运行。
可以动态增加多个群互动 Bot。
一个群只能绑定一个有效互动 Bot。
多个 Bot 可以同时工作。
Phase 3：用户及积分系统

任务：

Telegram 用户自动识别。
用户统一账户。
积分账户。
积分流水（含 `ADMIN_DEDUCT` 负向记录、`operator_id`、`reason`、`idempotency_key`）。
管理员积分发放（独立权限 `POINT_GRANT`、二次确认、审计关联 `transaction_id`）。
管理员积分扣除（独立权限 `POINT_DEDUCT`、仅扣可用积分、禁扣冻结积分、原因必填、二次确认、审计关联 `transaction_id`、用户通知）。
用户冻结。
用户解冻。
冻结积分管理。

验收：

同一用户跨 Bot 使用同一账户。
支持两位小数。
余额不能为负数。
所有积分操作有流水。
重复请求不能重复扣分。
管理员扣除失败场景零流水且不产生错误扣分。
Phase 4：群组及红包系统

任务：

群组业务配置与开关（`group_bot_configs`：含 `enable_normal_packet`、`enable_welfare_packet`、有效期 `1 至 1440 分钟`、默认 `10 分钟`、门槛为 `0` 豁免、`> 0` 严格大于，不含创建权限字段）。
群组唯一权限源（`group_permissions` + `PermissionService`：默认拒绝、角色默认、个人覆盖、拒绝优先、权限变更审计）。
普通红包创建（严格执行 9 步检查顺序；普通用户必须整数、管理员和工作人员允许两位小数；最小单份 `0.01` 积分；工作人员普通礼包默认使用 `staff_fund_accounts`）。
福利红包创建（豁免参与门槛、领取直接到账不冻结、支持两位小数）。
定时红包创建时预冻结资金（`SCHEDULED_PACKET_FREEZE`；到点发布扣冻结；取消/失败解冻退回）。
红包发布与失败重试（首次发布失败后最多重试 `3` 次，间隔 `2s、5s、10s`，耗尽后全额幂等退回原出资账户）。
红包领取（禁止同一用户重复领取同一红包/轮次；未开启礼包接龙的普通红包与福利红包领取后直接到账 `available_balance`，不冻结）。
红包记录。
统一用户公开展示服务（`UserDisplayService`：脱敏 Telegram ID + `first_name_snapshot` 快照，不依赖 `@username`）。
红包有效期。

验收：

群组独立设置金额范围，有效期允许 `1 至 1440 分钟`，默认 `10 分钟`。
普通用户创建红包使用整数积分；管理员和工作人员允许两位小数；最小单份 `0.01` 积分。
福利红包豁免参与门槛且领取直接到账不冻结；未开启接龙普通红包直接到账不冻结。
门槛为 `0` 时豁免静态门槛，`> 0` 时严格大于。
定时红包创建时预冻结资金，取消或失败全额解冻退回。
用户余额不足不能创建；首次发布失败重试 3 次（`2s/5s/10s`）耗尽后能够退款。
并发领取不会重复领取。
权限单源生效且功能开关与用户权限相互独立。
公开展示与历史姓名快照符合统一规范。
Phase 5：最佳领取者及礼包轮次

任务：

礼包轮次管理（主状态 `round_status` 8 状态，含 `BEST_LOCKED`、`COMPLETED`；严禁使用旧版单一锁定状态）。
独立下一轮申请状态管理（`next_round_status` 6 状态：`NOT_AVAILABLE`、`OFFERED`、`CONFIRMED`、`DECLINED`、`CREATED`、`FAILED`）。
统一 18 个轮次事件（追加记录、关联 `round_id`、账务事件关联流水，禁删历史事件）。
领取前数据库事务内锁账户完成双重参与资格校验（`participation_balance_threshold > 0` 时严格大于，为 `0` 时豁免；且 `user.available_balance >= current_round.total_amount`，允许等于，严禁计入冻结积分或本次临时冻结余额）。
领取积分冻结与 `first_name_snapshot` 快照记录。
最佳领取者候选计算。
最高领取积分判定。
同分处理。
最佳领取者锁定（所有份额领完自动锁定；创建者及拥有 `ROUND_MANAGE` 权限的管理员可提前锁定；0 人领取禁止提前锁定）。
停止原礼包领取。
已领取积分解冻至领取用户本人 `available_balance`。
礼包轮次未领取积分统一退回工作人员礼包资金账户（写入 `staff_fund_records`）。
下一轮礼包确认（金额固定等于上一轮礼包总额且不可修改；确认有效期 `10 分钟`；私聊失败降级通过群内按钮完成确认且仅限 `best_user_id` 点击）。
下一轮积分扣除（事务内锁账户复核可用积分，失败重试 3 次 `2s/5s/10s` 后全额幂等退款至最佳领取者个人可用积分账户）。
超时退款（用户冻结积分退回领取用户本人 `available_balance`；未领取积分退回工作人员礼包资金账户）。

验收：

最佳候选结果正确；同分按规则处理。
领完自动锁定；创建者及 `ROUND_MANAGE` 管理员可提前锁定；0 人禁止提前锁定。
锁定后无法继续领取。
成功后冻结积分正确解冻至用户本人 `available_balance`。
超时后用户冻结积分退回本人 `available_balance`（严禁转入工作人员账户）。
所有礼包轮次未领取余额统一退回工作人员礼包资金账户。
领取前事务锁账户完成双重参与资格校验（`threshold > 0` 时 `>`、`total_amount` 为 `>=`）且不计入冻结积分。
下一轮金额固定等于上一轮礼包总额且不可修改，确认有效期 10 分钟，私聊失败降级群内按钮且防他人代点，创建失败全额退款。
下一轮需要本人确认且不能重复创建。
每轮计时独立。
`round_status` 与 `next_round_status` 严格分离且状态迁移幂等。
Phase 6：工作人员及邀请系统

任务：

工作人员管理（使用管理 Bot 中的受限菜单）。
负责人分配（1 名主要负责人）与协助人员管理（默认最多 `5` 名，可在 `system_settings` 配置）。
工作人员独立礼包资金账户（`staff_fund_accounts` / `staff_fund_records`，普通礼包默认使用此账户）。
Bot 专属邀请链接。
邀请归属。
邀请统计。
工作人员绩效统计。

验收：

一个 Bot 只有一个主要负责人，默认最多 5 名协助人员。
工作人员拥有独立礼包资金账户，普通礼包默认从该账户扣款，严禁接收用户冻结积分。
工作人员通过管理 Bot 受限菜单访问授权范围，不同群组数据隔离。
每个人的邀请链接互相独立，邀请首次归属永久锁定。
Phase 7：管理功能及运营统计

任务：

用户管理后台。
Bot 管理后台。
群组配置后台。
福利红包。
定时发布与任务重启恢复（`scheduled_tasks` 支持租约超时扫描、幂等续执行及滞留中间态轮次恢复）。
统计报表。
操作审计。
异常告警。

验收：

管理员能管理所有 Bot。
工作人员只能管理授权范围（受限菜单）。
群组配置修改有记录。
进程重启或 Worker 失联后定时任务能够幂等恢复且不重不漏。
统计数据与数据库账本一致。
Phase 8：测试及上线

任务：

功能测试。
并发测试。
权限测试。
数据一致性测试。
异常恢复测试。
部署测试。
备份恢复测试。

验收：

所有核心用例通过。
无重复扣分。
无重复退款。
无重复领取。
无跨群组数据泄露。
无越权操作。
数据库可以恢复。
6. API 设计

建议统一内部服务接口。

用户

GET /api/v1/users/me

GET /api/v1/users/me/points

GET /api/v1/users/me/transactions

GET /api/v1/users/me/packets

Bot

GET /api/v1/bots

POST /api/v1/bots

PATCH /api/v1/bots/{id}

DELETE /api/v1/bots/{id}

群组

GET /api/v1/groups

POST /api/v1/groups

GET /api/v1/groups/{id}/config

PATCH /api/v1/groups/{id}/config

红包

POST /api/v1/packets

GET /api/v1/packets/{id}

POST /api/v1/packets/{id}/claims

GET /api/v1/packets/{id}/claims

礼包轮次

GET /api/v1/rounds/{id}

GET /api/v1/rounds/{id}/best-candidate

POST /api/v1/rounds/{id}/next-round/confirm

POST /api/v1/rounds/{id}/next-round/decline

工作人员

GET /api/v1/staff

POST /api/v1/staff

GET /api/v1/staff/{id}/statistics

邀请

GET /api/v1/invitations

GET /api/v1/invitations/statistics

所有 API 必须验证身份、权限及幂等键。

7. 测试要求
积分测试
两位小数。
积分不足。
重复扣分。
重复退款。
冻结及解冻。
并发扣分。
管理员手动扣除正常扣除（校验 `ADMIN_DEDUCT` 负向流水、关联 `transaction_id` 审计日志与用户通知）。
管理员扣除金额超过可用余额（失败零流水）。
管理员尝试扣除冻结积分（拒绝且冻结余额不变）。
管理员扣除金额为零（拒绝且零流水）。
管理员扣除负数（拒绝且零流水）。
管理员扣除超过两位小数（拒绝且零流水）。
管理员扣除未填写原因（拒绝且零流水）。
未授权管理员执行扣除/发放操作（校验 `POINT_DEDUCT` / `POINT_GRANT` 默认拒绝）。
管理员重复点击确认扣除（幂等保护，仅扣一次）。
管理员扣除期间数据库事务失败回滚（零错误扣分、零成功流水）。
红包与展示测试
正常创建（含 9 步检查顺序与普通/福利开关独立校验）。
余额不足。
超出金额范围。
份数超限。
随机拆包最小单份 `0.01` 积分校验（`total_points < total_count * 0.01` 拒绝；拆分每份 `>= 0.01` 且总和精确等于 `total_points`）。
角色金额精度差异：普通用户小数金额拒绝；管理员和工作人员两位小数允许。
有效期范围校验：`1 至 1440` 分钟边界通过，`0` 或 `1441` 拒绝，默认 `10` 分钟。
福利红包豁免参与门槛且领取直接到账 `available_balance`（不冻结、`claim_status = RELEASED`）。
未开启礼包接龙的普通红包领取直接到账 `available_balance`（不冻结、`claim_status = RELEASED`）。
群组静态门槛为 `0` 时豁免，`> 0` 时严格大于 `>`（`available_balance == threshold` 拒绝）。
定时红包创建时预冻结资金（`SCHEDULED_PACKET_FREEZE`）；到点发布扣冻结；发布前取消或失败解冻退回原出资账户。
重复领取（禁止同一用户重复领取同一红包/轮次）。
红包过期。
Telegram 首次发布失败最多重试 `3` 次（间隔 `2s、5s、10s`），耗尽后标记失败并全额幂等退款。
`UserDisplayService` 脱敏测试：覆盖不同长度 Telegram ID 脱敏（保留末 1 位，其余为 `*`）。
`UserDisplayService` 姓名回退测试：First Name 为空显示 `Telegram用户`、资料缺失显示 `用户`、无 `@username` 正常展示。
历史姓名快照稳定性测试：用户修改 Telegram First Name 后历史领取记录与最佳领取者记录展示不变。
礼包测试
最高积分判定。
同分判定。
所有份额领取完成后自动锁定最佳领取者（`ALL_CLAIMED`）。
创建者及拥有 `ROUND_MANAGE` 权限的管理员提前锁定成功；无权限用户拒绝提前锁定。
0 人领取时禁止提前锁定。
锁定后停止领取。
成功解冻至领取用户本人 `available_balance`。
超时冻结积分退回领取用户本人 `available_balance`（`CLAIM_REFUND`，严禁转入工作人员账户）。
所有礼包轮次（含工作人员出资及最佳领取者个人出资的下一轮）未领取余额统一退回工作人员礼包资金账户（`ROUND_UNCLAIMED_RETURN`）。
下一轮自愿确认（确认有效期 `10 分钟`；超时自动转为 `DECLINED` 且主状态 `COMPLETED`）。
私聊发送失败时降级群内按钮完成确认（仅限 `best_user_id` 点击，他人代点拒绝）。
下一轮创建失败（首次发布失败重试 3 次 `2s/5s/10s` 后全额幂等退款）。
重复执行结算。
`round_status`（8 状态，含 `BEST_LOCKED`、`COMPLETED`）与 `next_round_status`（6 状态）独立状态转换与幂等测试。
18 个统一事件追加写入与流水关联验证（无旧版单一锁定状态或旧事件名称）。
历史数据迁移方案验证测试（状态拆分映射与事件无损保留）。
`available_balance < current_round.total_amount` 拒绝领取。
`available_balance == current_round.total_amount` 允许领取（边界通过）。
`available_balance > current_round.total_amount` 允许领取。
双重校验取更严（群组 `participation_balance_threshold > 0` 高于或等于 `current_round.total_amount` 时仍须满足 `available_balance > threshold`；为 `0` 时豁免静态门槛）。
冻结积分不计入参与资格（`available_balance < total_amount` 但 `available + frozen >= total_amount` 必须拒绝，且不得借助本次领取冻结积分过检）。
领取并发扣减可用余额竞态下通过数据库事务行锁准确拦截。
下一轮金额固定等于上一轮总额且篡改金额请求被拒绝、创建失败全额退款。
权限、工作人员与恢复测试
普通用户不能访问管理菜单。
工作人员通过管理 Bot 受限菜单访问授权群组，不能修改未授权群组。
每个群互动 Bot 默认最多 5 名协助人员（超限拒绝）。
工作人员普通礼包默认使用 `staff_fund_accounts`，严禁接收用户冻结积分。
协助人员权限受限。
冻结用户不能参与活动。
非授权 Bot 不能调用对应群组业务。
`PermissionService` 单一权限源测试：默认拒绝、角色默认权限、个人权限覆盖、显式 `DENY` 拒绝优先。
群组功能开关与用户权限相互独立测试。
权限变更审计日志与旧配置迁移前后权限结果一致性测试。
Worker 重启或租约超时后 `scheduled_tasks` 幂等恢复与滞留中间态轮次续执行测试。
8. 开发交付要求

每个 Phase 必须提交：

已完成文件清单。
数据库变化。
功能实现说明。
测试结果。
未解决问题。
下一阶段计划。

不得以代码生成完成代替测试通过。
