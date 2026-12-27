TG Hongbao 2.0 — GIFT ROUND RULES
1. 模块定位

积分礼包轮次模块负责管理：

礼包创建。
用户领取。
领取记录。
冻结积分。
最佳领取者候选。
最佳领取者锁定。
本轮结束。
剩余积分处理。
下一轮礼包申请。
超时处理。
账务记录。

本模块不得实现博彩、输赢赔付或概率操控。

2. 基本概念
2.1 礼包

一个独立的积分红包活动。

2.2 轮次

每个礼包对应一个独立轮次。

2.3 领取记录

记录用户从本轮礼包领取的积分数量。

2.4 最佳领取者

本轮所有有效领取记录中，领取积分最高的用户。

2.5 冻结积分

用户领取后暂时不能使用的积分。

2.6 下一轮礼包

最佳领取者可以自愿使用个人可用积分创建的新礼包。

3. 创建规则

创建礼包时必须记录：

群组。
创建者。
总积分（普通用户必须为整数；管理员和工作人员允许两位小数）。
总份数（随机拆包最小单份金额为 `0.01` 积分，必须满足 `total_amount >= total_count × 0.01`）。
创建时间。
失效时间（默认 `10` 分钟，允许配置范围 `1 至 1440 分钟`）。
配置版本。
轮次编号。
初始资金来源（工作人员普通礼包默认使用其独立礼包资金账户 `STAFF_FUND_ACCOUNT`）。

定时红包在创建时预冻结资金（发布前取消或发布失败解冻退回原出资账户）。

首次发布失败后最多重试 `3` 次，重试间隔为 `2 秒、5 秒、10 秒`，超过重试次数后取消发布并全额幂等退回原出资账户。

创建成功后，不能随意修改金额、份数和到期时间。

4. 领取规则

领取前检查（用户点击领取时立即执行，必须在数据库事务内锁定用户积分账户 `SELECT ... FOR UPDATE`，遵循固定加锁顺序防死锁；不满足条件者不得领取）：

1. 用户是否存在，账户状态是否正常（非冻结/禁用）。
2. 群组是否启用活动，礼包是否处于 `ACTIVE` 且未到期。
3. 用户是否已经领取（明确禁止同一用户重复领取同一红包/轮次，每人限领 1 次）。
4. 礼包是否还有剩余份额。
5. 双重参与资格校验（取更严）：
   - 群组静态门槛：当 `participation_balance_threshold > 0` 时，须满足 `user.available_balance > participation_balance_threshold`（严格大于）；为 `0` 时豁免群组静态门槛；
   - 当前轮次总额门槛：必须满足 `user.available_balance >= current_round.total_amount`（允许等于，严禁小于）。

严禁以下行为：

不允许仅在下一轮创建时才检查参与资格。
不允许可用积分小于当前轮次礼包总额或不满足群组参与门槛的用户参与。
不允许使用冻结积分（`frozen_balance`）计算参与资格。
不允许通过领取积分临时增加的冻结余额满足参与门槛。

领取成功后：

创建领取记录，并保存领取时的 Telegram First Name 快照（`first_name_snapshot`，历史记录不随用户后续改名而变化）。
对应积分进入用户冻结余额。
更新礼包领取统计。
更新最佳领取者候选。
写入积分流水。
写入轮次事件（追加记录，关联 `round_id`，账务事件关联对应流水）。

领取操作必须防止重复提交。

5. 最佳领取者判定
5.1 排序规则

第一优先级：

领取积分最高。

第二优先级：

领取积分相同时，领取时间最早者优先。

第三优先级：

如果时间精确到相同时间，使用数据库领取记录 ID 较小者优先。

5.2 候选计算

每次成功领取后，重新计算当前最佳候选。

示例：

用户	领取积分	当前结果
A	5	候选
B	8	新候选
C	6	保持 B
D	8	B 优先（领取时间较早）
5.3 候选与最终结果区别

BEST_CANDIDATE：

当前最高领取积分的候选人。

BEST_LOCKED：

已经完成最终判定的最佳领取者。

两者不能混淆。

公开群消息展示候选人与最终最佳领取者时，必须统一调用 `UserDisplayService`，使用“脱敏 Telegram ID + 领取时 First Name 快照”格式（例如：`****6 · 张三`），按 Telegram ID 长度动态保留末 1 位数字、其余替换为星号，First Name 为空时显示 `Telegram用户`，无法获取用户资料时显示 `用户`，禁止将 `@username` 作为公开展示的必要条件。

最终锁定展示示例：

text
🌟 本轮最佳领取者

用户：****6 · 张三 领取积分：8.00 状态：最佳领取者已锁定

5.4 锁定与提前锁定

锁定触发条件固定如下：

1. 自动锁定：所有份额领取完成后（`claimed_count == total_count`），系统自动锁定最佳领取者（`lock_trigger_type = ALL_CLAIMED`）。
2. 提前锁定：仅允许**创建者**（`CREATOR_EARLY_LOCK`）及拥有 **`ROUND_MANAGE` 权限的管理员**（`ADMIN_EARLY_LOCK`）执行提前锁定。
3. 零人禁止：**0 人领取时（`claimed_count == 0`）禁止提前锁定**。

