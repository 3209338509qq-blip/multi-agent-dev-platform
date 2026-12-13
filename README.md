# MADP — Multi-Agent 软件研发平台 (v1.0.0)

输入一句软件需求，由多 Agent 协同完成 **需求拆解 (PM) → 架构设计 (Architect) → 前后端编码 (Backend / Frontend) → 隔离测试与自动调试 (Test ⇄ Debug) → 代码审查 (Review) → Git 交付与 GitHub 发布** 的本地开发者工具。

---

## 核心特性

- **Token 预算控制**：项目详情实时显示本次运行累计 Token 用量，达到 `PROJECT_TOKEN_BUDGET`（默认 600,000，设为 0 关闭）后自动停止新模型请求。

- **8-Agent 异步 DAG 编排**：自研 `Orchestrator + Scheduler + TaskStateMachine`，前后端并行生成、任务依赖校验、原子并发领取、优雅取消与断电/重启自动恢复。
- **Test ⇄ Debug 自动修复闭环**：`TestAgent` 在临时隔离 `venv` 中运行真实 `pytest` 与 JUnit 报告校验，剥离宿主机敏感环境变量；测试失败时自动调用 `DebugAgent` 定位根因、经路径安全校验落盘补丁并自动复测（最多 `DEBUG_MAX_ROUNDS` 轮）。
- **多轮增量迭代**：在已交付或失败的项目上直接补充修改需求，保留 PM 与架构产物，基于现有代码增量重跑编码、测试、审查与交付。
- **液态毛玻璃研发工作台**：
  - 顶栏实时展示本地模型就绪状态与浅色/深色/跟随系统三态切换
  - 项目列表支持状态筛选、关键词搜索与一键需求模板
  - 项目详情提供 **Agent 流水线阶段条**、**执行指标与 Token 消耗面板**、可展开单节点输出详情、WebSocket 断点续传实时日志
  - 成果浏览器支持路径筛选、**HTML 前端安全沙箱实时预览**、一键复制源码、ZIP 打包下载与**一键推送 GitHub 新仓库**（基于本机 `gh` CLI）
- **安全边界**：`write_generated_files` 拦截路径穿越、符号链接与 `.git`/`.agent` 写入；成果读取采用 `O_NOFOLLOW` + `dir_fd` 防逃逸。

---

## 快速开始（macOS / Linux 一键启动）

### 方式一：一键启动完整工作台（推荐）

```bash
# 1. 复制并配置大模型参数（支持 DeepSeek / OpenAI / 任意 OpenAI 兼容接口）
cp .env.example .env

# 2. 一键安装依赖、启动前后端并自动打开浏览器
./scripts/start.sh
# macOS 也可以直接双击 scripts/MADP.command
```

> 只需在 `.env` 中配置 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 即可运行。若本机已安装并登录 GitHub CLI（`gh auth login`），交付完成后可直接在页面内一键推送至 GitHub 新仓库。

### 方式二：离线演示模式（无需模型密钥）

```bash
make demo
# 或 macOS 直接双击 scripts/run-offline-demo.command
```

### 方式三：Docker Compose 部署

```bash
cp .env.example .env
make compose-up
```

---

## 常用开发与验证命令

```bash
make start          # 一键启动本地工作台并自动打开浏览器
make test-backend   # 运行后端完整 pytest 测试套件
make test-frontend  # 运行 Playwright Chromium 端到端交付验收测试
make build          # 前端 TypeScript + Vite 生产构建
make demo           # 启动离线固定示例工作台
```

---

## 项目结构

```text
multi-agent-dev-platform/
├── backend/                # FastAPI 后端、异步编排引擎、8 个 Agent、Agent Skills、pytest 测试
├── frontend/               # React 19 + Vite 6 液态毛玻璃工作台 & Playwright Chromium E2E 测试
├── scripts/                # start.sh / MADP.command 一键启动器与离线演示脚本
├── examples/dailywords/    # 离线演示完整交付样例（每日词汇练习全栈应用）
├── docker/                 # Dockerfiles 与 Nginx 反向代理配置
└── docs/                   # 架构设计、成果交付与可靠性修复文档
```

## License

MIT
