TG Hongbao 2.0 — DATABASE
数据库：PostgreSQL 16+
ORM：建议 Prisma 或 SQLAlchemy
字符编码：UTF-8
时间：数据库统一 UTC
金额类型：DECIMAL(18,2)
1. 数据库设计原则
Telegram User ID 全局唯一。
所有 Bot 共享统一用户数据。
一个群组只能绑定一个有效群互动 Bot。
所有积分变化必须记录流水。
所有红包必须保存创建时配置快照。
所有礼包轮次独立。
冻结积分与可用积分分开管理。
所有资金操作使用数据库事务。
关键业务使用幂等编号。
已完成的账务记录不允许直接删除。
2. 核心数据关系
text
users
  |
  +---- point_accounts
  |         |
  |         +---- point_transactions
  |
  +---- red_packet_claims
  |
  +---- invitation_attributions

telegram_bots
  |
  +---- telegram_groups
  |
  +---- bot_assignments
  |
  +---- group_bot_configs
  |
  +---- group_permissions

red_packets
  |
  +---- red_packet_claims
  |
  +---- gift_rounds
           |
           +---- gift_round_events
           |
           +---- gift_round_results

staff_fund_accounts
  |
  +---- staff_fund_records

staff_members
  |
  +---- invitation_links
  |
  +---- staff_statistics

3. 用户表 users

字段：

字段	类型	说明
id	BIGINT	主键
telegram_user_id	BIGINT	Telegram 唯一 ID
username	VARCHAR(255)	用户名
first_name	VARCHAR(255)	名字
last_name	VARCHAR(255)	姓氏
status	VARCHAR(20)	ACTIVE/FROZEN/DISABLED
created_at	TIMESTAMPTZ	创建时间
updated_at	TIMESTAMPTZ	更新时间
last_active_at	TIMESTAMPTZ	最近活跃

约束：

telegram_user_id UNIQUE。
status 建立索引。
4. Bot 表 telegram_bots
字段	类型	说明
id	BIGINT	主键
telegram_bot_id	BIGINT	Telegram Bot ID
bot_name	VARCHAR(255)	Bot 名称
bot_username	VARCHAR(255)	Bot 用户名
bot_type	VARCHAR(30)	MANAGEMENT/USER_SERVICE/GROUP_INTERACTION
encrypted_token	TEXT	加密保存的 Token
status	VARCHAR(20)	ACTIVE/INACTIVE
created_at	TIMESTAMPTZ	创建时间

约束：

telegram_bot_id UNIQUE。
不保存明文 Bot Token。
Token 只能通过受控密钥服务解密。

管理 Bot 和用户服务 Bot 各只有一个有效实例。

群互动 Bot 可以有多个。

5. 群组表 telegram_groups
字段	类型	说明
id	BIGINT	主键
telegram_chat_id	BIGINT	Telegram 群组 ID
group_name	VARCHAR(255)	群组名称
interaction_bot_id	BIGINT	群互动 Bot
status	VARCHAR(20)	ACTIVE/INACTIVE
created_at	TIMESTAMPTZ	创建时间

约束：

telegram_chat_id UNIQUE。
一个群组只能绑定一个有效群互动 Bot；一个群互动 Bot 默认只绑定一个群组。
interaction_bot_id 允许解绑置空，并对有效绑定建立局部唯一索引：`UNIQUE (interaction_bot_id) WHERE status = 'ACTIVE' AND interaction_bot_id IS NOT NULL`（避免历史解绑记录阻塞后续重绑）。
interaction_bot_id 外键关联 telegram_bots。
6. 群组配置 group_bot_configs

`group_bot_configs` 只负责群组业务配置和功能开关，严禁存放或用于判断任何用户创建权限。权限判断唯一数据源为 `group_permissions`。