但不能在仍允许新领取的情况下，仅凭当前最高值就宣称已经得到不可改变的最终结果。

锁定操作必须：

检查本轮状态。
获取本轮数据库锁。
停止新的领取。
重新读取有效领取记录。
计算最终最高领取者。
写入最终结果。
更新轮次状态。
写入审计事件。

同一轮只能锁定一次。

6. 成功结束

最佳领取者锁定后：

原礼包立即停止领取。
生成最终最佳领取者记录。
已领取但冻结的用户积分解冻至各领取用户本人 `available_balance`。
原礼包未领取余额统一退回该轮次对应的工作人员礼包资金账户（写入 `staff_fund_records`，记录 `ROUND_UNCLAIMED_RETURN`）。
向最佳领取者发送通知。
提供下一轮礼包自愿创建选项（独立状态 `next_round_status` 转为 `OFFERED`）。

用户积分解冻和剩余资金退款必须在可恢复、可重试的事务流程中完成。

7. 下一轮礼包
7.1 资金来源与金额规则

第一轮所有参与者均已在领取阶段通过下一轮资金能力前置检查；最佳领取者锁定后，必须具备支付下一轮完整礼包金额的能力。

下一轮礼包金额固定等于上一轮礼包总额（`next_round.total_amount = current_round.total_amount`），最佳领取者不能修改下一轮金额。

下一轮资金由最佳领取者个人可用积分提供。

7.2 创建方式

最佳领取者主动确认，确认有效期为 **10 分钟**（超时未确认自动转为 `next_round_status = DECLINED`，原轮次主状态转为 `COMPLETED`，并写入 `NEXT_ROUND_DECLINED`、`ROUND_COMPLETED` 事件）。

优先通过私聊发送确认通知；若私聊失败，降级通过**群内确认按钮**完成确认（服务端强校验仅限 `best_user_id` 点击，他人点击一律拒绝）。

确认界面显示：

上一轮礼包总额。
下一轮固定所需积分（固定等于上一轮礼包总额，不可修改）。
群组。
默认份数。
默认有效期（10 分钟或该群配置默认值）。
确认有效期（10 分钟）。
相关规则。
7.3 资金操作

用户确认后：

在数据库事务内锁定用户积分账户（`SELECT ... FOR UPDATE`）。
重新验证账户状态。
复核个人可用积分（`available_balance >= next_round.total_amount`，严禁计入冻结积分）。
检查群组配置，并强制校验 `next_round.total_amount == current_round.total_amount`（不可修改）。
执行个人可用积分扣除。
创建下一轮礼包。
写入积分流水。
发送群消息。
7.4 取消与超时

用户可以拒绝创建，或超过 10 分钟确认有效期未确认：

不扣除积分。
不创建新礼包。
不影响上一轮结果。
保留用户的最佳领取者记录。
7.5 创建失败

如果下一轮创建失败，或扣分后 Telegram 发布失败：

首次发布失败后最多重试 `3` 次，重试间隔为 `2 秒、5 秒、10 秒`。
超过重试次数后取消发布。
全额幂等退回最佳领取者个人可用积分账户。
保存失败记录。

不得重复扣分或退款。

8. 超时处理

默认有效期：10 分钟（600 秒）；群组配置允许范围：1 至 1440 分钟。

超时后：

将本轮状态变为 EXPIRED，随后进入 ROLLBACK 并最终完成 REFUNDED。
停止新的领取。
不产生最终最佳领取者。
不创建下一轮礼包（`next_round_status` 保持 `NOT_AVAILABLE`）。
将用户已领取的冻结积分退回各领取用户本人 `available_balance`（`CLAIM_REFUND` / `claim_status = REFUNDED`）。
将未领取积分统一退回该轮次对应的工作人员礼包资金账户（写入 `staff_fund_records`，记录 `ROUND_UNCLAIMED_RETURN`）。
写入轮次结束记录。

超时退款必须支持重复执行保护。

工作人员不能获得用户已经领取的冻结积分。

9. 独立计时

每轮礼包使用独立 expires_at。

新轮次不得修改旧轮次 expires_at。

定时任务必须使用轮次 ID 和当前状态验证。

如果轮次已经处于 BEST_LOCKED、SUCCESS、REFUNDED 或 COMPLETED，旧的超时任务不得再次结算。

10. 状态机

本轮状态（`round_status`）与下一轮申请状态（`next_round_status`）必须独立维护，禁止混用。原旧版单一锁定状态名统一替换为 `BEST_LOCKED`；原混合在主状态中的下一轮选项、确认、拒绝、已创建状态不再作为轮次主状态。所有状态转换必须具备幂等保护。

10.1 轮次主状态 `round_status`（8 个状态）

text
PENDING
   |
   v
ACTIVE
   |
   +---------------------+
   |                     |
   v                     v
BEST_LOCKED           EXPIRED
   |                     |
   v                     v
SUCCESS               ROLLBACK
   |                     |
   v                     v
