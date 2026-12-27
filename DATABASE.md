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
interaction_bot_id UNIQUE（仅允许一个有效绑定）。
interaction_bot_id 外键关联 telegram_bots。
6. 群组配置 group_bot_configs
字段	类型	说明
id	BIGINT	主键
group_id	BIGINT	群组
min_packet_points	DECIMAL(18,2)	最低积分
max_packet_points	DECIMAL(18,2)	最高积分
default_packet_count	INTEGER	默认份数
min_packet_count	INTEGER	最低份数
max_packet_count	INTEGER	最高份数
default_expiry_seconds	INTEGER	默认有效期
participation_balance_min	DECIMAL(18,2)	参与门槛
allow_user_create	BOOLEAN	普通用户权限
allow_staff_create	BOOLEAN	工作人员权限
allow_admin_create	BOOLEAN	管理员权限
enable_scheduled	BOOLEAN	定时发布
enable_best_claimant	BOOLEAN	最佳领取者
enable_gift_round	BOOLEAN	礼包轮次
config_version	INTEGER	配置版本
updated_at	TIMESTAMPTZ	更新时间

约束：

group_id UNIQUE。
min_packet_points <= max_packet_points。
min_packet_count <= max_packet_count。
default_expiry_seconds > 0。

默认有效期 600 秒。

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
同一工作人员不能重复分配同一 Bot。
9. 群组权限 group_permissions
字段	类型	说明
id	BIGINT	主键
group_id	BIGINT	群组
role_name	VARCHAR(50)	角色
permission_code	VARCHAR(100)	权限代码
enabled	BOOLEAN	是否启用

建议权限代码：

PACKET_CREATE。
PACKET_VIEW。
PACKET_MANAGE。
STAFF_VIEW。
GROUP_CONFIG_VIEW。
GROUP_CONFIG_EDIT。
STATISTICS_VIEW。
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
user_id	BIGINT	用户
transaction_type	VARCHAR(40)	业务类型
amount	DECIMAL(18,2)	变动积分
available_before	DECIMAL(18,2)	变动前可用余额
available_after	DECIMAL(18,2)	变动后可用余额
frozen_before	DECIMAL(18,2)	变动前冻结余额
frozen_after	DECIMAL(18,2)	变动后冻结余额
reference_type	VARCHAR(40)	关联业务
reference_id	BIGINT	关联 ID
created_at	TIMESTAMPTZ	创建时间

transaction_type：

ADMIN_GRANT。
WELFARE_GRANT。
PACKET_CREATE。
PACKET_CLAIM_FREEZE。
CLAIM_RELEASE。
CLAIM_REFUND。
PACKET_REFUND。
NEXT_ROUND_CREATE。

唯一索引：

transaction_no。
12. 红包表 red_packets
字段	类型	说明
id	BIGINT	主键
packet_no	VARCHAR(64)	红包编号
group_id	BIGINT	群组
creator_user_id	BIGINT	创建者
packet_type	VARCHAR(30)	NORMAL/WELFARE
total_points	DECIMAL(18,2)	总积分
total_count	INTEGER	总份数
claimed_points	DECIMAL(18,2)	已领取积分
claimed_count	INTEGER	已领取份数
status	VARCHAR(30)	状态
config_snapshot	JSONB	创建时配置
expires_at	TIMESTAMPTZ	到期时间
created_at	TIMESTAMPTZ	创建时间

packet_no UNIQUE。

13. 红包领取表 red_packet_claims
字段	类型	说明
id	BIGINT	主键
packet_id	BIGINT	红包
user_id	BIGINT	用户
claim_points	DECIMAL(18,2)	领取积分
claim_status	VARCHAR(30)	状态
claimed_at	TIMESTAMPTZ	领取时间
released_at	TIMESTAMPTZ	解冻时间

状态：

FROZEN。
RELEASED。
REFUNDED。

约束：

