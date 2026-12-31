SHELL := /bin/bash
# Select the installed CLI once per command. A failed operation must not run twice.
COMPOSE ?= $(shell if docker compose version >/dev/null 2>&1; then echo docker compose; else echo docker-compose; fi)
MADP_COMPOSE_ENV ?= $(if $(wildcard .env),.env,.env.example)
compose-config compose-up down: export MADP_COMPOSE_ENV := $(MADP_COMPOSE_ENV)
.PHONY: help install backend-install frontend-install dev test check test-backend test-frontend build compose-config compose-up down demo clean start macos-app sandbox-image test-model test-docker test-live test-compose

help: ## 列出所有命令
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

install: backend-install frontend-install ## 安装后端 venv 与前端依赖

backend-install: ## uv 同步后端依赖
	cd backend && uv sync

frontend-install: ## npm 安装前端依赖
	cd frontend && npm install

dev: ## 同时启动后端(8000)与前端(5173)
	./scripts/dev.sh

test: test-backend ## 运行后端回归测试

check: test-backend build test-frontend ## 后端回归、生产构建和 Chromium 验收

MADP_DOCKER_TMPDIR ?= $(CURDIR)/dist/live
ifeq ($(MADP_DOCKER_TEST),1)
test-backend: export TMPDIR := $(MADP_DOCKER_TMPDIR)
test-backend: docker-test-dir
endif

.PHONY: docker-test-dir
docker-test-dir:
	mkdir -p "$(MADP_DOCKER_TMPDIR)"

test-backend: ## 后端 pytest
	cd backend && uv run --frozen python -m pytest -v

test-model: ## 用当前终端显式提供的临时配置测试真实模型
	cd backend && MADP_REAL_MODEL_SMOKE=1 uv run --frozen python -m pytest -q -s tests/test_llm.py::test_mimo_smoke

test-live: ## 真实模型 + 本机 Docker 全流程验收（会调用模型）
	cd backend && uv run --frozen python ../scripts/live_delivery.py

.PHONY: test-dispatch-live verify-dispatch compare-dispatch dispatch-example test-dispatch-example
test-dispatch-live: ## 从空工作台开发冷链联运，验证货损、运力和并发调度（真实模型，单轮）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario dispatch

verify-dispatch: ## 重新部署冷链联运交付包并验收（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-dispatch-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_dispatch.py "$$RUN_DIR"

compare-dispatch: ## 对照冷链交付与增强示例的运力、费用与重放（指定 RUN_DIR）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-dispatch-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/compare_dispatch.py "$$RUN_DIR"

dispatch-example: ## 打包可独立运行的冷链联运示例（不调用模型）
	cd backend && uv run --frozen python ../scripts/delivery_example.py dispatch

test-dispatch-example: ## 在临时 Compose 项目中构建并验收冷链联运示例
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py dispatch --test

.PHONY: test-rail-live verify-rail compare-rail rail-example test-rail-example test-delivery-package test-rail-refresh
test-rail-refresh: ## 模拟联程页面旧请求晚到（RAIL_PAGE 指定可信的 index.html，默认使用内置示例）
	MADP_RAIL_PAGE="$$RAIL_PAGE" node --test frontend/e2e/rail-refresh.test.mjs

test-delivery-package: ## 从已验收的 Compose ZIP 重新构建并测试（指定 RUN_DIR，SCENARIO 默认 rail）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-rail-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py "$${SCENARIO:-rail}" --delivery "$$RUN_DIR"

rail-example: ## 打包可独立试用的城际联程示例（不调用模型）
	cd backend && uv run --frozen python ../scripts/delivery_example.py rail

test-rail-example: ## 在一次性 Compose 环境中验收城际联程 ZIP 和区间选座
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py rail --test

test-rail-live: ## 浏览器从零启动城际联程项目并核对改签、验票和退程（真实模型，单轮）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario rail

verify-rail: ## 重新部署城际联程交付包并验收（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-rail-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_rail.py "$$RUN_DIR"

compare-rail: ## 用同一批业务操作对照联程交付包和增强示例（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-rail-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/compare_rail.py "$$RUN_DIR"

.PHONY: test-ticket-live verify-ticket ticket-example test-ticket-example
ticket-example: ## 打包可独立试用的演出票务示例（不调用模型）
	cd backend && uv run --frozen python ../scripts/delivery_example.py ticket

test-ticket-example: ## 在一次性 Compose 环境中验收演出票务 ZIP 和选座交互
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py ticket --test

test-ticket-live: ## 浏览器从零启动演出票务项目并核对改签和核销（真实模型，单轮）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario ticket

verify-ticket: ## 重新部署演出票务交付包并验收（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-ticket-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_ticket.py "$$RUN_DIR"

