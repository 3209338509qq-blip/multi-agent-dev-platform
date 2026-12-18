# MADP · 多 Agent 软件研发工作台

在本机输入软件需求，由 PM 拆解任务，架构师约定接口，前后端并行开发。测试通过后进入审查和本地 Git 提交。可以在浏览器中检查每次运行、试跑成果、继续迭代，也可以选择下载 ZIP 或发布到新的 GitHub 仓库。

## 快速开始

需要 Git、uv、Python 3.12 或更高版本、Node.js 22 和 npm。首次安装需要联网。在仓库根目录运行以下命令。

```bash
make start
```

默认工作台地址为 [127.0.0.1:5173](http://127.0.0.1:5173)，后端提供 [API 文档](http://127.0.0.1:8000/docs)。如有端口冲突，可执行 `BACKEND_PORT=8100 FRONTEND_PORT=5180 make start`。设置 `MADP_NO_OPEN=1` 可关闭自动打开网页。按 Control+C 结束两个服务。

macOS 可以双击 [MADP.command](scripts/MADP.command)，或使用 `make macos-app` 生成 `dist/MADP.app`。应用是指向当前仓库的启动器，移动仓库后需要重新生成。

### 使用自己的模型

1. 从右上角进入模型设置，填写 OpenAI 兼容的接口地址、模型名和密钥。切换地址时需要重新填写密钥。「测试连接」会发送一次真实模型请求。
2. 保存后配置写入仓库根目录的 `.env`，供后续运行使用。也可参考 [.env.example](.env.example) 手动配置并重启。请勿提交密钥。
3. 点击「新建项目」，输入需求或使用模板。可选内置技能和自定义技能，角色匹配时才会加入提示词。
4. 点击「运行 Agent」。模型会接收需求、技能和相关源码。**只处理允许发送给所选供应商的内容**，并根据下文选择测试环境。

### 无密钥离线演示

```bash
./scripts/run-offline-demo.command --prepare
make demo
```

首次准备会安装示例依赖并构建前端，需要 Python 3.12。之后可离线打开 [演示平台](http://127.0.0.1:8188) 和 [词汇应用](http://127.0.0.1:8189)。预置「六级单词学习助手」使用固定代码，实际执行文件写入、业务测试和本地 Git 提交。运行环境在 `.demo-runtime/`，数据在 `.demo-data/`，与正式项目分开。

## 运行和交付

| 操作 | 行为 |
| --- | --- |
| 项目列表 | 可按状态筛选项目。新建表单在本标签页暂存名称、需求和技能选择，刷新后可继续编辑。创建成功或手动清除后删除草稿。常见凭据会触发停存，但识别有限，请勿填写密钥。 |
| 任务协作 | 查看依赖、任务产出与实时事件，按角色、事件名或错误内容搜索。WebSocket 断开后按游标重连，并通过 HTTP 轮询补充事件。 |
| 自动修复 | 失败用例可触发 Debug，再执行真实 pytest。默认最多 3 轮，`DEBUG_MAX_ROUNDS=0` 可关闭。环境和安装错误不会触发模型改码，自动修复限制在后端实现与依赖清单。 |
| 预算 | 默认每次运行 600,000 Token，设为 0 关闭。自动修复计入同一次预算。达到上限后停止新模型请求。并行中已发出的请求仍可能产生费用，服务商只返回总量时，按总量计入预算和运行历史。缺失的用量无法精确统计。 |
| 重新运行 | 保留已成功的步骤，重试未完成的任务。后端意外退出后，重启会将中断的运行标为失败。 |
| 继续迭代 | 保留已成功的需求分析与架构设计，传入最新需求及各自目录下有长度限制的源码，重新编码、测试、审查、提交。已有试跑会停止。 |
| 运行历史和交付记录 | 前者按 Agent 查看耗时、调用量和错误。后者按项目运行保留测试统计、审查结论、修复次数以及本地提交和变更文件。可选择更早的交付进行逐文件对比，也可直接下载某一版 ZIP。需保留本地 Git 提交。 |
| 成果文件 | 支持筛选、文本预览、单文件 HTML 沙箱预览和 ZIP 下载。详细限制见[成果接口说明](docs/project-artifacts.md)。 |
| GitHub 发布 | 已交付后可通过已登录的 `gh` 创建新仓库，默认私有。使用与 ZIP 相同的过滤规则，从最近成功交付的提交生成一个独立提交（无交付数据的旧项目使用当前工作区），不携带工作区 Git 历史。发布前请检查源码和 ZIP 中是否有凭据或个人数据。 |

### 测试环境与试跑

- **本地测试**是默认选项。uv 在临时虚拟环境安装 pytest 及生成项目的依赖。生成代码仍有当前用户的本机权限，限可信项目。
- **Docker 测试**要求运行平台的机器能直接使用 Docker，并提前执行 `make sandbox-image`。选择 Docker 后，运行前检查镜像，缺失时停止。测试容器禁用外网，源码只读挂载，在临时副本中执行，限 512 MiB、1 CPU 和 128 个进程。镜像预装常用 FastAPI 依赖，不在线安装生成的 requirements.txt。其他依赖需审核并加入 [test.Dockerfile](docker/test.Dockerfile) 后重建。
- **本地试跑**独立于测试设置。纯前端模式提供静态文件。后端和全栈模式在本机创建临时 Python 环境，安装依赖并执行生成的 ASGI 应用，仅用于可信代码。全栈模式在同一端口处理网页和 `/api/*`、`/docs`、`/redoc`、`/openapi.json`、WebSocket。要求 `src/frontend/index.html` 和后端入口 `app/main.py`、`main.py` 或 `app.py`，实例名称为 `app`。后台服务监听本机随机端口，可以手动停止。
- **部署边界**。工作台按单用户、单后端进程运行。默认 SQLite 数据库在 `backend/data/`，工作区在 `workspace/`。已有 `.env` 中的相对工作区按后端启动目录解析。服务没有多用户认证，勿直接暴露到公网。

### Docker Compose

先从 `.env.example` 创建 `.env` 并配置模型，再运行 `make compose-up`，打开 [localhost](http://localhost/)。Compose 启动 Nginx、FastAPI、PostgreSQL 和 Redis。使用 `make down` 停止。Compose 默认未挂载主机 Docker 套接字或 GitHub CLI，容器中的回环试跑端口也未映射到主机。需要这些功能时推荐本机启动。

## 开发与验收

```bash
make install
make dev
make test-backend
make build
(cd frontend && npx playwright install chromium --only-shell)
make test-frontend
```

- `make test-backend` 使用临时数据库和模拟模型。真实模型测试默认关闭，显式设置 `MADP_REAL_MODEL_SMOKE=1` 和三项 `MADP_SMOKE_*` 参数才会请求模型。真实容器验收需先构建镜像并设置 `MADP_DOCKER_TEST=1`。
- `make test-frontend` 启动 Chromium，验证完整交付、断线恢复、迭代、历史版本对比与下载、草稿恢复、技能、设置和文件预览。设置 `MADP_E2E_EVIDENCE_DIR` 可保存截图及后端日志。
- `make clean` 清理依赖和构建目录，保留项目数据库与工作区。

更多资料见[系统架构](docs/architecture.md)、[可靠性与学习路线](docs/reliability-repairs.md)和[许可证](LICENSE)。