COMPLETED             REFUNDED

状态说明：

`PENDING`：轮次已创建，等待发布激活。
`ACTIVE`：进行中，允许符合条件的用户领取。
`BEST_LOCKED`：已锁定最佳领取者并停止原礼包领取，等待完成解冻与未领取余额退回。
`SUCCESS`：已完成解冻与原路退款结算（若无下一轮邀请或已完成后续处理，则流转至 `COMPLETED`）。
`EXPIRED`：已到期未锁定，停止新的领取。
`ROLLBACK`：超时回滚处理中（退回用户冻结积分与原出资账户未领取余额）。
`REFUNDED`：超时回滚退款全部完成（终态）。
`COMPLETED`：成功分支全流程完结（当 `next_round_status` 进入 `CREATED` / `DECLINED` / `FAILED` 或不提供下一轮时进入终态）。

10.2 独立下一轮申请状态 `next_round_status`（6 个状态）

text
NOT_AVAILABLE
   |
   v
OFFERED
   |
   +---- CONFIRMED
   |        |
   |        +---- CREATED
   |        |
   |        +---- FAILED
   |
   +---- DECLINED

状态说明：

`NOT_AVAILABLE`：默认值，尚不可发起或未发起下一轮邀请（包括超时结束的轮次）。
`OFFERED`：`round_status = SUCCESS` 后已向最佳领取者发送下一轮自愿创建邀请。
`CONFIRMED`：最佳领取者已主动确认创建下一轮。
`DECLINED`：最佳领取者拒绝或放弃创建下一轮。
`CREATED`：下一轮独立礼包已成功创建并关联 `next_round_id`。
`FAILED`：下一轮创建或发布最终失败（已全额幂等退回最佳领取者积分）。

当 `next_round_status` 进入终态（`CREATED`、`DECLINED`、`FAILED`）时，原轮次主状态 `round_status` 转为 `COMPLETED` 并写入 `ROUND_COMPLETED` 事件。

11. 账务规则

每次账务操作必须包含：

唯一业务编号。
用户账户。
资金来源。
资金去向。
变动金额。
操作前余额。
操作后余额。
关联轮次。
业务状态。

成功结束：

用户冻结积分解冻至各领取用户本人 `available_balance`。
未领取余额统一退回该轮次对应的工作人员礼包资金账户（写入 `staff_fund_records`，记录 `ROUND_UNCLAIMED_RETURN`）。

超时结束：

用户已领取的冻结积分退回领取用户本人 `available_balance`（`CLAIM_REFUND` / `claim_status = REFUNDED`）。
未领取余额统一退回该轮次对应的工作人员礼包资金账户（写入 `staff_fund_records`，记录 `ROUND_UNCLAIMED_RETURN`）。

下一轮：

最佳领取者主动确认（确认有效期 10 分钟；私聊失败降级群内按钮）。
从其个人可用积分扣除（固定等于上一轮礼包总额，不可修改）。
新礼包独立创建。
12. 并发规则

必须防止：

同一用户重复领取。
多人同时领取最后一份。
多个请求同时锁定最佳领取者。
锁定与领取同时发生。
超时与成功结算同时发生。
下一轮重复创建。
同一笔积分重复解冻。
同一笔积分重复退款。

所有状态转换必须检查当前状态。

13. 事件记录

事件表（`gift_round_events`）采用追加记录方式，禁止删除历史事件；所有事件必须关联 `round_id`，账务事件必须支持关联积分流水（`point_transaction_id` / `staff_fund_record_id`）。

统一事件枚举（共 18 个，与 DATABASE.md 及代码枚举保持逐字一致）：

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
14. 验收要求
领取时在数据库事务内锁账户完成双重参与资格校验（`participation_balance_threshold > 0` 时严格大于，为 `0` 时豁免；且 `user.available_balance >= current_round.total_amount`，允许等于，不计冻结积分或本次临时冻结余额）。
随机拆包最小单份金额为 `0.01` 积分；普通用户必须整数，管理员和工作人员允许两位小数。
最高领取积分判定正确。
同分优先时间较早者。
候选人与最终结果分开。
所有份额领完自动锁定；仅创建者及拥有 `ROUND_MANAGE` 权限的管理员可提前锁定；0 人领取禁止提前锁定。
锁定后立即停止领取。
成功结束后冻结积分解冻至用户本人 `available_balance`。
礼包轮次未领取余额统一退回工作人员礼包资金账户。
下一轮金额固定等于上一轮礼包总额且最佳领取者不能修改。
下一轮需要本人主动确认（确认有效期 10 分钟；私聊失败降级群内按钮且仅限 `best_user_id` 点击）。
下一轮从个人可用积分扣除，首次发布失败最多重试 3 次（`2s、5s、10s`），失败全额退款。
超时已领取冻结积分退回领取用户本人 `available_balance`（严禁转入工作人员账户）。
超时不产生最佳领取者。
超时不创建下一轮。
每轮独立计时（默认 10 分钟，允许范围 1 至 1440 分钟）。
重复任务不会重复结算。
所有资金变动可追溯。