字段	类型	说明
id	BIGINT	主键
group_id	BIGINT	群组
min_packet_amount	DECIMAL(18,2)	最低红包积分
max_packet_amount	DECIMAL(18,2)	最高红包积分
default_packet_count	INTEGER	默认份数
min_packet_count	INTEGER	最低份数
max_packet_count	INTEGER	最高份数
default_expire_minutes	INTEGER	默认有效期（分钟，默认 10）
min_expire_minutes	INTEGER	允许最小有效期（分钟，默认 1）
max_expire_minutes	INTEGER	允许最大有效期（分钟，默认 1440）
participation_balance_threshold	DECIMAL(18,2)	参与门槛（0 表示豁免；>0 时严格大于；福利红包豁免）
enable_normal_packet	BOOLEAN	是否启用普通红包
enable_welfare_packet	BOOLEAN	是否启用福利红包
enable_scheduled	BOOLEAN	定时发布
enable_best_claimant	BOOLEAN	最佳领取者
enable_gift_round	BOOLEAN	礼包轮次
config_version	INTEGER	配置版本
updated_at	TIMESTAMPTZ	更新时间

约束：

group_id UNIQUE。
min_packet_amount <= max_packet_amount。
min_packet_count <= max_packet_count。
1 <= min_expire_minutes <= default_expire_minutes <= max_expire_minutes <= 1440。
participation_balance_threshold >= 0（值为 `0` 时豁免群组静态门槛；大于 `0` 时要求 `user.available_balance > participation_balance_threshold`；福利红包豁免参与门槛）。

默认有效期 10 分钟（允许范围 1 至 1440 分钟）。

旧字段迁移说明（如存在历史数据库）：

若历史库曾包含 `allow_user_create`、`allow_staff_create`、`allow_admin_create` 字段，迁移时必须先盘点原有配置，将其转换为 `group_permissions` 中的 `PACKET_CREATE` 权限记录并核对迁移前后权限结果一致，保留数据库备份和迁移审计记录，确认无误后再删除上述旧列，不得直接删除已有权限数据。

7. 工作人员表 staff_members
字段	类型	说明
id	BIGINT	主键
user_id	BIGINT	关联用户
staff_status	VARCHAR(20)	状态
created_at	TIMESTAMPTZ	创建时间
8. 工作人员 Bot 分配 bot_assignments
字段	类型	说明
id	BIGINT	主键
bot_id	BIGINT	群互动 Bot
staff_id	BIGINT	工作人员
assignment_role	VARCHAR(20)	PRIMARY/ASSISTANT
status	VARCHAR(20)	状态
created_at	TIMESTAMPTZ	创建时间

约束：

每个 Bot 最多一个有效 PRIMARY。
每个群互动 Bot 默认最多 `5` 名有效 `ASSISTANT`（上限由 `system_settings` 中的 `max_assistants_per_bot` 控制，默认 5）。
同一工作人员不能重复分配同一 Bot。
9. 群组权限 group_permissions

`group_permissions` 是群组唯一权限数据源。所有 Bot Handler 和 API 必须通过 `PermissionService` 校验权限，禁止直接通过 `group_bot_configs` 判断创建权限，禁止在 Bot Handler 中硬编码角色权限。

字段	类型	说明
id	BIGINT	主键
group_id	BIGINT	群组
role_name	VARCHAR(50)	角色（ADMIN/STAFF/ASSISTANT/USER，个人覆盖时可为空）
user_id	BIGINT	用户 ID（角色默认时为空，个人覆盖时必填）
permission_code	VARCHAR(100)	权限代码
effect	VARCHAR(10)	ALLOW/DENY
updated_by	BIGINT	操作人
updated_at	TIMESTAMPTZ	更新时间

必选群组权限代码：

PACKET_CREATE。
WELFARE_PACKET_CREATE。
PACKET_CANCEL。
PACKET_VIEW_RECORDS。
GROUP_CONFIG_EDIT。
STAFF_MANAGE。
ROUND_MANAGE。
STATISTICS_VIEW。

平台管理员积分权限代码（独立权限，默认拒绝，记录操作人）：

POINT_GRANT（发放积分）。
POINT_DEDUCT（扣除积分）。

判定优先级（默认全部拒绝）：

1. 显式 `DENY` 拒绝优先（不可被任何 `ALLOW` 覆盖）。
2. 个人权限覆盖（无 `DENY` 冲突时，针对 `user_id` 的 `ALLOW` 生效）。
3. 角色默认权限（`role_name` 对应规则生效）。
4. 默认拒绝（无匹配记录一律拒绝）。

