# Multi-Agent Dev Platform（多智能体软件研发系统）

> 多智能体软件研发原型。主流程为需求分析 → 任务拆解 → 架构设计 → 编码 → 测试 → Code Review → Git 提交。可在项目详情页预览成果文件并下载 ZIP。

## ✨ 核心能力

- **任务角色**：PM、Architect、Backend、Frontend、Test、Review、Git。Debug Agent 已有实现，自动修复循环待接入。
- **自研轻量 Orchestrator**：Task DAG 调度、状态机、并行执行、失败重试与超时；重试等待期间其他分支可继续执行。
- **Token 预算**：项目详情显示本次运行的累计用量。每次启动或重新运行时重新计数，达到 `PROJECT_TOKEN_BUDGET`（默认 600,000，设为 0 关闭限制）后停止新的模型请求。按服务商返回的用量计数，未返回用量的请求无法统计，已发出的并行请求可能使实际用量超过预算。
- **执行校验**：真实执行 pytest，结合退出码与 JUnit 报告判断成功；依赖图保证先测试、再审查、再提交。自动 Debug 修复循环尚待接入
- **共享 Workspace + 三层 Memory**：Agent 通过文件系统与记忆协作，不依赖聊天上下文
- **Git 产物提交**：当前支持初始化仓库与提交生成文件；独立分支、合并与回滚尚待实现
- **Web Dashboard**：创建、启动、取消和重跑项目。任务状态通过 WebSocket 实时更新，断线后按游标补发历史事件。支持成果列表、文本预览与 ZIP 下载。
- **LLM Provider 抽象**：当前注册 OpenAI 兼容接口，可通过 .env 配置地址与模型；Anthropic 原生接口尚未实现

## 🚀 快速开始（本地模式，无需 Docker）

```bash
cp .env.example .env        # 填入 LLM_API_KEY
make install                # 安装后端 venv + 前端依赖
make dev                    # 启动后端(8000) + 前端(5173)
```

打开 http://localhost:5173 ，创建项目并输入需求。在详情页点击「运行 Agent」，通过任务和实时事件查看进度。任务执行后点击「刷新文件」查看成果。

启动 Agent 前，后端检查 `LLM_PROVIDER`、`LLM_API_KEY`、`LLM_MODEL` 和 `LLM_BASE_URL`。配置有误时，页面会给出修改提示，原项目状态和任务保持不变。修正 `.env` 并重启后端，再点击运行。此检查不会发起模型请求；密钥是否有效、供应商是否提供该模型，需要实际调用确认。

## Agent 技能

在常规平台的新建项目表单选择技能，再启动 Agent。界面默认勾选内置技能，可以关闭其中任意一项。实际启用的技能会显示在对应任务下，历史事件也会记录技能 ID。旧项目和省略技能配置的 API 调用继续按原流程运行。

- **验收驱动的计划**供 PM 和 Architect 拆解需求、约定接口和验收场景。
- **Web 应用可测性**供 Backend 和 Frontend 编写可验证的 API 和网页。
- **交付证据核对**供 Review 使用上游 Test Agent 的退出码和实际测试统计。失败任务保留测试诊断，可在详情页展开。

`GET /api/skills` 提供目录元数据。通过 API 创建项目时，可在 `config.skill_ids` 传入技能 ID，例如 `["webapp-testing"]`。技能放在 `backend/app/skills/<name>/SKILL.md`，由维护者在代码中绑定角色。已选择且匹配角色的正文才会进入提示词。内置技能采用 [Agent Skills 规范](https://agentskills.io/specification)，来源标在各技能文件中。本版本支持提示词指导和角色启用记录，浏览器测试仍由项目 Playwright 用例实际执行。

## 离线演示

在 macOS 终端运行 `./scripts/run-offline-demo.command`。首次准备需 uv、Python 3.12 和 Node.js，安装依赖并构建网页后可以离线运行。打开 [多 Agent 研发平台](http://127.0.0.1:8188) 的预置项目「六级单词学习助手」，点击「运行 Agent」，即可查看任务编排、实时事件、测试、成果预览和 ZIP 下载。[词汇应用](http://127.0.0.1:8189) 可同时独立体验。

离线演示用固定词汇应用替代模型生成，实际执行工作区写入、业务测试和本地 Git 提交。样例完整源码在 `examples/dailywords`，演示数据与正式运行数据分别存放。

## 🐳 Docker Compose 部署

```bash
docker compose up --build   # backend + frontend + postgres + redis
```

打开 http://localhost/（nginx 托管前端并反代后端 API/WebSocket）。

编排任务和 WebSocket 订阅由单个后端进程管理。后端异常退出后，重启会把中断的项目标为失败。点击「重新运行」可保留已成功的任务，并继续执行未完成的任务。

Test Agent 使用 uv 为每次测试创建临时 Python 环境，在其中安装 pytest 和生成项目的 `requirements.txt`，结束后删除该环境。首次解析依赖需要可用的包索引或已缓存的包。测试依然有宿主进程的文件系统与网络权限，演示仅向可信用户开放。

## 📚 文档

- [docs/architecture.md](docs/architecture.md) — 系统总体架构（15 个设计主题）
- [docs/reliability-repairs.md](docs/reliability-repairs.md) — 可靠性修补、回归测试、按代码安排的学习路线与待补功能
- [docs/project-artifacts.md](docs/project-artifacts.md) — 成果接口、文件限制与验收步骤
- 后端运行后打开 `/docs` 查看 FastAPI 自动生成的 API 文档

## 🏗 开发状态

本地原型已打通任务编排、运行状态和成果交付。后续里程碑包括生成代码的执行隔离、自动修复闭环、完整 Git 工作流和真实模型端到端验收。

## 🧪 测试

```bash
cd backend
uv sync --frozen
uv run --no-sync pytest -q -rs
cd ../frontend
npm ci
npm run build
npx playwright install chromium --only-shell
npm run test:e2e
```

Chromium 用例启动临时 SQLite、FastAPI 和 Vite，通过模型替身验证成果交付、断线取消和重启恢复。可设置 `MADP_E2E_EVIDENCE_DIR` 保存截图和后端日志。默认 pytest 跳过真实模型冒烟测试，只有另行授权后才使用 `MADP_REAL_MODEL_SMOKE=1` 并传入临时的 `MADP_SMOKE_BASE_URL`、`MADP_SMOKE_API_KEY`、`MADP_SMOKE_MODEL`。