.PHONY: test-rental-live verify-rental rental-example test-rental-example
rental-example: ## 打包可独立试用的设备租赁示例（不调用模型）
	cd backend && uv run --frozen python ../scripts/delivery_example.py rental

test-rental-example: ## 在一次性 Compose 环境中验收设备租赁 ZIP 和排期交互
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py rental --test

test-rental-live: ## 浏览器从零启动设备租赁项目并核对排期和押金（真实模型，单轮）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario rental

verify-rental: ## 重新部署设备租赁交付包并验收（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-rental-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_rental.py "$$RUN_DIR"

.PHONY: test-fulfillment-live verify-fulfillment fulfillment-example test-fulfillment-example
fulfillment-example: ## 打包可独立试用的改进版订单示例（不调用模型）
	cd backend && uv run --frozen python ../scripts/delivery_example.py fulfillment

test-fulfillment-example: ## 全新构建并验收改进版订单示例 ZIP（临时卷，不调用模型）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/delivery_example.py fulfillment --test

test-fulfillment-live: ## 用真实模型从浏览器模板一次启动订单履约应用并独立验收
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario fulfillment

verify-fulfillment: ## 从已交付的订单 ZIP 全新部署复验（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-fulfillment-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_fulfillment.py "$$RUN_DIR"

.PHONY: test-compose-live test-inventory-live resume-inventory-live verify-inventory test-booking-live verify-booking test-transfer-live verify-transfer
test-transfer-live: ## 从空白工作台通过浏览器开发多仓调拨系统并验收（真实模型，限单轮）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario transfer

verify-transfer: ## 从多仓调拨交付 ZIP 全新部署并验收（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-transfer-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_transfer.py "$$RUN_DIR"

test-booking-live: ## 从零开发活动预约系统并独立部署验收（调用真实模型，不允许续跑）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario booking

verify-booking: ## 重新部署活动预约系统并验收已有 ZIP（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-booking-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_booking.py "$$RUN_DIR"

test-inventory-live: ## 用真实模型开发库存台账，独立部署并验收（会调用模型）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario inventory

resume-inventory-live: ## 沿用失败目录 RUN_DIR 中的后端源码，重新开发并验收（会调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-inventory-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py --scenario inventory --resume-backend "$$RUN_DIR"

verify-inventory: ## 重新部署库存台账并验收已有 ZIP（指定 RUN_DIR，不调用模型）
	@test -n "$$RUN_DIR" || { echo '请指定 RUN_DIR=dist/live/compose-inventory-...'; exit 2; }
	@case "$$RUN_DIR" in /*) ;; *) RUN_DIR="$$PWD/$$RUN_DIR" ;; esac; \
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/verify_inventory.py "$$RUN_DIR"

test-compose-live: ## 真实模型 + Compose 完整交付与独立 Docker 验收（会调用模型）
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/live_compose.py

test-docker: sandbox-image docker-test-dir ## 构建镜像并运行真实 Docker 验收
	cd backend && TMPDIR="$(MADP_DOCKER_TMPDIR)" MADP_DOCKER_TEST=1 uv run --frozen python -m pytest -q tests/test_sandbox.py

.PHONY: test-webkit
test-frontend: ## 运行 Chromium 端到端测试（需先安装浏览器）
	cd frontend && npm run test:e2e

test-webkit: ## 使用 WebKit 复测同一套前端流程
	cd frontend && MADP_E2E_BROWSER=webkit npm run test:e2e

build: ## 前端生产构建
	cd frontend && npm run build

sandbox-image: ## 构建离线 pytest 沙箱镜像
	docker build -t madp-test:local -f docker/test.Dockerfile docker

compose-config: ## 校验 compose 文件（无需 daemon）
	$(COMPOSE) config --quiet

test-compose: ## 隔离验收四服务、项目交付、故障恢复和 Chromium
	cd backend && COMPOSE="$(COMPOSE)" uv run --frozen python -u ../scripts/check_compose.py

compose-up: ## 一键启动 backend+frontend+postgres+redis
	$(COMPOSE) up --build -d --wait --wait-timeout 120
	COMPOSE="$(COMPOSE)" python3 scripts/compose_ports.py

down: ## 停止 compose 服务
	$(COMPOSE) down

start: ## 一键启动本地工作台并自动打开浏览器
	./scripts/start.sh

macos-app: ## 打包 macOS 桌面应用 dist/MADP.app
	./scripts/build-macos-app.sh

demo: ## 启动离线示例工作台（无需模型密钥）
	./scripts/run-offline-demo.command

.PHONY: test-demo
test-demo: ## 从空目录验收离线演示、真实词汇测试与重启恢复
	./scripts/run-offline-demo.command --prepare
	node --test frontend/scripts/check-offline-demo.mjs

clean: ## 清理构建产物（保留 workspace 与源码）
	rm -rf backend/.venv frontend/node_modules frontend/dist backend/.pytest_cache
