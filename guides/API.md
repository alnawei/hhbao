# TG Hongbao 2.0 — API 文档（v1.0.0）

服务运行后可直接访问交互式接口文档：
- Swagger UI：`http://<host>:8000/docs`
- ReDoc：`http://<host>:8000/redoc`
- OpenAPI Schema：`http://<host>:8000/openapi.json`（当前版本 `1.0.0`，共 **75** 条路由 / **88** 个操作）

---

## 1. 认证与通用请求头

除 `/health`、`/ready` 及 Telegram Webhook 回调入口外，所有 `/api/v1/*` 接口均强制校验 `X-API-Key`（常量时间比较）。

| 请求头 | 说明 | 适用接口 |
|---|---|---|
| `X-API-Key` | 内部管理 API 密钥（与环境变量 `API_SECRET_KEY` 一致） | 所有 `/api/v1/*` |
| `X-Operator-User-Id` | 平台内部 `users.id`，且必须对应有效的 `admin_users` 记录 | 管理员写操作与运营查询（如积分发放/扣除、统计、审计、配置、手动过期） |
| `X-Telegram-User-Id` | Telegram 数字用户 ID（正整数） | 自助查询 `/api/v1/users/me*`、领取红包、确认/放弃下一轮等 |
| `X-Idempotency-Key` | 业务幂等键（1–100 字符） | 积分发放/扣除、工作人员资金划拨/回收、创建红包、领取红包、确认下一轮 |
| `X-Telegram-Bot-Api-Secret-Token` | 单 Bot 独立 Webhook 密钥 | `POST /webhooks/telegram/{bot_id}` |

> 说明：部分支持管理员与普通用户/工作人员双身份的接口（如 `POST /api/v1/packets`、`POST /api/v1/packets/{id}/cancel`、`POST /api/v1/rounds/{id}/lock`、`/api/v1/staff*` 查询、`/api/v1/invitations*` 查询）通过 `resolve_actor_user_id` 解析操作者，优先验证 `X-Operator-User-Id`，否则按 `X-Telegram-User-Id` 解析。

---

## 2. 统一错误响应格式

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Invalid Telegram Bot token",
    "details": {}
  }
}
```

常见错误码：`VALIDATION_ERROR`（400）、`INSUFFICIENT_BALANCE`（400）、`AUTHENTICATION_ERROR`（401）、`PERMISSION_DENIED`（403）、`ACCOUNT_FROZEN`（403）、`NOT_FOUND`（404）、`CONFLICT`（409）、`IDEMPOTENCY_CONFLICT`（409）、`INVALID_STATE_TRANSITION`（409）、`CONFIGURATION_ERROR`（500）、`INTERNAL_SERVER_ERROR`（500）。

---

## 3. 接口清单（按领域分组）

### 3.1 系统探针与 Webhook
| 方法 | 路径 | 认证 | 说明 |
|---|---|---|---|
| `GET` | `/health` | 无 | 存活探针 |
| `GET` | `/ready` | 无 | 就绪探针（检查 PostgreSQL、Redis 与 Bot 运行快照） |
| `POST` | `/webhooks/telegram/{bot_id}` | `X-Telegram-Bot-Api-Secret-Token` | 单 Bot Telegram Webhook 回调入口 |

### 3.2 Bot 管理（`/api/v1/bots`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/bots` | 列出 Bot（支持 `bot_type`、`status` 过滤） |
| `POST` | `/api/v1/bots` | 动态注册 Bot（Token Fernet 加密存储，支持 `auto_start`） |
| `GET` | `/api/v1/bots/{bot_id}` | 查询 Bot 详情（永不返回明文 Token） |
| `PATCH` | `/api/v1/bots/{bot_id}` | 更新 Bot 配置/备注 |
| `DELETE` | `/api/v1/bots/{bot_id}` | 安全停用 Bot（软停用） |
| `POST` | `/api/v1/bots/{bot_id}/start` | 启动指定 Bot 运行实例 |
| `POST` | `/api/v1/bots/{bot_id}/stop` | 停止指定 Bot 运行实例 |
| `GET` | `/api/v1/bots/{bot_id}/runtime` | 获取运行状态与心跳快照 |

### 3.3 群组与权限（`/api/v1/groups`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/groups` | 列出群组 |
| `POST` | `/api/v1/groups` | 创建群组（可选绑定群互动 Bot） |
| `GET` | `/api/v1/groups/{group_id}` | 查询群组详情 |
| `POST` | `/api/v1/groups/{group_id}/bind-bot` | 1:1 绑定有效群互动 Bot |
| `POST` | `/api/v1/groups/{group_id}/unbind-bot` | 解绑群互动 Bot |
| `GET` | `/api/v1/groups/{group_id}/config` | 获取群组业务配置与开关（`group_bot_configs`，不含权限字段） |
| `PATCH` | `/api/v1/groups/{group_id}/config` | 修改群组业务配置（递增 `config_version` 并写审计） |
| `GET` | `/api/v1/groups/{group_id}/permissions` | 查看群组唯一权限源（需 `X-Operator-User-Id`） |
| `PUT` | `/api/v1/groups/{group_id}/permissions` | 设置角色或个人权限覆盖（`DENY` 优先，默认拒绝） |

