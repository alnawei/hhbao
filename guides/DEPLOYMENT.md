# TG Hongbao 2.0 — 部署与运维说明（v1.0.0）

## 1. 环境要求

- Docker 与 Docker Compose v2
- Python 3.12+（仅本地开发/测试/脚本执行需要）
- PostgreSQL 16+（强制 `UTC`）
- Redis 7+
- 生产 Webhook 模式需具备有效 HTTPS 域名与反向代理（如 Nginx / Caddy / Cloudflare）

---

## 2. 环境变量配置

复制模板并填写真实密钥（**严禁将 `.env` 提交至 Git**）：

```bash
cp .env.example .env
python3 -c "from cryptography.fernet import Fernet; print('TOKEN_ENCRYPTION_KEY=' + Fernet.generate_key().decode())"
python3 -c "import secrets; print('API_SECRET_KEY=' + secrets.token_urlsafe(32))"
```

生产环境（`APP_ENV=production`）启动时 [`Settings.validate_production_guards`](../app/config.py#L59-L86) 会强制校验：
1. `API_SECRET_KEY` 非空、不含 `CHANGE_ME` 且长度 `>= 16`；
2. `TOKEN_ENCRYPTION_KEY` 为合法 Fernet 密钥且不含 `CHANGE_ME`；
3. 当 `BOT_RUN_MODE=webhook` 时，`WEBHOOK_BASE_URL` 必须以 `https://` 开头；
4. `DEFAULT_TIMEZONE` 必须为 `UTC`。

建议生产配置：
- `APP_ENV=production`
- `BOT_RUN_MODE=webhook`（并配置 `WEBHOOK_BASE_URL=https://your-domain.com`）
- `BOT_AUTOSTART=true`（容器重启后自动从数据库解密并恢复运行所有 `ACTIVE` Bot）
- `TASK_WORKER_ENABLED=true`（启用定时发布、失败重试、轮次到期与崩溃恢复调度）
- `LOG_FORMAT=json`、`LOG_LEVEL=INFO`

---

## 3. Docker Compose 部署步骤

1. **启动基础设施**：
   ```bash
   docker compose up -d --wait postgres redis
   ```
2. **执行数据库迁移**（使用内置 `migrate` profile）：
   ```bash
   docker compose --profile migrate run --rm migrate
   ```
3. **启动应用容器并检查健康状态**：
   ```bash
   docker compose up -d --build --wait app
   docker compose ps
   ```
4. **初始化首位超级管理员**（幂等，可重复执行）：
   ```bash
   docker compose exec app python -m scripts.bootstrap_admin \
     --telegram-user-id 123456789 \
     --first-name "系统管理员" \
     --username "admin_handle" \
     --role SUPER_ADMIN
   ```
   如需不自动授予 `POINT_GRANT`/`POINT_DEDUCT`，可加 `--no-point-permissions`。

5. **上线冒烟检查**：
   ```bash
   python3 scripts/smoke_check.py --base-url http://localhost:8000 --expected-version 1.0.0
   # 如同时校验对账一致性：
   python3 scripts/smoke_check.py \
     --base-url http://localhost:8000 \
     --expected-version 1.0.0 \
     --api-key "$API_SECRET_KEY" \
     --operator-id 1
   ```

---

## 4. Webhook HTTPS 反向代理参考（Nginx）

仅需将 `/webhooks/telegram/` 与必要的内部管理路由（建议管理路由限制内网/VPN IP）转发至应用 `8000` 端口：

```nginx
server {
    listen 443 ssl http2;
    server_name bot.example.com;

    ssl_certificate     /etc/letsencrypt/live/bot.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/bot.example.com/privkey.pem;

    location /webhooks/telegram/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location = /health {
        proxy_pass http://127.0.0.1:8000/health;
    }
}
```

---

## 5. 备份与灾难恢复

> 备份文件默认保存至 `./backups/`，已加入 `.gitignore` 与 `.dockerignore`，切勿提交至代码仓库。

### 5.1 创建备份
```bash
# docker 模式（默认容器名 hhbao-postgres）
scripts/backup_db.sh --mode docker --output-dir ./backups --retention-days 14
```
脚本自动完成：
1. `pg_dump --format=custom --no-owner --no-privileges` 导出 `.dump`；
2. `pg_restore --list` 校验归档完整性；
3. 生成 `.dump.sha256` 校验文件；
4. （可选）按 `--retention-days` 清理过期备份。

### 5.2 恢复到演练库验证（零破坏）
```bash
scripts/restore_db.sh \
  --mode docker \
  --dump-file ./backups/hhbao_20261227T040000Z.dump \
  --target-db hhbao_restore_drill \
  --create-db \
  --verify-checksum
```

### 5.3 生产库灾难恢复
1. 先停止应用容器避免写入：`docker compose stop app`
2. 使用 `--drop-existing --verify-checksum --yes` 执行恢复（默认目标库须显式带 `--yes` 防误删）：
   ```bash
   scripts/restore_db.sh \
     --mode docker \
     --dump-file ./backups/<your_backup>.dump \
     --target-db hhbao \
     --drop-existing \
     --verify-checksum \
     --yes
   ```
3. 脚本自动核验 `alembic_version` 非空且 `public` 表数量 `>= 28`；
4. 启动应用并执行冒烟与账本对账检查：
   ```bash
   docker compose up -d --wait app
   python3 scripts/smoke_check.py --base-url http://localhost:8000 --api-key "$API_SECRET_KEY" --operator-id 1
   ```

---

## 6. 进程重启与定时任务崩溃恢复

- 开启 `TASK_WORKER_ENABLED=true` 后，[`PacketTaskRunner`](../app/tasks/packet_tasks.py) 在启动时与周期内自动调用 [`TaskRecoveryService.run_recovery_sweep`](../app/services/task_recovery_service.py)：
  - 回收租约超时（默认 120 秒）的 `RUNNING` 任务；
  - 续执行卡在 `PUBLISHING`/`PENDING_PUBLISH` 的红包、超时未结算的非轮次红包；
  - 推进滞留 `BEST_LOCKED`、`EXPIRED`、`ROLLBACK` 及超期 `ACTIVE`/`OFFERED` 礼包轮次。
- 如需立即人工触发，可调用 `POST /api/v1/admin/tasks/recover` 或在管理 Bot **系统设置 -> 立即执行任务恢复** 操作。

---

## 7. 发布前合规与安全检查清单

- [ ] `git diff a63132d -- docs/` 为空（未篡改 7 份冻结规范）
- [ ] `alembic check` 输出 `No new upgrade operations detected.`
- [ ] 全量 `.venv/bin/pytest -v` 全部通过（含 `unit` / `integration` / `concurrency` / `acceptance`）
- [ ] `scripts/smoke_check.py` 通过且 `openapi.json` 版本与预期一致
- [ ] 已执行一次真实 PostgreSQL 备份与隔离恢复演练
- [ ] `.env`、`backups/`、`*.dump` 未进入 Git 跟踪
- [ ] `EXCLUDED_FEATURES.md` 排除功能零引入；`app/` 目录零 `float()` 计算积分