同一红包每个用户是否允许多次领取，由产品规则配置。
同一次领取请求必须具有幂等键。
14. 礼包轮次 gift_rounds
字段	类型	说明
id	BIGINT	主键
round_no	VARCHAR(64)	轮次编号
packet_id	BIGINT	原红包
group_id	BIGINT	群组
staff_id	BIGINT	关联工作人员
round_status	VARCHAR(30)	轮次状态
best_user_id	BIGINT	最佳领取者
best_claim_id	BIGINT	最佳领取记录
best_claim_points	DECIMAL(18,2)	最高领取积分
started_at	TIMESTAMPTZ	开始时间
expires_at	TIMESTAMPTZ	到期时间
locked_at	TIMESTAMPTZ	锁定时间
ended_at	TIMESTAMPTZ	结束时间

状态：

PENDING。
ACTIVE。
LOCKED。
SUCCESS。
EXPIRED。
ROLLBACK。
REFUNDED。
15. 礼包轮次事件 gift_round_events
字段	类型	说明
id	BIGINT	主键
round_id	BIGINT	轮次
event_type	VARCHAR(50)	事件类型
event_data	JSONB	事件内容
idempotency_key	VARCHAR(100)	幂等键
created_at	TIMESTAMPTZ	创建时间

事件：

ROUND_CREATED。
CLAIM_RECEIVED。
BEST_CANDIDATE_UPDATED。
BEST_CANDIDATE_LOCKED。
ROUND_STOPPED。
CLAIM_RELEASED。
CLAIM_REFUNDED。
NEXT_ROUND_REQUESTED。
NEXT_ROUND_CONFIRMED。
ROUND_EXPIRED。
16. 最佳领取者结果 gift_round_results

记录：

轮次 ID。
最佳用户 ID。
领取记录 ID。
领取积分。
判定规则版本。
判定时间。
锁定依据。

每轮最多一条最终结果。

17. 工作人员资金账户 staff_fund_accounts
字段	类型	说明
id	BIGINT	主键
staff_id	BIGINT	工作人员
available_balance	DECIMAL(18,2)	可用积分
frozen_balance	DECIMAL(18,2)	冻结积分
updated_at	TIMESTAMPTZ	更新时间
18. 工作人员资金流水 staff_fund_records

记录：

资金账户 ID。
变动金额。
业务类型。
来源业务。
变动前余额。
变动后余额。
创建时间。

工作人员资金账户不得接收用户已经领取的冻结积分。

只允许接收合法的未领取红包余额退款等资金来源。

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

字段：

id。
task_type。
reference_id。
scheduled_at。
task_status。
retry_count。
last_error。
created_at。

必须支持重复执行保护。

21. 审计日志 admin_audit_logs

记录：

操作管理员。
操作类型。
操作对象。
修改前内容。
修改后内容。
IP 或来源信息（适用时）。
操作时间。
22. 索引要求

重点索引：

users.telegram_user_id UNIQUE。
telegram_groups.telegram_chat_id UNIQUE。
red_packets.packet_no UNIQUE。
red_packets(group_id,status)。
red_packet_claims(packet_id,user_id)。
gift_rounds(round_no) UNIQUE。
gift_rounds(group_id,round_status)。
point_transactions(user_id,created_at)。
invitation_attributions(user_id) UNIQUE。
scheduled_tasks(task_status,scheduled_at)。
23. 事务规则

以下操作必须在事务内完成：

创建红包及积分扣除。
红包领取及积分冻结。
红包失败退款。
成功结算及积分解冻。
超时退款。
下一轮礼包创建及最佳领取者扣分。
工作人员资金账户退款。

禁止仅修改余额字段而不写流水。

24. 数据一致性

每次业务完成后必须满足：

用户可用积分 + 用户冻结积分 = 用户账户当前总持有积分。

工作人员账户余额必须与工作人员资金流水一致。

每轮礼包的已领取积分、未领取积分、退款积分必须可以核对。

历史业务记录不允许物理删除。