### 3.4 用户与自助中心（`/api/v1/users`）
| 方法 | 路径 | 认证 | 说明 |
|---|---|---|---|
| `GET` | `/api/v1/users/me` | `X-Telegram-User-Id` | 个人资料（冻结用户可读） |
| `GET` | `/api/v1/users/me/points` | `X-Telegram-User-Id` | 个人积分账户汇总 |
| `GET` | `/api/v1/users/me/transactions` | `X-Telegram-User-Id` | 个人流水（支持 `ALL/INCOME/EXPENSE/FREEZE/RELEASE/REFUND`） |
| `GET` | `/api/v1/users/me/packets` | `X-Telegram-User-Id` | 个人红包记录 |
| `GET` | `/api/v1/users/me/rounds` | `X-Telegram-User-Id` | 个人礼包轮次记录 |
| `POST` | `/api/v1/users/identify` | `X-API-Key` | 跨 Bot 统一身份识别/创建 |
| `GET` | `/api/v1/users` | `X-Operator-User-Id` | 搜索/分页查询用户 |
| `GET` | `/api/v1/users/stats` | `X-Operator-User-Id` | 用户汇总统计 |
| `GET` | `/api/v1/users/{user_id}` | `X-Operator-User-Id` | 查看用户详情 |
| `POST` | `/api/v1/users/{user_id}/freeze` | `X-Operator-User-Id` | 冻结用户账户 |
| `POST` | `/api/v1/users/{user_id}/unfreeze` | `X-Operator-User-Id` | 解除用户冻结 |

### 3.5 积分账本与管理员权限（`/api/v1/points`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/v1/points/grant` | 管理员发放积分（需 `POINT_GRANT` + 幂等键，记录 `ADMIN_GRANT` 与审计） |
| `POST` | `/api/v1/points/deduct` | 管理员扣除积分（需 `POINT_DEDUCT` + 幂等键，仅扣可用余额，原因必填，记录负向 `ADMIN_DEDUCT` 与关联 `transaction_id` 审计） |
| `GET` | `/api/v1/points/users/{user_id}` | 查询用户积分账户 |
| `GET` | `/api/v1/points/users/{user_id}/transactions` | 查询用户积分流水 |
| `GET` | `/api/v1/points/admin-permissions` | 查询管理员权限规则 |
| `PUT` | `/api/v1/points/admin-permissions` | 配置 `POINT_GRANT` / `POINT_DEDUCT` 权限 |

### 3.6 红包（`/api/v1/packets`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/v1/packets` | 创建普通/福利/定时红包（执行 9 步检查顺序与幂等键） |
| `GET` | `/api/v1/packets` | 分页查询红包 |
| `GET` | `/api/v1/packets/{packet_id}` | 红包详情与配置快照 |
| `POST` | `/api/v1/packets/{packet_id}/claims` | 领取红包（需 `X-Telegram-User-Id` + 幂等键，禁止重复领取） |
| `GET` | `/api/v1/packets/{packet_id}/claims` | 公开脱敏领取记录（脱敏 ID + `first_name_snapshot`） |
| `POST` | `/api/v1/packets/{packet_id}/cancel` | 取消待发布定时红包并全额解冻退回 |
| `POST` | `/api/v1/packets/{packet_id}/publish` | 管理员手动触发发布 |
| `POST` | `/api/v1/packets/{packet_id}/expire` | 管理员触发过期结算退款 |

### 3.7 礼包轮次（`/api/v1/rounds`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/rounds` | 分页查询礼包轮次（独立过滤 `round_status` / `next_round_status`） |
| `GET` | `/api/v1/rounds/{round_id}` | 轮次详情 |
| `GET` | `/api/v1/rounds/{round_id}/best-candidate` | 当前最佳候选或已锁定最佳领取者（脱敏展示） |
| `GET` | `/api/v1/rounds/{round_id}/events` | 追加式轮次事件流水（18 类统一事件） |
| `POST` | `/api/v1/rounds/{round_id}/lock` | 提前锁定最佳领取者（仅创建者或 `ROUND_MANAGE`；0 人禁止锁定） |
| `POST` | `/api/v1/rounds/{round_id}/next-round/confirm` | 最佳领取者本人确认创建下一轮（金额固定等于上一轮总额） |
| `POST` | `/api/v1/rounds/{round_id}/next-round/decline` | 最佳领取者放弃下一轮 |
| `POST` | `/api/v1/rounds/{round_id}/expire` | **管理员**触发到期回滚结算（需 `X-Operator-User-Id`，Phase 8 安全加固） |

