# TG Hongbao 2.0 — 管理员与工作人员使用说明（v1.0.0）

本系统所有管理操作均通过 **管理 Bot（`MANAGEMENT`）** 或内部 REST API 完成。普通用户发送 `/start` 给管理 Bot 会被拒绝访问管理菜单；工作人员仅能访问受限菜单且数据严格按授权群组/Bot 隔离。

---

## 1. 角色与权限模型

| 角色 | 范围 | 关键权限 |
|---|---|---|
| 平台超级管理员 (`SUPER_ADMIN`) / 管理员 (`ADMIN`) | 全平台 Bot、群组、用户与运营功能 | 积分发放/扣除仍需显式配置 `POINT_GRANT` / `POINT_DEDUCT`（默认拒绝） |
| 工作人员 (`STAFF` / `ASSISTANT`) | 仅限被分配的群互动 Bot 与对应群组 | 访问管理 Bot 受限菜单；默认使用 `staff_fund_accounts` 创建普通礼包 |
| 群组业务权限源 (`group_permissions`) | 单群唯一权限数据源 | 8 项：`PACKET_CREATE`、`WELFARE_PACKET_CREATE`、`PACKET_CANCEL`、`PACKET_VIEW_RECORDS`、`GROUP_CONFIG_EDIT`、`STAFF_MANAGE`、`ROUND_MANAGE`、`STATISTICS_VIEW`；规则为 **默认拒绝 → 角色默认 → 个人覆盖 → `DENY` 优先** |

> `group_bot_configs` 仅存储金额、份数、有效期（`1–1440` 分钟，默认 `10` 分钟）、门槛与功能开关，**不决定用户发包权限**。

---

## 2. 管理员主菜单（Management Bot）

对应 [keyboards.py](../app/bots/management/keyboards.py#L14-L37) 主菜单入口：

1. **👥 用户管理**：搜索用户、用户列表、积分管理、冻结管理、用户统计。
   - 用户详情页支持：`发放积分`、`扣除积分`、`冻结账户`、`解除冻结`、`查看流水`、`查看红包记录`。
   - **手动发放 / 扣除规范**：
     - 金额最多两位小数且必须 `> 0`；
     - 扣除仅限可用积分（**严禁扣除冻结积分**、不允许负余额）；
     - 原因必填，且必须经过预览与 **二次确认** 才执行；
     - 成功后记录不可篡改积分流水（负向 `ADMIN_DEDUCT`）、关联 `transaction_id` 的审计日志并通知用户；失败零流水。
2. **🤖 Bot 管理**：查看/管理用户服务 Bot、群互动 Bot、➕ 添加群互动 Bot（输入 Token → 校验预览 → 确认加密保存并启动）、Bot 列表与运行状态。
3. **🏘 群组管理**：群组列表、绑定/解绑说明、群组详情、群组统计、修改业务配置（金额/份数/有效期/门槛及 `normal`/`welfare`/`gift_round` 开关）、权限管理。
4. **👨‍💼 工作人员管理**：工作人员列表、添加工作人员、负责人分配（每 Bot 仅 1 名 `PRIMARY`）、协助人员分配（默认最多 `5` 名，可在系统设置调整）、邀请链接、工作人员统计、资金划拨/回收与停用。
   - 工作人员礼包资金池独立于用户积分账户，**严禁接收用户冻结积分**。
   - 奖励审核为人工审批制，无自动打款逻辑。
5. **🧧 红包管理**：红包列表、详情、领取记录（脱敏展示）、取消待发布定时红包、异常红包排查、轮次列表与提前锁定（0 人领取禁止提前锁定）。
6. **🎁 福利活动**：立即创建福利红包、创建定时福利红包（预冻结资金）、福利统计。福利红包豁免群组参与门槛，领取后直接到账不冻结。
7. **📊 数据统计**：
   - 平台总览（严格分离互动活跃与服务活跃用户）
   - 群组维度统计
   - 福利统计
   - 全链路账本对账（核验 `PointAccount`/`PointTransaction`、`StaffFundAccount`/`StaffFundRecord`、`RedPacket`/`RedPacketClaim`、`GiftRound`）
   - 异常告警汇总
8. **⚙️ 系统设置**：调整 `max_assistants_per_bot`（整数 `0–50`）、查看定时任务列表、手动重试 `FAILED` 任务、立即触发崩溃恢复扫描。
9. **📝 操作日志**：分页查看追加式 `admin_audit_logs` 与变更前后快照详情。

---

## 3. 工作人员受限菜单

工作人员在管理 Bot 输入 `/start` 后仅可见 4 个授权入口：
- **💰 我的礼包资金**：查看本人礼包资金账户可用/冻结余额与流水；
- **🔗 我的邀请链接**：查看本人专属邀请链接及访问/有效新增统计；
- **📊 我的群组统计**：仅展示已分配群组的数据；
- **📝 我的奖励审核**：查看本人奖励人工审核状态。

---

## 4. 异常告警码与标准处理流程（SOP）

对应 [`AlertService.list_alerts`](../app/services/alert_service.py#L38-L190)：

| 告警码 | 级别 | 含义 | 处理建议 |
|---|---|---|---|
| `BOT_RUNTIME_ERROR` | `CRITICAL` | Bot 实例状态为 `ERROR` | 检查 Bot 管理状态、Token 有效性及 Webhook/网络连通性后重新启动 |
| `LEDGER_MISMATCH` | `CRITICAL` | 账本余额与流水链或汇总不一致 | **立即停止人工调账**，通过 `/api/v1/statistics/reconciliation` 定位目标账户与流水差异，保留现场并核查数据库事务日志 |
| `PACKET_PUBLISH_FAILED` | `WARNING` | 红包首次发布重试 3 次（`2s/5s/10s`）耗尽 | 检查目标群组权限、Bot 是否仍在群内以及是否已自动全额退款 |
| `TASK_FAILED` | `WARNING` | 定时任务标记为 `FAILED` | 查看 `last_error`，排除原因后在“系统设置”执行单任务重试或调用 `POST /api/v1/admin/tasks/{id}/retry` |
| `TASK_STALE_LEASE` | `WARNING` | `RUNNING` 任务超过租约时间（默认 120s） | 检查 Worker 是否失联/重启，点击“立即执行任务恢复”或调用 `POST /api/v1/admin/tasks/recover` |
| `ROUND_STRANDED` | `WARNING` | 礼包轮次滞留中间态或超期未结算 | 触发任务恢复扫描；确认是否已完成解冻/退款及 `next_round_status` 状态推进 |
| `NEXT_ROUND_FAILED` | `WARNING` | 下一轮创建或发布失败 | 核验最佳领取者原出资账户是否已全额幂等退款 |

---

## 5. 日常运营检查建议

- **每日**：在管理 Bot 查看“数据统计 → 异常告警”与“账本对账”，确保 `CRITICAL = 0` 且对账通过。
- **每周**：检查 `scripts/backup_db.sh` 生成的备份文件与 `.sha256` 是否落盘并留存异地副本。
- **发版/变更前**：务必在隔离库执行一次 `scripts/restore_db.sh` 演练与 `scripts/smoke_check.py`。
