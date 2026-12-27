# TG Hongbao 2.0

娱乐积分红包互动系统（基于 Telegram Bot）。所有业务规则与架构约束以 `docs/` 目录下 7 份冻结文档为准。

## 当前进度

- **Phase 1：基础架构**（已完成基础目录、配置、日志、加密工具、FastAPI 健康检查、PostgreSQL 16 + Redis 7、全量 SQLAlchemy 2 基础模型及 Alembic 初始迁移）。

## 目录结构

```text
app/
├── main.py              # FastAPI 入口与 /health, /ready 探针
├── config.py            # 环境变量配置 (Pydantic v2)
├── bots/                # 三类独立 Bot 角色占位 (Phase 2+)
│   ├── management/
│   ├── user_service/
│   └── group_interaction/
├── core/                # 数据库、Redis、加密、权限常量、异常、日志
├── models/              # 全量 SQLAlchemy 2 模型与冻结枚举
├── schemas/             # Pydantic Schema (Phase 2+)
├── repositories/        # 数据访问层 (Phase 2+)
├── services/            # 领域服务层 (Phase 2+)
├── tasks/               # 异步/定时任务 (Phase 4+)
├── api/                 # REST API 路由 (Phase 2+)
└── utils/               # 通用工具
migrations/              # Alembic 异步迁移脚本
tests/                   # unit / integration / concurrency / acceptance
scripts/                 # 运维与初始化脚本
docs/                    # 7 份冻结正式文档
```

## 快速启动

1. 复制环境变量模板并生成加密密钥：

```bash
cp .env.example .env
# 使用以下脚本生成 TOKEN_ENCRYPTION_KEY 填入 .env
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

2. 启动 PostgreSQL 16 与 Redis 7：

```bash
docker compose up -d postgres redis
```

3. 安装 Python 依赖并执行数据库迁移：

```bash
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/alembic upgrade head
```

4. 启动应用容器并验证探针：

```bash
docker compose up -d --build app
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/ready
```

5. 运行自动化测试：

```bash
.venv/bin/pytest -v
```
