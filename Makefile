# Flask Server 常用命令
# 用法：make <target>（Windows 可用 Git Bash / WSL；纯 Windows 环境请用 scripts/dev.ps1）

.PHONY: install dev prod test lint typecheck audit migrate upgrade init scaffold verify smoke-gunicorn e2e worker scheduler package-armv7 package-aarch64 help monitor-up monitor-down backup restore gen-secret

install:            ## 安装依赖（运行时 + 开发）
	pip install -r requirements.txt -r requirements-dev.txt

dev:                ## 启动开发服务器（http://127.0.0.1:5000/docs）
	python server.py

prod:               ## 启动生产服务器（waitress）
	python wsgi.py

test:               ## 运行测试（含覆盖率门槛）
	pytest tests/ --cov=flask_server --cov=wsgi --cov-report=term

lint:               ## 代码风格检查（ruff）
	ruff check flask_server/ tests/ examples/ scripts/ _e2e/ server.py wsgi.py wsgi_gunicorn.py

typecheck:          ## 静态类型检查（mypy，只覆盖 flask_server/）
	mypy

audit:              ## 依赖安全审计（pip-audit）
	pip-audit -r requirements.txt

migrate:            ## 生成数据库迁移脚本（需配置 SQLALCHEMY_URI）：make migrate m="create users table"
	FLASK_APP=flask_server.wsgi:app flask db migrate -m "$(m)"

upgrade:            ## 执行数据库迁移
	FLASK_APP=flask_server.wsgi:app flask db upgrade

init:               ## 初始化迁移目录（首次）
	FLASK_APP=flask_server.wsgi:app flask db init

scaffold:           ## 生成新项目脚手架：make scaffold p=my_project author="Your Name"
	python scripts/scaffold.py $(p) --author "$(author)"

verify:             ## 真实环境自检（MySQL/Redis 全链路，配置 .env 后执行）
	python scripts/verify_real_env.py

smoke-gunicorn:     ## gunicorn 多 worker 冒烟（Linux/WSL；校验协议服务器不被重复绑定）
	python scripts/smoke_gunicorn.py

e2e:                ## 真实环境端到端（仅手动运行；需 MySQL/Redis/Docker，见 _e2e/README.md）
	@echo "==> _e2e 前置检查（仅手动运行，未纳入 CI）"
	@echo "    依赖: pip install -r requirements-e2e.txt"
	@echo "    配置: 项目根 .env 里 SQLALCHEMY_URI(mysql) + REDIS_URL；e2e_misc 还需要 docker"
	@echo "    说明: _e2e/README.md（退出码 0=通过 1=用例失败 2=环境没配好）"
	python _e2e/probe_logging.py
	python _e2e/e2e_protocols.py
	python _e2e/e2e_misc.py
	python _e2e/e2e_tasks.py
	python _e2e/e2e_http.py

worker:             ## 启动任务队列消费者（需先在 task/ 定义任务；多进程请配置 REDIS_URL）
	python scripts/worker.py --concurrency 4

scheduler:          ## 启动定时任务调度器（task/ 下用 @scheduled 声明计划；--list 查看）
	python scripts/scheduler.py

package-armv7:      ## 重新打包 armv7 部署包（联网机器上执行；需先备好 deployments/armv7/runtime/）
	python scripts/build_deploy_package.py --arch armv7

package-aarch64:    ## 重新打包 aarch64 部署包（联网机器上执行；需先备好 deployments/aarch64/runtime/）
	python scripts/build_deploy_package.py --arch aarch64

monitor-up:           ## 启动可观测性栈（prometheus+alertmanager+grafana，与应用同网络）
	docker compose --profile monitoring up -d

monitor-down:         ## 只停可观测性栈（不影响应用）
	docker compose stop prometheus alertmanager grafana

backup:               ## 备份数据库：make backup t=mysql|redis|all（详见 scripts/backup.py -h）
	python scripts/backup.py $(t)

restore:              ## 恢复数据库（破坏性！如 make restore t="mysql backups/xxx.sql.gz --yes"）
	python scripts/restore.py $(t)

gen-secret:           ## 生成强密钥 .env 片段（SECRET_KEY / 数据库与缓存口令）
	python scripts/gen_secrets.py

help:               ## 显示帮助
	@grep -E '^[a-zA-Z0-9_-]+:.*## ' Makefile | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'
