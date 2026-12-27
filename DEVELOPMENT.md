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
积分流水。
管理员积分发放。
用户冻结。
用户解冻。
冻结积分管理。

验收：

同一用户跨 Bot 使用同一账户。
支持两位小数。
余额不能为负数。
所有积分操作有流水。
重复请求不能重复扣分。
Phase 4：群组及红包系统

任务：

群组配置。
群组权限。
普通红包创建。
福利红包创建。
红包发布。
红包领取。
红包记录。
领取记录脱敏。
红包有效期。
发布失败退款。

验收：

群组独立设置金额范围。
默认有效期 10 分钟。
普通用户创建红包使用整数积分。
用户余额不足不能创建。
发布失败能够退款。
并发领取不会重复领取。
Phase 5：最佳领取者及礼包轮次

任务：

礼包轮次管理。
领取积分冻结。
最佳领取者候选计算。
最高领取积分判定。
同分处理。
最佳领取者锁定。
停止原礼包领取。
已领取积分解冻。
剩余积分退款。
下一轮礼包确认。
下一轮积分扣除。
超时退款。

验收：

最佳候选结果正确。
同分按规则处理。
锁定后无法继续领取。
成功后冻结积分正确解冻。
超时后用户积分正确退回。
下一轮需要本人确认。
下一轮不能重复创建。
每轮计时独立。
Phase 6：工作人员及邀请系统

任务：

工作人员管理。
负责人分配。
协助人员。
Bot 专属邀请链接。
邀请归属。
邀请统计。
工作人员绩效统计。

验收：

一个 Bot 只有一个主要负责人。
可以有多个协助人员。
每个人的邀请链接互相独立。
邀请首次归属永久锁定。
不同群组数据隔离。
Phase 7：管理功能及运营统计

任务：

用户管理后台。
Bot 管理后台。
群组配置后台。
福利红包。
定时发布。
统计报表。
操作审计。
异常告警。

验收：

管理员能管理所有 Bot。
工作人员只能管理授权范围。
群组配置修改有记录。
定时任务能够恢复。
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
红包测试
正常创建。
余额不足。
超出金额范围。
份数超限。
重复领取。
红包过期。
Telegram 发布失败。
礼包测试
最高积分判定。
同分判定。
提前锁定。
锁定后停止领取。
成功解冻。
超时退款。
下一轮自愿确认。
下一轮创建失败。
重复执行结算。
权限测试
普通用户不能访问管理菜单。
工作人员不能修改未授权群组。
协助人员权限受限。
冻结用户不能参与活动。
非授权 Bot 不能调用对应群组业务。
8. 开发交付要求

每个 Phase 必须提交：

已完成文件清单。
数据库变化。
功能实现说明。
测试结果。
未解决问题。
下一阶段计划。

不得以代码生成完成代替测试通过。