所有权限变更必须记录审计日志。
10. 积分账户 point_accounts
字段	类型	说明
id	BIGINT	主键
user_id	BIGINT	用户
available_balance	DECIMAL(18,2)	可用积分
frozen_balance	DECIMAL(18,2)	冻结积分
total_earned	DECIMAL(18,2)	累计收入
total_spent	DECIMAL(18,2)	累计支出
updated_at	TIMESTAMPTZ	更新时间

约束：

user_id UNIQUE。
余额不能小于零。
11. 积分流水 point_transactions
字段	类型	说明
id	BIGINT	主键
transaction_no	VARCHAR(64)	唯一业务编号
idempotency_key	VARCHAR(100)	幂等键（UNIQUE）
user_id	BIGINT	用户
operator_id	BIGINT	操作人员（管理员操作必填）
transaction_type	VARCHAR(40)	业务类型
amount	DECIMAL(18,2)	变动积分（扣除类采用负向记录）
available_before	DECIMAL(18,2)	变动前可用余额（对应 balance_before）
available_after	DECIMAL(18,2)	变动后可用余额（对应 balance_after）
frozen_before	DECIMAL(18,2)	变动前冻结余额
frozen_after	DECIMAL(18,2)	变动后冻结余额
reason	VARCHAR(500)	变动原因（管理员扣除必填）
reference_type	VARCHAR(40)	关联业务
reference_id	BIGINT	关联 ID
created_at	TIMESTAMPTZ	创建时间

transaction_type（共 13 个完整闭环枚举）：

ADMIN_GRANT（管理员发放）。
ADMIN_DEDUCT（管理员手动扣除，负向记录）。
WELFARE_GRANT（福利红包领取直接到账，不冻结）。
PACKET_CREATE（立即红包创建扣除）。
SCHEDULED_PACKET_FREEZE（定时红包创建预冻结资金）。
SCHEDULED_PACKET_PUBLISH（定时红包到点发布扣除预冻结资金）。
SCHEDULED_PACKET_CANCEL_REFUND（定时红包取消或发布失败解冻退回可用余额）。
PACKET_CLAIM_DIRECT（未开启礼包接龙的普通红包领取直接到账，不冻结）。
PACKET_CLAIM_FREEZE（开启礼包接龙领取冻结）。
CLAIM_RELEASE（接龙成功锁定解冻至用户可用余额）。
CLAIM_REFUND（接龙超时冻结积分退回领取用户本人可用余额）。
PACKET_REFUND（立即红包/下一轮发布失败或非接龙红包过期未领退款）。
NEXT_ROUND_CREATE（下一轮最佳领取者确认扣除可用积分）。

扣除类账务规范：

`ADMIN_DEDUCT` 等手动扣除操作采用统一负向账务记录规范（`amount < 0`），只能扣减 `available_balance`，严禁扣减 `frozen_balance`，不允许产生负余额；失败场景不得产生成功流水。

唯一索引：

transaction_no。
idempotency_key。
12. 红包表 red_packets
字段	类型	说明
id	BIGINT	主键
packet_no	VARCHAR(64)	红包编号
idempotency_key	VARCHAR(100)	创建幂等键（UNIQUE）
group_id	BIGINT	群组
bot_id	BIGINT	发布所用群互动 Bot
telegram_chat_id	BIGINT	目标群组 Chat ID
telegram_message_id	BIGINT	群消息 ID（发布成功后写入）
creator_user_id	BIGINT	创建者
packet_type	VARCHAR(30)	NORMAL/WELFARE
funding_source_type	VARCHAR(30)	出资账户类型（USER_ACCOUNT/ADMIN_ACCOUNT/STAFF_FUND_ACCOUNT，工作人员普通礼包默认 STAFF_FUND_ACCOUNT）
funding_source_id	BIGINT	出资账户 ID
total_points	DECIMAL(18,2)	总积分（普通用户整数；管理员/工作人员允许两位小数）
total_count	INTEGER	总份数（最小单份 0.01，需满足 total_points >= total_count * 0.01）
claimed_points	DECIMAL(18,2)	已领取积分
claimed_count	INTEGER	已领取份数
status	VARCHAR(30)	状态
config_snapshot	JSONB	创建时配置
scheduled_at	TIMESTAMPTZ	定时发布时间（可空；定时红包创建时预冻结资金）
retry_count	INTEGER	当前发布重试次数（默认 0）
max_retries	INTEGER	最大重试次数（默认 3，间隔 2s/5s/10s）
failure_reason	TEXT	发布失败原因（可空）
expires_at	TIMESTAMPTZ	到期时间（默认 10 分钟，允许范围 1 至 1440 分钟）
created_at	TIMESTAMPTZ	创建时间