### 3.8 工作人员与邀请系统（`/api/v1/staff`、`/api/v1/invitations`）
| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` / `PUT` | `/api/v1/staff/settings/max-assistants` | 查询/修改单 Bot 最大协助人数上限（默认 5） |
| `GET` / `POST` | `/api/v1/staff` | 列表/新增工作人员 |
| `GET` | `/api/v1/staff/{staff_id}` | 工作人员详情（受数据隔离保护） |
| `PATCH` | `/api/v1/staff/{staff_id}/status` | 启用/停用工作人员 |
| `POST` | `/api/v1/staff/assignments` | 分配 `PRIMARY`（限 1 名）或 `ASSISTANT` |
| `DELETE` | `/api/v1/staff/assignments/{assignment_id}` | 移除分配 |
| `GET` | `/api/v1/staff/bots/{bot_id}/overview` | Bot 负责人与协助人员概览 |
| `GET` | `/api/v1/staff/{staff_id}/fund-account` | 工作人员独立礼包资金账户 |
| `POST` | `/api/v1/staff/{staff_id}/fund-account/allocate` | 划拨资金（幂等） |
| `POST` | `/api/v1/staff/{staff_id}/fund-account/reclaim` | 回收可用资金（幂等） |
| `GET` | `/api/v1/staff/{staff_id}/fund-account/records` | 资金账户流水 |
| `GET` | `/api/v1/staff/{staff_id}/statistics` | 工作人员绩效统计 |
| `GET` / `POST` | `/api/v1/staff/reward-reviews` | 奖励人工审核列表/创建（无自动打款） |
| `POST` | `/api/v1/staff/reward-reviews/{review_id}/decide` | 管理员审批通过/驳回 |
| `GET` / `POST` | `/api/v1/invitations` | 列表/获取或创建专属邀请链接 |
| `POST` | `/api/v1/invitations/visits` | 记录深链接访问并执行首次归属永久锁定 |
| `GET` | `/api/v1/invitations/attributions` | 归属记录（支持按群/员工隔离） |
| `GET` | `/api/v1/invitations/statistics` | 访问与有效新增分离统计 |
| `POST` | `/api/v1/invitations/{link_id}/deactivate` | 停用邀请链接 |

### 3.9 管理运营、审计、恢复与告警（`/api/v1`）
全部要求 `X-API-Key` + 有效管理员 `X-Operator-User-Id`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/statistics/overview` | 平台总览（分离互动活跃与服务活跃，含群组明细） |
| `GET` | `/api/v1/statistics/welfare` | 福利红包专项统计 |
| `GET` | `/api/v1/statistics/reconciliation` | 全链路账本一致性对账 |
| `GET` | `/api/v1/audit-logs` | 审计日志分页过滤 |
| `GET` | `/api/v1/audit-logs/{log_id}` | 审计日志详情 |
| `GET` | `/api/v1/admin/settings` | 系统配置列表 |
| `PUT` | `/api/v1/admin/settings/{setting_key}` | 更新系统配置（写 `SYSTEM_SETTING_UPDATE` 审计） |
| `GET` | `/api/v1/admin/tasks` | 查询定时任务队列 |
| `POST` | `/api/v1/admin/tasks/recover` | 手动触发崩溃恢复扫描（写 `TASK_RECOVERY_RUN` 审计） |
| `POST` | `/api/v1/admin/tasks/{task_id}/retry` | 手动重试 `FAILED` 任务（写 `TASK_RETRY` 审计） |
| `GET` | `/api/v1/admin/alerts` | 实时异常告警汇总（7 类告警码） |
| `POST` | `/api/v1/admin/alerts/notify` | 推送告警给管理员（Redis 去重） |

---

## 4. 核心调用示例

```bash
# 健康与就绪检查
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/ready

# 管理员发放积分（带幂等键）
curl -X POST http://localhost:8000/api/v1/points/grant \
  -H "X-API-Key: ${API_SECRET_KEY}" \
  -H "X-Operator-User-Id: 1" \
  -H "X-Idempotency-Key: grant-20261227-001" \
  -H "Content-Type: application/json" \
  -d '{"user_id": 2, "amount": "100.00", "reason": "测试发放"}'

# 触发全局账本对账
curl -fsS http://localhost:8000/api/v1/statistics/reconciliation \
  -H "X-API-Key: ${API_SECRET_KEY}" \
  -H "X-Operator-User-Id: 1"
```
