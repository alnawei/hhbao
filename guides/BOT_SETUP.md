# TG Hongbao 2.0 — Bot 配置说明（v1.0.0）

## 1. 三类独立 Bot 角色架构

系统采用 **三类独立角色**（1 + 1 + N）并共享同一套 PostgreSQL 统一用户与积分账本：

| 角色 (`bot_type`) | 数量限制 | 职责 |
|---|---|---|
| 管理 Bot (`MANAGEMENT`) | 全局最多 1 个有效实例 | 管理员后台与工作人员受限菜单 |
| 用户服务 Bot (`USER_SERVICE`) | 全局最多 1 个有效实例 | 用户自助查询积分/流水/红包/轮次/资料，以及最佳领取者私聊确认下一轮 |
| 群互动 Bot (`GROUP_INTERACTION`) | 可动态扩展 N 个 | 群内发包、抢包、记录展示、规则说明、提前锁定与私聊失败时的群内确认兜底 |

> 绑定约束：**一个群组同一时间只能绑定 1 个有效群互动 Bot**；默认一个群互动 Bot 绑定 1 个群组。

---

## 2. `@BotFather` 创建与推荐配置

1. 私聊 `@BotFather` 发送 `/newbot`，依次创建管理 Bot、用户服务 Bot 及所需群互动 Bot。
2. 对 **群互动 Bot**：
   - `/setjoingroups` → `Enable`（允许被拉入群组）
   - `/setprivacy` → `Disable`（如需监听群消息指令）或保持按指令模式
   - 将 Bot 拉入目标群组并授予发送/编辑消息权限（如需管理群消息按需赋权）
3. 推荐通过 `/setcommands` 配置命令菜单：
   - **管理 Bot**：`start` - 打开管理/工作人员菜单、`menu` - 打开主菜单
   - **用户服务 Bot**：`start` - 打开个人中心、`menu` - 查看积分与记录
   - **群互动 Bot**：`start` - 欢迎与菜单、`menu` - 群红包菜单、`send` - 发起红包

> 注意：不要把 Bot Token 写入代码、日志或 Git；注册时通过管理 Bot 或 `/api/v1/bots` 传入，系统使用 `TOKEN_ENCRYPTION_KEY`（Fernet）加密保存。

---

## 3. 注册与启动 Bot

### 方式 A：通过管理 Bot（推荐）
1. 超级管理员打开管理 Bot 发送 `/start` → **🤖 Bot 管理** → **➕ 添加群互动 Bot**；
2. 粘贴 `@BotFather` 签发的 Token；
3. 系统在线校验 Token 并展示预览后，点击 **✅ 确认添加** 即可加密入库并动态启动。

### 方式 B：通过 REST API（含首个管理 Bot/用户服务 Bot）
```bash
curl -X POST http://localhost:8000/api/v1/bots \
  -H "X-API-Key: ${API_SECRET_KEY}" \
  -H "X-Operator-User-Id: 1" \
  -H "Content-Type: application/json" \
  -d '{
    "bot_type": "MANAGEMENT",
    "token": "<BOT_TOKEN_FROM_BOTFATHER>",
    "auto_start": true
  }'
```

---

## 4. Polling 与 Webhook 运行模式

- **Polling（`BOT_RUN_MODE=polling`）**：适合本地开发或无公网 HTTPS 的单节点环境，容器自动拉取更新；勿对同一 Token 启动多副本以免冲突。
- **Webhook（`BOT_RUN_MODE=webhook`，生产推荐）**：
  - 需配置 `WEBHOOK_BASE_URL=https://your-domain.com`（`APP_ENV=production` 强制校验 `https://`）；
  - 注册/启动时，[`BotManager`](../app/bots/manager.py) 自动为每个 Bot 生成独立 `webhook_secret` 并调用 Telegram `setWebhook` 指向 `https://your-domain.com/webhooks/telegram/{bot_id}`；
  - 请求头 `X-Telegram-Bot-Api-Secret-Token` 使用常量时间比对，校验失败直接拒绝。

---

## 5. 群组绑定、功能开关与权限

1. 在目标群组获取群 `telegram_chat_id`（通常为 `-100...`）；
2. 通过 `POST /api/v1/groups` 创建群组并指定 `interaction_bot_id`（或调用 `/bind-bot`）；
3. 通过 `PATCH /api/v1/groups/{group_id}/config` 或管理 Bot 设置业务参数（金额范围、份数、有效期 `1–1440` 分钟、默认 `10` 分钟、`participation_balance_threshold`、`enable_normal_packet`、`enable_welfare_packet`、`enable_gift_round`）；
4. 通过 `PUT /api/v1/groups/{group_id}/permissions` 显式授权角色/个人权限（未配置一律默认拒绝）。

---

## 6. 交互入口、脱敏展示与邀请深链接

- **群内核心交互**：`/start`、`/menu`、`/send`、抢包按钮 `grp:pkt:claim:<id>`、进度刷新、提前锁定 `rnd:lock:<id>` 及下一轮群内兜底确认/放弃按钮 `rnd:next:confirm:<id>` / `rnd:next:decline:<id>`（仅限 `best_user_id` 本人点击）。
- **私聊确认降级**：最佳领取者产生后优先通过 **用户服务 Bot** 发送私聊确认通知（有效期 10 分钟）；若用户未曾启动私聊导致发送失败，自动降级为群内按钮确认。
- **统一公开展示**：全平台统一调用 `UserDisplayService` 输出 **脱敏 Telegram ID（保留末 1 位）+ 领取时 `first_name_snapshot`**（不依赖 `@username`，姓名为空时回退为 `Telegram用户`）。
- **专属邀请深链接**：格式为 `https://t.me/<bot_username>?start=inv_<code>`，首次点击访问永久锁定归属关系。

---

## 7. 常见问题排查

- **Token 校验失败（400）**：确认 Token 无多余空格或未在 `@BotFather` 被 revoke。
- **Webhook 无响应**：检查 `WEBHOOK_BASE_URL` 是否为有效 HTTPS、反向代理是否透传 `X-Telegram-Bot-Api-Secret-Token`、以及 `GET /api/v1/bots/{id}/runtime` 是否为 `RUNNING`。
- **容器重启后 Bot 未自动拉起**：确认 `.env` 中 `BOT_AUTOSTART=true`。
- **加密密钥丢失**：`TOKEN_ENCRYPTION_KEY` 务必随运维密钥库安全备份；更换密钥后需重新录入 Bot Token。