packet_no UNIQUE；idempotency_key UNIQUE。

13. 红包领取表 red_packet_claims
字段	类型	说明
id	BIGINT	主键
packet_id	BIGINT	红包
user_id	BIGINT	用户
first_name_snapshot	VARCHAR(255)	领取时的 Telegram First Name 快照
claim_points	DECIMAL(18,2)	领取积分
claim_status	VARCHAR(30)	状态
idempotency_key	VARCHAR(100)	领取请求幂等键（UNIQUE）
claimed_at	TIMESTAMPTZ	领取时间
released_at	TIMESTAMPTZ	解冻/直达时间

状态：

FROZEN（开启礼包接龙领取后冻结）。
RELEASED（接龙成功锁定时解冻至本人 `available_balance`；或福利红包、未开启礼包接龙的普通红包领取后直接到账 `available_balance`，此时 `released_at = claimed_at`）。
REFUNDED（接龙超时时冻结积分退回领取用户本人 `available_balance`，严禁转入工作人员账户）。

约束：

明确禁止同一用户重复领取同一红包/轮次（每人限领 1 次），强制唯一约束：`UNIQUE (packet_id, user_id)`。
同一次领取请求必须具有幂等键：`idempotency_key UNIQUE`。
必须保存领取时的 First Name 快照（`first_name_snapshot`），历史领取记录不得因用户后续修改 Telegram 姓名而自动变化；公开记录通过 `UserDisplayService` 使用脱敏 ID 与姓名快照展示。
14. 礼包轮次 gift_rounds
字段	类型	说明
id	BIGINT	主键
round_no	VARCHAR(64)	轮次编号
packet_id	BIGINT	原红包（UNIQUE）
group_id	BIGINT	群组
staff_id	BIGINT	关联工作人员（未领取余额退回其礼包资金账户）
funding_source_type	VARCHAR(30)	出资账户类型（USER_ACCOUNT/ADMIN_ACCOUNT/STAFF_FUND_ACCOUNT）
funding_source_id	BIGINT	出资账户 ID
total_amount	DECIMAL(18,2)	当前轮次礼包总积分（创建后不可修改；下一轮固定等于上一轮总额）
round_status	VARCHAR(30)	轮次主状态（8 个枚举值）
next_round_status	VARCHAR(30)	独立下一轮申请状态（6 个枚举值，默认 NOT_AVAILABLE）
next_round_offer_expires_at	TIMESTAMPTZ	下一轮确认有效期截止时间（发出后 10 分钟）
next_round_offer_channel	VARCHAR(20)	确认通知渠道（PRIVATE_CHAT/GROUP_FALLBACK）
next_round_offer_message_id	BIGINT	确认通知消息 ID（可空）
lock_trigger_type	VARCHAR(30)	锁定触发类型（ALL_CLAIMED/CREATOR_EARLY_LOCK/ADMIN_EARLY_LOCK）
locked_by_user_id	BIGINT	提前锁定操作人（可空）
parent_round_id	BIGINT	上一轮次 ID（可空）
next_round_id	BIGINT	下一轮次 ID（可空，UNIQUE）
best_user_id	BIGINT	最佳领取者
best_claim_id	BIGINT	最佳领取记录
best_claim_points	DECIMAL(18,2)	最高领取积分
started_at	TIMESTAMPTZ	开始时间
expires_at	TIMESTAMPTZ	到期时间（默认 10 分钟，允许范围 1 至 1440 分钟）
locked_at	TIMESTAMPTZ	锁定时间
ended_at	TIMESTAMPTZ	结束时间

轮次主状态 `round_status`（8 个状态，已彻底废除旧版单一锁定状态名）：

PENDING。
ACTIVE。
BEST_LOCKED。
SUCCESS。
EXPIRED。
ROLLBACK。
REFUNDED。
COMPLETED。

独立下一轮申请状态 `next_round_status`（6 个状态，不得与轮次主状态混用）：

NOT_AVAILABLE。
OFFERED。
CONFIRMED。
DECLINED。
CREATED。
FAILED。

约束与迁移说明：

`total_amount` 创建时必须与关联 `red_packets.total_points` 一致且不可修改；存在 `parent_round_id` 时，`next_round.total_amount` 必须严格等于父轮次 `total_amount`，最佳领取者不能修改下一轮金额。
开启礼包接龙的红包在领取前，必须在数据库事务内锁定用户 `point_accounts` 并执行双重参与资格校验（取更严）：当 `participation_balance_threshold > 0` 时须满足 `user.available_balance > participation_balance_threshold`（为 `0` 时豁免）；且必须满足 `user.available_balance >= current_round.total_amount`（允许等于，严禁计入 `frozen_balance` 或本次领取临时冻结积分）。
所有份额领完自动锁定（`ALL_CLAIMED`）；仅创建者与拥有 `ROUND_MANAGE` 权限的管理员可提前锁定；0 人领取禁止提前锁定。
所有礼包轮次成功锁定或超时结束后的未领取积分，统一退回该轮次对应的工作人员礼包资金账户（`staff_fund_accounts`，写入 `ROUND_UNCLAIMED_RETURN`）；超时冻结积分退回领取用户本人 `available_balance`（严禁转入工作人员账户）。
下一轮确认有效期为 `10 分钟`，私聊失败时降级通过群内确认按钮完成（仅限 `best_user_id` 点击）。
所有状态转换必须检查当前状态并具备幂等保护。
`parent_round_id` 建立非空局部唯一约束，防止同一轮次重复创建下一轮。
若存在历史数据库迁移：将旧版单一锁定状态值映射更新为 `BEST_LOCKED`；将原混合在主状态中的下一轮选项/确认/拒绝/已创建状态拆分迁移至 `next_round_status` 字段（同时修正对应的 `round_status` 为 `SUCCESS` 或 `COMPLETED`）；严禁直接删除历史轮次或历史事件记录。
15. 礼包轮次事件 gift_round_events

事件表采用追加记录（append-only）方式，禁止删除历史事件；所有事件必须关联 `round_id`；账务类事件必须支持关联积分流水或工作人员资金流水。

字段	类型	说明
id	BIGINT	主键
round_id	BIGINT	轮次（非空外键）
event_type	VARCHAR(50)	统一事件枚举（18 个）
event_data	JSONB	事件内容
point_transaction_id	BIGINT	关联积分流水 ID（可空，外键关联 point_transactions.id）
staff_fund_record_id	BIGINT	关联工作人员资金流水 ID（可空，外键关联 staff_fund_records.id）
idempotency_key	VARCHAR(100)	幂等键
created_at	TIMESTAMPTZ	创建时间

统一事件枚举（共 18 个，与 GIFT_ROUND_RULES.md 及代码枚举保持逐字一致）：

ROUND_CREATED。
ROUND_STARTED。
CLAIM_CREATED。
CLAIM_FROZEN。
BEST_CANDIDATE_UPDATED。
ROUND_LOCKED。
BEST_USER_SELECTED。
CLAIM_RELEASED。
UNCLAIMED_BALANCE_RETURNED。
ROUND_EXPIRED。
ROUND_ROLLBACK_STARTED。
CLAIM_REFUNDED。
NEXT_ROUND_OFFERED。
NEXT_ROUND_ACCEPTED。
NEXT_ROUND_DECLINED。
NEXT_ROUND_CREATED。
NEXT_ROUND_FAILED。
ROUND_COMPLETED。
16. 最佳领取者结果 gift_round_results

记录：

轮次 ID。
最佳用户 ID。
领取记录 ID（用于读取领取时的 `first_name_snapshot`，保持公开历史结果稳定）。
领取积分。
判定规则版本。
判定时间。
锁定依据。

每轮最多一条最终结果。

17. 工作人员资金账户 staff_fund_accounts

工作人员拥有独立礼包资金账户，工作人员创建普通礼包默认使用此账户。

字段	类型	说明
id	BIGINT	主键
staff_id	BIGINT	工作人员（UNIQUE）
available_balance	DECIMAL(18,2)	可用积分
frozen_balance	DECIMAL(18,2)	冻结积分
created_at	TIMESTAMPTZ	创建时间
updated_at	TIMESTAMPTZ	更新时间

约束：

staff_id UNIQUE。
CHECK (available_balance >= 0 AND frozen_balance >= 0)。
18. 工作人员资金流水 staff_fund_records

字段	类型	说明
id	BIGINT	主键
record_no	VARCHAR(64)	唯一流水编号（UNIQUE）
idempotency_key	VARCHAR(100)	幂等键（UNIQUE）
fund_account_id	BIGINT	资金账户 ID（外键关联 staff_fund_accounts.id）
staff_id	BIGINT	工作人员 ID
operator_id	BIGINT	操作人（管理员划拨/回收时必填）
record_type	VARCHAR(40)	业务类型（8 个枚举值）
amount	DECIMAL(18,2)	变动金额
available_before	DECIMAL(18,2)	变动前可用余额
available_after	DECIMAL(18,2)	变动后可用余额
frozen_before	DECIMAL(18,2)	变动前冻结余额
frozen_after	DECIMAL(18,2)	变动后冻结余额
reference_type	VARCHAR(40)	关联业务
reference_id	BIGINT	关联 ID
reason	VARCHAR(500)	变动原因（可空）
created_at	TIMESTAMPTZ	创建时间

record_type（共 8 个枚举值）：

ADMIN_ALLOCATE（管理员划拨资金）。
ADMIN_RECLAIM（管理员回收资金）。
PACKET_CREATE（工作人员普通礼包创建扣款）。
SCHEDULED_PACKET_FREEZE（定时礼包创建预冻结资金）。
SCHEDULED_PACKET_PUBLISH（定时礼包到点发布扣减预冻结资金）。
SCHEDULED_PACKET_CANCEL_REFUND（定时礼包取消或发布失败解冻退回）。
PACKET_REFUND（立即礼包发布失败退款）。
ROUND_UNCLAIMED_RETURN（所有礼包轮次成功锁定或超时结束的未领取余额退回）。

安全约束：

工作人员资金账户**严禁接收用户已经领取的冻结积分**。
允许接收合法的管理员划拨、工作人员礼包发布失败/定时取消退款，以及**所有礼包轮次的未领取余额退回**（`ROUND_UNCLAIMED_RETURN`）。

19. 邀请系统

invitation_links：

id。
staff_id。
bot_id。
group_id。
invite_code。
status。
created_at。

invitation_attributions：

id。
user_id。
staff_id。
bot_id。
group_id。
attributed_at。
source_invite_id。

一个用户只能有一个首次有效邀请归属。

20. 定时任务 scheduled_tasks

字段	类型	说明
id	BIGINT	主键
task_type	VARCHAR(50)	任务类型（6 个枚举值）
reference_id	BIGINT	关联业务 ID
idempotency_key	VARCHAR(100)	幂等键（UNIQUE）
payload	JSONB	任务载荷
scheduled_at	TIMESTAMPTZ	计划执行时间
next_retry_at	TIMESTAMPTZ	下次重试时间（可空）
task_status	VARCHAR(20)	任务状态（PENDING/RUNNING/COMPLETED/FAILED/CANCELLED）
retry_count	INTEGER	已重试次数（默认 0）
max_retries	INTEGER	最大重试次数（默认 3）
locked_by	VARCHAR(100)	执行节点标识（可空）
locked_at	TIMESTAMPTZ	租约锁定时间（可空）
last_error	TEXT	最近错误信息（可空）
executed_at	TIMESTAMPTZ	完成执行时间（可空）
created_at	TIMESTAMPTZ	创建时间
updated_at	TIMESTAMPTZ	更新时间

task_type（共 6 个枚举值）：

PACKET_SCHEDULED_PUBLISH（定时红包到点发布）。
PACKET_PUBLISH_RETRY（首次发布失败重试，最多 3 次，间隔 2s、5s、10s）。
PACKET_EXPIRE（非接龙普通红包/福利红包过期结算）。
ROUND_EXPIRE（礼包轮次独立超时结算）。
NEXT_ROUND_OFFER_EXPIRE（下一轮确认 10 分钟超时自动 DECLINED）。
ROUND_RECOVERY（滞留中间态轮次幂等恢复）。

重启恢复与防重入约束：

所有任务必须通过 `idempotency_key UNIQUE` 及关联业务状态守卫实现重复执行保护。
进程重启或 Worker 失联后，调度器自动扫描 `task_status = 'PENDING'` 及租约超时（`locked_at` 过期）的 `RUNNING` 任务与滞留中间态轮次并幂等续执行。

21. 审计日志 admin_audit_logs 与系统设置 system_settings

`admin_audit_logs` 记录：

操作管理员（`operator_id`）。
操作类型（含 `ADMIN_GRANT`、`ADMIN_DEDUCT`、群组权限变更等）。
操作对象。
关联积分流水 ID（`transaction_id`，可空，用于 `ADMIN_GRANT`/`ADMIN_DEDUCT` 等账务审计）。
修改前内容。
修改后内容。
IP 或来源信息（适用时）。
操作时间。

`system_settings`（全局系统参数表）：保存 `max_assistants_per_bot`（默认 `5`）等平台级可配置默认值，修改须记录审计日志。
22. 索引要求

重点索引：

users.telegram_user_id UNIQUE。
telegram_groups.telegram_chat_id UNIQUE。
telegram_groups(interaction_bot_id) WHERE status = 'ACTIVE' AND interaction_bot_id IS NOT NULL UNIQUE。
red_packets.packet_no UNIQUE。
red_packets.idempotency_key UNIQUE。
red_packets(group_id,status)。
red_packet_claims(packet_id,user_id) UNIQUE。
red_packet_claims(idempotency_key) UNIQUE。
gift_rounds(round_no) UNIQUE。
gift_rounds(group_id,round_status)。
gift_rounds(next_round_status)。
gift_round_events(round_id,idempotency_key) UNIQUE。
point_transactions(user_id,created_at)。
point_transactions(idempotency_key) UNIQUE。
staff_fund_accounts(staff_id) UNIQUE。
staff_fund_records(record_no) UNIQUE。
staff_fund_records(idempotency_key) UNIQUE。
group_permissions(group_id,role_name,user_id,permission_code)。
invitation_attributions(user_id) UNIQUE。
scheduled_tasks(idempotency_key) UNIQUE。
scheduled_tasks(task_status,scheduled_at)。
23. 事务规则

以下操作必须在事务内完成：

创建红包及积分扣除（或定时红包预冻结 `SCHEDULED_PACKET_FREEZE`、工作人员默认扣减 `staff_fund_accounts`）。
定时红包到点发布扣减预冻结，及取消/失败解冻退回。
红包领取及积分冻结或直接到账（福利红包与未开启礼包接龙普通红包直接入账 `available_balance` 不冻结；开启礼包接龙时，须按固定加锁顺序对 `gift_rounds` / `red_packets` 及用户 `point_accounts` 执行 `SELECT ... FOR UPDATE` 行锁，先核验账户状态与 `available_balance` 双重门槛——`participation_balance_threshold > 0` 时须严格大于，`0` 时豁免，且必须满足 `user.available_balance >= current_round.total_amount`，允许等于，严禁计入 `frozen_balance` 或本次领取冻结金额——通过后方可写入领取记录并冻结积分）。
红包发布失败重试（3 次、`2s/5s/10s`）耗尽后全额退款。
成功结算及积分解冻（已领取冻结积分解冻至用户本人 `available_balance`；礼包轮次未领取余额统一退回工作人员礼包资金账户）。
超时退款（接龙超时用户冻结积分退回领取用户本人 `available_balance`；礼包轮次未领取余额统一退回工作人员礼包资金账户；非接龙红包与福利红包未领余额退回原出资账户）。
下一轮礼包创建及最佳领取者扣分（须在事务内锁定用户 `point_accounts` 复核 `available_balance >= next_round.total_amount`，并强制校验 `next_round.total_amount == parent_round.total_amount` 不可修改；创建或发布失败重试 3 次后触发全额幂等退款至最佳领取者个人可用积分账户）。
工作人员资金账户划拨、回收、扣款与退款。

禁止仅修改余额字段而不写流水。

24. 数据一致性

每次业务完成后必须满足：

用户可用积分 + 用户冻结积分 = 用户账户当前总持有积分。

工作人员账户余额必须与工作人员资金流水一致。

每轮礼包的已领取积分、未领取积分、退款积分必须可以核对。

历史业务记录不允许物理删除。
