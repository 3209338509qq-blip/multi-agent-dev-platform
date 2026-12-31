# MADP · 多 Agent 软件研发工作台

在本机输入软件需求，由 PM 拆解任务，架构师约定接口，前后端并行开发。测试通过后进入审查和本地 Git 提交。可以在浏览器中检查每次运行、试跑成果、继续迭代，也可以选择下载 ZIP 或发布到新的 GitHub 仓库。

[快速开始](#快速开始) · [无密钥演示](#无密钥离线演示) · [试用冷链联运](#试用冷链联运调度台) · [真实模型验收](#冷链联运的单次开发验收) · [试用城际联程](#试用城际联程售票台) · [运行与故障排查](docs/runtime.md)

![工作台空项目首页，展示十一个可搜索模板及冷链联运、城际联程、演出票务、设备租赁和订单履约的演练入口。截图使用本地测试配置。](docs/images/workbench-templates.png)

## 快速开始

需要 Git、uv、Python 3.12 或更高版本、Node.js 22 和 npm。首次安装需要联网。在仓库根目录运行以下命令。

```bash
make start
```

默认工作台地址为 [127.0.0.1:5173](http://127.0.0.1:5173)，后端提供 [API 文档](http://127.0.0.1:8000/docs)。如有端口冲突，可执行 `BACKEND_PORT=8100 FRONTEND_PORT=5180 make start`。设置 `MADP_NO_OPEN=1` 可关闭自动打开网页。按 Control+C 结束两个服务。

macOS 可以双击 [MADP.command](scripts/MADP.command)，或使用 `make macos-app` 生成 `dist/MADP.app`。应用是指向当前仓库的启动器，移动仓库后需要重新生成。

### 使用自己的模型

1. 从右上角进入模型设置，填写 OpenAI 兼容的接口地址、模型名和密钥。切换地址时需要重新填写密钥。「测试连接」会发送一次真实模型请求。
2. 本机保存后配置写入仓库根目录的 `.env`，Compose 写入设置卷。若要停用工作台保存的密钥，在设置中点「清除已保存的密钥」并确认。供应商侧的密钥、启动脚本和已开始的调用需另行处理。也可参考 [.env.example](.env.example) 手动配置并重启。请勿提交密钥。
3. 点击「新建项目」，输入需求或使用模板。可选内置技能和自定义技能，角色匹配时才会加入提示词。
4. 点击「运行 Agent」。模型会接收需求、技能和相关源码。**只处理允许发送给所选供应商的内容**，并根据下文选择测试环境。

在首页或「新建项目 → 预览模板」搜索业务词或接口，例如 `冷链 货损`、`GET /api/trains`。按 Enter 预览首项。冷链联运、城际联程、演出票务、设备租赁和订单履约提供分步演练。可以调整首段货损，观察后续装载量、费用和退补。演练不会创建项目或调用模型。点「返回模板库」保留搜索和原草稿，套用后可在继续编辑或刷新前点「撤销套用」。

架构任务完成后，打开项目需求旁的[接口对照](docs/project-artifacts.md#核对需求中的接口)。例如查座结果约定为数组，可以对照设计中的响应说明，检查页面是否会误读成对象。需要查看完整上下文时，点「定位需求原文」。

如果模型在生成较长的后端代码时反复中断，可在「模型与运行设置 → 后端生成方式」选择「分两次生成，先实现再写测试」。新建项目首次生成后端时会多发一次模型请求，可能增加费用。默认关闭，设置更新后对下次运行生效。已有源码的迭代仍用一次请求。

### 无密钥离线演示

```bash
./scripts/run-offline-demo.command --prepare
make demo
```

首次准备会安装示例依赖并构建前端，需要 Python 3.12。之后可离线打开 [演示平台](http://127.0.0.1:8188)，也可以在页面上点击「打开词汇应用」，默认地址是 [127.0.0.1:8189](http://127.0.0.1:8189)。运行环境在 `.demo-runtime/`，数据在 `.demo-data/`。启动器为两个服务分配独立数据库，不导入正式平台的模型配置。演示页面禁用模型设置、连通性测试和 GitHub 发布。

预置的「六级单词学习助手」使用固定代码，实际执行文件写入、业务测试和本地 Git 提交。收据中的测试数来自 pytest 报告。「仅核对示例文件」指检查架构说明和前后端入口是否存在。再次运行或迭代时补齐缺失的示例文件，保留已有编辑。独立词汇应用始终使用仓库附带的示例，工作区编辑不会更改学习记录或已启动的应用。

安装开发依赖和浏览器后，可通过 `make test-demo` 从空数据目录自动验证两轮交付、编辑保留、单词收藏和重启恢复。也可设置 `MADP_E2E_BROWSER=webkit` 复测。

也可直接用 Docker Compose 试用[设备租赁与押金结算](#试用设备租赁工作台)或[订单履约与退货](#试用订单履约改进版)。这两个示例均无需模型密钥。

## 运行和交付

| 操作 | 行为 |
| --- | --- |
| 项目列表 | 每页最多 12 个项目。点击顶部统计按状态筛选，输入关键词可搜索名称和完整需求，也可勾选「仅搜名称」。仅需求命中时，列表展示相关片段，点开项目自动定位原文。支持按更新时间、创建时间或名称排序。浏览器记住卡片或列表偏好，从详情返回时保留筛选与页码。 |
| 查找需求 | 项目页点「查找需求」，在输入框按 Enter 或 Shift+Enter 切换匹配，Esc 关闭。「复制需求」复制全文，折叠时也包含后文。 |
| 环节筛选 | 选择「运行中」或「失败」，再按执行或失败环节筛选。卡片显示并行执行、重试或失败的任务，失败时还会列出受阻数量。要查找正在自动修复的项目，可选「自动测试与修复」。 |
| 项目快捷入口 | 从卡片点「文件」查看成果，点「历史」核对运行，已交付项目可点「交付」查看版本。测试或审查失败时，点「质量」直接排查。 |
| 快捷命令 | 按 `⌘K` 或 `Ctrl+K` 搜索项目、打开设置或切换主题。项目内可搜「源码」、`review` 等中英文关键词直达对应视图。方向键选择，回车执行，Esc 关闭。输入框为空时用 Home、End 跳到首尾。项目结果支持 PageUp、PageDown 翻页，重选当前运行视图保留轮次。 |
| 新建项目 | 可自行填写，或点「预览模板」查看「设备租赁」「订单履约」「多仓调拨」等完整需求。预览时点「使用此模板」才会替换名称和需求，保留技能选择。「需求检查」在浏览器本地匹配关键词，点「定位」选中原文，点「补充」追加可编辑的建议。此功能不调用模型，也不判断需求是否正确。 |
| 导入和复用 | 点「导入文档」在浏览器内预览 UTF-8 的 Markdown 或 TXT 文件，最大 1 MiB。也可以从已有项目点「复用需求」，只带入原需求与建议名称。核对后选择填入、追加或替换，再次编辑前可「撤销导入」。已有草稿的名称和技能保持不变。 |
| 接口定位 | 在新建表单或项目需求中展开接口列表，点方法与路径回到原文。只索引显式写出的 HTTP 方法和 `/api/` 路径，省略查询参数，不会请求这些接口。 |
| 项目草稿 | 表单在本标签页暂存名称、需求和技能选择，刷新后可继续编辑。创建成功或手动清除后删除草稿。常见凭据会触发停存，但识别有限，请勿填写密钥。 |
| 项目编辑 | 非运行状态可点击「编辑项目」修改名称与技能配置；尚未启动（待启动）的项目可同步编辑原始需求并更新 PM 任务，已运行过的项目请使用「继续迭代」。 |
| 技能管理 | 在「Agent 技能管理」按角色筛选，搜索名称、标识或说明。目录加载失败时可重试。编辑自定义技能时遇到其他窗口已更新，先核对最新版本，再合并到草稿或另存为新技能。 |
| 项目导航 | 在项目页切换任务、运行、质量、交付和文件视图。可收藏当前视图的地址，或用浏览器前进、后退。切换同一项目的视图会保留当前页面的草稿，刷新或离开前请保存。 |
| 任务协作 | 任务图和列表按依赖顺序展示。选择任务查看上下游关系和产出。实时事件可按轮次、任务、关键词和「只看失败与阻塞」组合筛选，每页最多 100 条。点「暂停跟随」固定当前事件列表，后台继续接收并提示新增条数，点「回到最新事件」恢复跟随。断线后按游标补齐事件。 |
| 自动修复 | 失败用例可触发 Debug，再执行真实 pytest。默认最多 3 轮，`DEBUG_MAX_ROUNDS=0` 可关闭。环境和安装错误不会触发模型改码，自动修复限制在后端实现与依赖清单。调试模型标记测试与需求冲突时，系统会拒绝本轮补丁并保留诊断。模型可能漏判，仍需按需求独立验收。 |
| 预算 | 项目标题下会显示本次运行剩余或超出的 Token。展开后可按角色核对上报与估算，点「查看本次执行记录」追踪重试。默认每次运行的软上限为 600,000 Token，设为 0 关闭。自动修复计入同一次预算。达到上限后停止新请求，已发出的请求仍可能让总量超出预算。 |
| 重新运行 | 保留已成功的开发步骤，重试未完成的任务。如果源码或测试环境变化，或旧记录缺少核对信息，重新执行测试、审查和 Git 交付。后端意外退出后，重启会将中断的运行标为失败。 |
| 模型故障 | 在「失败诊断」点「检查模型设置」可核对模型地址和配置，当前草稿会保留。点击「测试连通性」才会向模型发请求，可能计费。若 HTTP 502 来自本地中转，先确认上游客户端的会话仍然有效。 |
| 继续迭代 | 保留已成功的需求分析与架构设计，传入最新需求及各自目录下有长度限制的源码，重新编码、测试、审查、提交。已有试跑会停止。 |
| 运行历史 | 点击任务行的重试说明查看该任务的执行记录。可组合筛选运行轮次、任务和状态，点「耗时优先」对筛选后的全部记录排序，或定位本页耗时最长的尝试。查看同任务的重试后，点「返回原列表」恢复页码和筛选。可展开长错误，查看上报用量。「运行轮次」会写入页面地址，刷新或用浏览器前进、后退仍能定位该轮。测试或审查失败时可直接跳到质量报告。 |
| 交付快照 | 已完成项目顶部显示当前运行的 Git 提交、测试和审查结果。「下载交付 ZIP」读取该次提交，后续工作区修改不会混入。浏览器会在保存前核对版本和 ZIP 内容，成功后可复制 SHA-256。缺少有效提交时不显示快照入口。点「版本详情」核对历史。 |
| 交付记录 | 可按结果筛选，用提交号、文件路径、失败原因或迭代反馈搜索，输入 `#3` 定位第 3 次运行。成功交付后可浏览该版文件，与更早的交付或当前工作区对比，确认差异后可将历史文件恢复到工作区。需保留本地 Git 提交。 |
| 测试与审查 | 按严重度筛选问题，搜索文件、描述或建议。点「查看源码」定位到当前工作区的文件和行号，文件可能已变更。可复制或导出 Markdown 交付报告，核对需求、Token 用量、测试结果、审查结论和 Git 提交。 |
| 从旧版继续开发 | 在「交付记录」选择「从此版本新建项目」，输入名称和新需求。新项目只复制该版可下载的文件，保留来源链接。打开副本检查后，点击「运行 Agent」启动独立开发。 |
| 成果文件 | 工作区和历史版本都支持路径筛选、文件内查找、按行定位、单文件 HTML 沙箱预览、单文件下载和 ZIP 下载。查看源码时按 `⌘G` 或 `Ctrl+G` 输入行号。项目未在运行时可编辑并原子保存工作区 UTF-8 文本，历史版本只读。详细限制见[成果接口说明](docs/project-artifacts.md)。 |
| GitHub 发布 | 已交付后可通过已登录的 `gh` 创建新仓库，默认私有。使用与 ZIP 相同的过滤规则，从最近成功交付的提交生成一个独立提交（无交付数据的旧项目使用当前工作区），不携带工作区 Git 历史。发布前请检查源码和 ZIP 中是否有凭据或个人数据。 |

### 如何定位一次运行

在「交付记录」找到目标轮次，点「查看执行记录」核对这次运行中的 Agent 尝试和自动重试。旧记录缺少启动事件时，可在「运行历史」选择「全部运行」查阅。用「查找本页错误」搜索折叠详情，按上下方向键切换匹配，回车定位原文。任务被阻塞时，可从任务详情沿依赖路径定位上游，再返回原任务。

调用 API 时，从 `GET /api/projects/{id}/events` 取该轮 `project_started` 事件的 `seq`。例如，启动事件的序号为 42 时，可用 `GET /api/projects/{id}/runs?start_seq=42&status=failed` 查看该轮失败的尝试。支持同时指定 `task_id`、`offset` 和 `limit`。省略 `start_seq` 时查询所有轮次，使用其他项目或非启动事件的序号会返回 404。

### 如何判断一次运行是否通过测试

工作台统计后端 pytest 用例。生成网页后，展开交付卡片里的「网页自检步骤」，用可信的交付版本核对连续提交、出错后重试和刷新后的数据。下方的真实模型验收命令会额外启动浏览器检查指定场景。

如果项目测试失败，在「测试与审查」点击「定位报错」即可查看当前工作区对应的 Python 文件和行号。最多列出六个不同位置，日志中没有可用的相对路径时可展开「查看测试诊断」。定位保留未保存的编辑，文件内容和行号可能与测试时不同。

打开「交付记录」核对测试统计、审查结论和 Git 提交。失败、跳过、仅基础检查和报告无效会分别标明。旧记录缺少测试任务状态时，只展示可核对的用例数量。若「重新运行」保留了成功的测试或审查，记录会标注「沿用上次结果」。工作台会比较上次测试成功时与当前可导出的 `src/` 文件路径及内容。新增、删除或修改源码和测试文件都会触发复测，已经成功的编码任务不会因此重新生成。缺少源码版本的历史项目在重试时也会复测。

重试时还会核对测试环境。切换本地与 Docker、更新同名镜像或缺少环境记录时，会重新测试、审查和交付。Docker 按检查到的镜像 ID 执行，交付记录显示短 ID，悬停可查看完整 ID。镜像不可用时会提示修复，不会自动切换到本地。本地模式比较 Python 和 uv 的路径及文件元数据摘要。如果仅指定版本号等导致无法定位可执行文件，每次重试都会复测。

测试和审查前后会核对源码。Git 交付还会读取实际提交，核对其中的源码与测试版本。若 Git 忽略规则、换行转换或同时编辑引起差异，平台会阻止交付，请检查提示后重新运行。本地可能已产生提交，平台不会重写 Git 历史。核对范围不包括源码目录外的文件、隐藏文件、运行数据库等被过滤的内容，也不覆盖外部依赖或环境变量的变化。

导出 Markdown 报告后，在「历次运行结果」查看每次结束时记录的结果。只有成功交付且记录了有效提交号的运行才列出该次提交。后续迭代失败不会抹去先前的成功记录，旧版未记录的内容也不会从当前工作区推断。

### 编辑期间的冲突保护

点击「创建项目」后遇到断网或超时，先检查项目列表。若页面仍显示「上次创建尚未确认」，保留原内容直接重试即可打开已经创建的项目。修改需求、手动调整技能或选择「改为新提交」会发起新的创建请求。详见[断线恢复与版本检查](docs/runtime.md#断线恢复与版本检查)。

编辑成果文件时，点「预览改动」在浏览器内逐行核对增删、行号和换行差异。遇到保存冲突时，草稿仍与编辑前的原文对比。请先合并工作区最新内容，再点「已核对，继续编辑草稿」更新对比基准，最后点击「保存文件」。改动过多时可下载草稿在本地对比。

编辑自定义技能时，工作台按文件内容版本核对更新和删除。若两个窗口分别改了不同字段，点击「核对最新版本」再「合并到草稿」可保留双方的改动。角色按勾选变化合并。双方都编辑了同一字段时保留当前草稿的整个字段，包括整段提示词。请核对后再保存。技能草稿只保留在当前页面，刷新会丢失。旧客户端省略 `expected_revision` 时仍沿用原行为。

多个窗口同时修改项目信息时，旧窗口会保留草稿并显示最新内容。若两边都改了名称或需求且内容不同，请逐项选择「保留我的草稿」或「采用最新内容」。点击「合并到草稿」会合并未冲突的改动，把技能勾选变化应用到最新列表。再次收到新版时需要重新选择。核对后再保存。收起表单不会清除修改，刷新页面或离开项目前请先保存。

工作台保存项目、启动或取消运行、提交迭代、删除项目和发布到 GitHub 时，会把查看项目时的 `updated_at` 原样放入查询参数 `expected_updated_at`。版本变化时服务端返回 HTTP 409，不自动重试。旧客户端仍可省略参数，但无法获得这项检查。工作台编辑或恢复文件也会更新项目版本。外部编辑器直接修改磁盘不会更新项目版本，保存文件时另行核对文件内容。

交付报告按项目启动事件统计运行次数，另列包含重试的 Agent 执行次数和累计耗时。当前配置的技能和最近一次运行实际加载的技能分别显示。缺少技能加载记录时显示「暂无记录」。

在「成果文件」里切换文件或点击「刷新文件」会保留编辑中的草稿。草稿仅在当前项目页面的内存里，离开或重新加载页面前请保存或下载。ZIP、试跑和 Agent 读取的是磁盘文件。

如果其他窗口或本地编辑器已经改过文件，保存会暂停。可以查看编辑前的内容和最新工作区内容，把要保留的改动合并到草稿，再点击「已核对，继续编辑草稿」和「保存文件」。保存前会再次核对文件版本。恢复历史文件时也会检查对比后的改动，遇到冲突请刷新差异后再确认。

前端、后端和自动修复 Agent 在模型返回后，会先检查整批目标文件。生成期间被改动、删除、新建的同名文件，以及因大小、类型等限制未发送给模型的现有文件，都会阻止覆盖。已有源码的重跑也会携带对应目录的源码上下文，请避免把密钥写进源码。

遇到冲突或写入错误时，任务会停止自动重试。每个文件先在同目录写好，再核对并替换目标。写到一半失败时，平台按相反顺序尝试恢复这次 Agent 回复中已修改的文件，移除本批次新增的文件。如果文件又被编辑、删除、替换，或系统无法恢复，任务会列出未回滚的路径。回滚范围仅限这次回复，进程被强制结束或断电时无法保证恢复。

要找回某个文件，打开「交付记录 → 对比工作区」，按路径筛选并展开差异，即可下载交付时的文件。没有变更的文件也可在「浏览文件」中查找。历史下载文件名以 `run-运行序号-` 开头，下载不会改动项目。核对内容后再决定是否替换工作区里的文件并重新运行。

### 测试环境与试跑

- **本地测试**是默认选项。每次运行都会把 `src/` 下可交付的源码复制到新的临时目录，跳过数据库、隐藏文件与链接。uv 使用临时虚拟环境安装 pytest 及项目依赖。这样可避免相对路径下的测试数据污染项目或影响下次重跑。生成代码仍有当前用户的权限，只能用于可信项目。
- **Docker 测试**要求运行平台的机器能直接使用 Docker，并提前执行 `make sandbox-image`。选择 Docker 后，运行前检查镜像，缺失时停止。测试容器禁用外网，源码只读挂载，在临时副本中执行，限 512 MiB、1 CPU 和 128 个进程。镜像预装常用 FastAPI 依赖，不在线安装生成的 requirements.txt。其他依赖需审核并加入 [test.Dockerfile](docker/test.Dockerfile) 后重建。
- **本地试跑**独立于测试设置。纯前端模式提供静态文件。后端和全栈模式在本机创建临时 Python 环境，安装依赖并执行生成的 ASGI 应用，仅用于可信代码。全栈模式在同一端口处理网页和 `/api/*`、`/docs`、`/redoc`、`/openapi.json`、WebSocket。要求 `src/frontend/index.html` 和后端入口 `app/main.py`、`main.py` 或 `app.py`，实例名称为 `app`。后台服务监听本机随机端口，可以手动停止。
- **部署边界**。工作台按单用户、单后端进程运行。默认 SQLite 数据库在 `backend/data/`，工作区在 `workspace/`。已有 `.env` 中的相对工作区按后端启动目录解析。服务没有多用户认证，勿直接暴露到公网。

### Docker Compose

需要已启动的 Docker、Buildx、支持 `up --wait` 的 Compose 和宿主机 Python 3。运行以下命令即可启动 Nginx、FastAPI、PostgreSQL 和 Redis。没有 `.env` 时，Make 会使用不含密钥的 `.env.example`。

```bash
make compose-config
make compose-up
```

启动命令等待四个容器就绪，再从宿主机核对两个端口的响应。默认打开[工作台](http://127.0.0.1/)，后端在 [8000 端口](http://127.0.0.1:8000/health)。若端口冲突，可运行 `MADP_WEB_PORT=8080 MADP_BACKEND_PORT=18000 make compose-up`，也可将这两个变量分行写入仓库根目录的 `.env`。两个端口都只绑定本机回环地址。

- 用右上角的「配置模型密钥」设置模型。接口地址必须能从后端容器访问，容器内的 `localhost` 指向容器自身。网页保存的设置优先于启动时注入的同名配置，保存在 `backend-data` 卷的 `settings.env` 中。手动填写的密钥以明文保存，文件权限为 `0600`，请保护数据卷和备份。只在启动环境中提供的密钥不会复制到此文件。
- `/health` 检查后端是否存活。`/health/ready` 检查数据库和已配置的 Redis，依赖异常返回 HTTP 503。两个地址均可从工作台端口访问。事件仍经进程内总线传递，并写入数据库供回放。
- `make down` 停止服务并保留数据库、设置卷和 `workspace/`。不要在需要保留数据时执行 `down --volumes`。
- Compose 中的项目测试使用后端容器里的 Python 虚拟环境，能访问挂载的工作区、容器设置和网络，仅适合可信代码。HTML 沙箱预览仍可用。使用独立 Docker 测试沙箱、本地服务试跑或 GitHub CLI 发布时，请在宿主机启动平台。默认配置未挂载 Docker 套接字和 GitHub 凭据。

安装开发依赖和 Chromium 后，运行 `make test-compose` 可复验完整服务。脚本使用随机端口、临时卷和仅在测试容器内监听的固定模型响应，执行七个角色的项目交付、真实 pytest 和 Git 提交。还会验证 Redis 和 PostgreSQL 停机恢复、容器重建后的配置与 ZIP、浏览器同步、事件回放和历史用量统计。镜像构建及项目测试安装依赖需要网络。测试不使用个人模型密钥，结束时清理本次测试栈。

## 开发与验收

[运行时架构和故障处理](docs/runtime.md) 说明项目启动、并行执行、重试、事件回放和文件交付如何配合。安装依赖和 Chromium 后可用 `make check` 一次运行后端回归、前端构建和浏览器验收。默认不请求真实模型，真实容器和模型验收见下文。

```bash
make install
make dev
make test-backend
make build
(cd frontend && npx playwright install chromium --only-shell)
make test-frontend
```

- `make test-backend` 使用临时数据库和模拟模型。真实模型测试默认关闭，显式设置 `MADP_REAL_MODEL_SMOKE=1` 和三项 `MADP_SMOKE_*` 参数才会请求模型。真实容器验收需先构建镜像并设置 `MADP_DOCKER_TEST=1`。
- `make test-frontend` 启动 Chromium，验证完整交付、断线恢复、迭代、历史文件预览、版本对比、单文件与 ZIP 下载、草稿恢复、技能和设置。还会用独立的临时 SQLite 数据库启动改进版订单示例，检查入库、下单、发货、退货及刷新恢复。设置 `MADP_E2E_EVIDENCE_DIR` 可保存截图及后端日志。
- 使用模拟接口的页面测试共用[本轮新构建的静态资源](frontend/e2e/workbench.mjs)。它们只在本机随机端口提供构建结果，不读取现有 `dist`，也不向正在使用的后端转发请求。真实 API、Vite 代理和重启恢复仍在各自的隔离环境里验证。单独排查时可在 `frontend` 中运行 `node --test e2e/requirement-reader.test.mjs`。
- 可选用 `(cd frontend && npx playwright install webkit)` 安装 WebKit，再执行 `make test-webkit` 运行同一套浏览器测试。两种浏览器分别指定截图目录可保留各自的结果。
- `make clean` 清理依赖和构建目录，保留项目数据库与工作区。

Docker 测试默认在仓库的 `dist/live` 创建临时目录。若 Docker 虚拟机只共享了部分路径，可设置 `MADP_DOCKER_TMPDIR` 为双方可见、可写的绝对路径。构建测试镜像后，运行 `MADP_DOCKER_TEST=1 make check` 即可将容器测试纳入整套回归。

### 真实模型和容器验收

- `make test-model` 读取当前终端的 `MADP_SMOKE_BASE_URL`、`MADP_SMOKE_MODEL`、`MADP_SMOKE_API_KEY`。请使用与地址配套的临时密钥，不要写入仓库。测试会发出真实请求，验证可见算术答案、结构化 JSON 和 Token 统计，可能产生费用。显式启用后若配置不全会直接失败。
- 默认要求服务商提供有效 Token 用量。对省略 `usage` 的纯文本桥接，可显式使用 `MADP_SMOKE_ALLOW_ESTIMATE=1 make test-model`。本地估算用于限制预算，不能用于核对费用。
- `make test-docker` 需要 Docker 守护进程和构建插件。构建镜像时需要网络，执行测试时容器只有回环接口。验收覆盖只读源码、临时数据库、环境变量隔离、真实断言失败和缺少业务测试的处理。
- GitHub Actions 的 `docker-sandbox` 作业在 PR 和主分支推送时执行真实容器验收。模型密钥无需上传到 CI。

### 用真实模型验收 Docker Compose

完成 `make install`、Chromium 安装和 `make test-docker` 后，在当前终端设置上面的三个 `MADP_SMOKE_*` 变量，再执行 `make test-compose-live`。该命令向模型发送示例需求和生成的代码，可能计费。普通的 `make check` 和 `make test-compose` 不会触发这些调用。

1. 脚本先检查 Docker 测试镜像和浏览器，再用独立工作区、数据库卷和随机回环端口启动 Nginx、FastAPI、PostgreSQL 和 Redis。正常工作台可以同时运行。
2. 模型地址使用 OpenAI 兼容的 Base URL，支持 HTTPS 和宿主机回环 HTTP。容器通过 `docker compose exec` 标准流把纯文本请求交给宿主机，宿主机只访问指定的模型端点。真实密钥留在宿主机，容器使用临时令牌。无需将模型网关暴露给局域网或挂载宿主 Docker 套接字。此转发仅在验收期间可用。
3. 通过 Nginx 调用正式项目 API，依次完成需求分析、架构、前后端开发、测试、审查和 Git 提交。验收限制为单并发、最多 12 次模型请求（含重试），预算软上限通常为 100,000 Token，冷链联运场景单独使用 160,000 Token。折扣计算器和库存台账的开发阶段限时 30 分钟，镜像构建、独立部署和清理另计。
4. 后端容器内的临时 Python 环境至少要通过 4 项业务测试。脚本核对 Git HEAD、审查结论、事件回放、用量、报告和版本 ZIP。随后用导出的代码在无外网的独立 Docker 容器执行 17 项接口检查。Chromium 在手机和桌面宽度下实际提交两组价格，检查金额与半分进位。
5. 结束后自动清理测试栈。交付物保存在 `dist/live/compose-*/` 下，包括 `delivery.zip`、`report.md`、`evidence.json` 和两张截图。重新验证已导出页面可执行 `node frontend/scripts/check-live-delivery.mjs <验收输出目录> --exported`，不会再次调用模型。

工作台默认等待模型响应 200 秒，连接阶段最多 15 秒。可通过 `LLM_TIMEOUT_SECONDS` 调整响应超时。真实模型 Compose 验收使用独立的[超时与重试配置](scripts/live_compose.py)。

- `MADP_SMOKE_TIMEOUT_SECONDS` 限制宿主机一次完整请求的时间，单位为秒，范围 30 至 1800，默认 185。测试后端另留 15 秒转发时间。网关自身的超时需单独配置。
- 可重试的网络请求和普通任务各最多重试 1 次，自动修复最多 2 轮。单次 Agent 执行限时通常为 `max(1800, 2 × (请求秒数 + 15) + 30)` 秒。后端分阶段生成时，按四次请求计算并受整个开发时限约束。冷链联运、城际联程、演出票务、设备租赁、订单履约、多仓调拨和活动预约的整个开发阶段限时为 `max(1800, 6 × 请求秒数)` 秒，最长 120 分钟。重试和修复仍计入总时限、12 次请求上限和 Token 预算。

项目指标中的 `total_tokens` 仅包含服务商上报的用量，`estimated_tokens` 汇总已结束运行中未上报部分的本地估算，仅用于预算管理。验收记录的 `model_calls` 按请求记录状态。宿主机转发超时记为 504，其他传输失败记为 502。用 `runs` 查看各任务的尝试次数及结果。

折扣计算器和库存台账支持手动修复。验收前可设置 `MADP_SMOKE_REPAIR_SECONDS=300`（默认 0，最多 300 秒）。第一次开发失败后，脚本会打印临时工作台地址。在窗口期内核对测试输出，通过「成果文件」修正问题，点击「重新运行」。只等待一次，取消或第二次失败时直接退出。脚本不会自行修改断言或发起下一轮开发。手动重跑可能计费，每轮各有预算，两轮开发仍共用 12 次请求和 30 分钟上限。成功后的 `evidence.json` 保留上次失败的事件序号和用量，`budget_used` 是两轮合计。

开发失败或超时时，脚本在清理容器前最多用 15 秒尝试保存 `failure.json` 和 `unfinished.zip`。可通过 `failed_attempts` 追查任务重试前的错误。服务不可用时可能只保留部分信息。

### 试用冷链联运调度台

[潮汐 · 冷链联运](examples/dispatch/README.md)提供双重容量查询、三段联运、改派差价预览、分段货损、全损释放和断线后的账本核对。此示例由仓库维护，使用 SQLite 和本地模拟结算。运行示例无需调用模型。

```bash
make dispatch-example
cd dist/dispatch-example
unzip -o dispatch-compose.zip
cd dispatch-compose
docker compose up --build -d --wait
```

打开[调度台](http://127.0.0.1:18093/)，按照[操作表](examples/dispatch/README.md#办一笔三段联运)办理运单 O1。最终版本应为 9，收款 3640 分、退款 2020 分、净收 1620 分。在同一目录用 `docker compose down` 停止并保留数据。

在仓库根目录运行 `make test-dispatch-example` 可以独立构建并验收这个示例。除了完整业务流程，还会模拟读取顺序颠倒、写入回执丢失和旧账本晚到。验收后可在输出目录打开 `dispatch-replay-chromium.html`，离线切换步骤、运单和车次。

![参考示例的离线验收回放，显示三段费用、收款、退款与各站区间剩余运力。](docs/images/dispatch-replay.png)

### 冷链联运的单次开发验收

按上文配置真实模型、Docker 测试镜像、Chromium 和前后端依赖。Docker 需要能读取本仓库的 `dist/live`。**以下命令会发送需求及本轮生成的代码，可能产生费用。**

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1800 make test-dispatch-live
```

1. Chromium 在全新的四服务环境中使用[工作台模板](frontend/src/templates/dispatch.json)创建项目。启动前核对空文件列表与零条执行记录。只启动一次，允许同一次运行内的任务重试和自动修复。不会导入参考示例或预填后端。
2. 验收核对七个角色、实现和测试的分阶段生成、至少 22 个通过且无跳过的业务用例、审查通过、Git 提交、报告和重复下载。工作台通过 WebSocket 重放事件，核对运行时预算与设置，并在接口对照中检查 `legs` 的对象数组类型。
3. 从原始 ZIP 建立独立测试部署。浏览器在桌面与手机宽度各操作 30 步，从请求体、可见页面和重新读取的账本三处比对结果。另用接口检查非法输入、相邻区间、接货后减载、末站全损和重放。8 个客户端执行 112 组并发操作，合计 896 次请求。两次重建 API，核对历史与每辆车的 10 个区间。
4. 原始 `delivery.zip`、`report.md`、`evidence.json` 和截图保存在命令打印的 `dist/live/compose-dispatch-*/`。通过后生成 `dispatch-compose.zip` 和离线回放。解压后在 `dispatch-compose` 目录用 `docker compose up --build -d --wait` 启动。与参考示例同时运行时设置 `DISPATCH_PORT=18094`。

下面三条命令只复测已导出的可信交付，无需模型。把第一行路径改为验收输出目录。建议先复制一份结果，避免覆盖原验收记录。

```bash
export RUN_DIR=dist/live/compose-dispatch-实际目录名
MADP_E2E_BROWSER=webkit make verify-dispatch
SCENARIO=dispatch make test-delivery-package
make compare-dispatch
```

`verify-dispatch` 复核原始 ZIP 并重新生成部署包，`test-delivery-package` 从该包重建服务、运行原始测试并核对通过数量。`compare-dispatch` 给模型交付和参考示例各分配独立空库，依次发送同一批 610 次写入尝试和 600 次余量查询，期间交替重建两边的 API 共四次。每一步都分别与独立账本核对。结果写入 `dispatch-comparison.json`，包含随机种子、源码摘要、执行数量和冲突原因。

### 试用城际联程售票台

[经纬 · 城际联程](examples/rail/README.md)是独立维护的示例。可在五站座位图上选三段连续行程，检查哪一段还能复用同一座位，改签补退差价或从指定段退程。金额单位为分，仅在本机模拟记账。

```bash
make rail-example
cd dist/rail-example
unzip rail-compose.zip
cd rail-compose
docker compose up --build -d --wait
```

打开[售票台](http://127.0.0.1:18091/)，登记 G1 和 G2。照着[操作表](examples/rail/README.md#办一笔三段行程)核对最终版本 5、收款 3700、退款 2100、净收 1600。用 `docker compose down` 停止并保留数据。回到仓库根目录，运行 `make test-rail-example` 可在独立环境验证打包、双进程并发、旧版本冲突和写入后失联的恢复流程。

### 城际联程的单次开发验收

按上文准备模型配置、Docker 测试镜像和 Chromium。**会向真实模型发送需求和生成的代码，可能计费。** Docker 需要能够读取 `dist/live`。以下配置允许单次请求最长 30 分钟，开发阶段仍限时两小时。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1800 make test-rail-live
```

1. 在新建的四服务环境中，Chromium 通过[城际联程模板](frontend/src/templates/rail.json)创建项目。核对初始文件与执行次数均为零，只启动一次。允许内部重试和自动修复，禁止导入代码、人工修补后续跑。
2. 此场景在隔离环境开启后端分阶段生成。启动前核对设置，结束后按任务和执行编号核对同一次成功执行的实现、测试两个阶段。检查七个角色的执行、至少 18 项后端测试、审查结论和 Git 提交。将浏览器下载的 ZIP 与两次 API 下载的摘要比对，再通过工作台的接口对照定位查座需求，保存 `workbench-contract.png`。
3. [独立验收](scripts/verify_rail.py)将交付 ZIP 部署到独立容器。桌面和手机共记录 76 个页面快照，覆盖售罄、相邻区间复用和取消后恢复。执行 96 组每组 8 个并发请求（含 32 次快照读取）。两次重建 API 后都逐车检查全部 10 种区间，并尝试重复锁座。[账本校验](scripts/rail_ledger.py)还会检查订单与流水能否按各自创建顺序组成没有重复占座的历史。用浏览器打开输出目录中的 `rail-replay-chromium.html`，可离线逐步回看。

[独立部署配置](docker/delivery.compose.yml)只读挂载交付源码。每次验收创建单独的 Docker 数据卷保存 SQLite 账本，避免在主机共享目录里争用文件锁。重建 API 时保留数据，结束验收时移除临时卷。手动运行可移植示例使用自己的持久卷，验收不会修改该卷。

原始交付 `delivery.zip`、`report.md` 和 `evidence.json` 保存在命令打印的 `dist/live/compose-rail-*/`。全部通过后生成可独立启动的 `rail-compose.zip`。与增强示例同时试用时，请使用不同的端口和项目名，例如 `RAIL_PORT=18092 docker compose -p rail-delivery up --build -d --wait`。

要单独检查网页在慢网下是否会撤回已确认的收款状态，可把可信的单文件页面交给浏览器测试。省略 `RAIL_PAGE` 时检查内置示例。测试使用模拟接口，无需模型、数据库或运行中的售票台。

```bash
make test-rail-refresh RAIL_PAGE=dist/live/compose-rail-实际目录/exported/src/frontend/index.html
```

测试先登记车次，暂缓返回账本，再尝试收款。页面可以锁定其他写入直到刷新结束。如果允许并行操作，测试会分别延迟旧账本和旧错误，确认已付款订单仍显示“已收款”，并且收款按钮没有重新出现。可设置 `MADP_E2E_BROWSER=webkit` 复测。该检查独立于真实服务的联程验收。

复验无需再次调用模型。把可信的 `delivery.zip` 和 `evidence.json` 复制到 `dist/live` 下的新目录，安装 WebKit 后执行 `MADP_E2E_BROWSER=webkit make verify-rail RUN_DIR=dist/live/实际目录名`。脚本核对原始摘要，重新部署、验收并更新该目录下的证据和 Compose 包。

### 验收导出的 Compose ZIP

在独立验收通过后，保留同一次交付的 `delivery.zip`、`evidence.json` 和 `rail-compose.zip`。以下命令从实际分发包构建镜像，在空数据卷中重跑包内 pytest、浏览器操作、并发和重启测试。包内测试必须与交付记录的通过数一致，出现失败或跳过都会终止验收。默认使用 Chromium，可设置 `MADP_E2E_BROWSER=webkit`。首次构建可能需要联网，不会调用模型。

```bash
make test-delivery-package RUN_DIR=dist/live/compose-rail-实际目录
```

可指定 `SCENARIO=ticket`、`SCENARIO=rental` 或 `SCENARIO=fulfillment` 检查对应场景。脚本会根据原始交付的四个应用文件和仓库的部署配置重新打包，对照记录中的摘要与实际文件。若版本变化导致摘要不一致，请将可信的原包和记录复制到新目录，再运行相应的 `make verify-rail` 等命令。只验收可信来源的交付，摘要无法证明代码安全。每次复验的结果单独写入 `package-check-*/<浏览器>/verified.json`，保留原始包和交付记录。

### 对照联程交付与增强示例

对已经通过上述验收的可信交付，运行 `make compare-rail RUN_DIR=dist/live/实际目录名`。命令不调用模型。它为原始交付和增强示例各建一个空账本，向两边发送相同的 488 次写入尝试和 480 次余座查询，交替重建 API 共三次。即使两个版本给出相同答复，仍需分别符合[独立计算的预期](scripts/compare_rail.py)。每次写入后都会核对完整账本，包括失败和重放后的金额、版本与占座记录。

成功后，运行目录的 `rail-comparison.json` 会记录随机种子、两个源码包的摘要、各类操作和响应数量。失败时可按终端中的版本、步骤与请求定位问题。比较命令不会改写原始交付、`evidence.json` 或正在试用的示例数据。

### 试用演出票务工作台

[光幕 · 演出票务](examples/ticket/README.md)提供可点选的座位图、换座补退差价、逐张退票和入场核销。这个独立维护的示例仅在本机模拟记账。首次构建需要下载依赖。

```bash
make ticket-example
cd dist/ticket-example
unzip ticket-compose.zip
cd ticket-compose
docker compose up --build -d --wait
```

打开[售票台](http://127.0.0.1:18089/)即可操作。用 `docker compose down` 停止并保留数据。在仓库根目录运行 `make test-ticket-example`，可以独立验证打包后的应用，包括网络故障、过期快照和跨窗口换座后的误核销保护。

### 演出票务的单次开发验收

先按上文配置真实模型与 Docker。命令会调用模型，可能产生费用。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1200 make test-ticket-live
```

1. Chromium 在全新四服务环境选择[演出票务模板](frontend/src/templates/ticket.json)，核对项目文件和运行记录均为空，只点击一次启动。允许同一轮内的任务重试，不追加人工反馈。
2. 核对模型生成的至少 16 项业务测试、审查、Git 提交、工作台记录与重复下载。独立部署仅使用原始交付包的前后端代码，不替换为上面的示例。
3. [独立检查](scripts/verify_ticket.py)通过接口重建账本，核对改签、退票、入场和重放。并发部分共 66 组、每组 8 个请求，包含 24 次并发快照读取。两次重建 API 容器后核对持久性。浏览器分别在桌面与手机宽度操作，核对页面金额、票状态和真实接口返回。

输出在命令打印的 `dist/live/compose-ticket-*/` 目录。保留原始 `delivery.zip` 和 `evidence.json`，在 `report.md` 查看本轮记录，打开 `ticket-replay-chromium.html` 离线回放。通过独立检查后可解压 `ticket-compose.zip` 部署。它和手工维护的示例默认都用 18089 端口，同时运行时请用 `TICKET_PORT=18090 docker compose up --build -d --wait` 为其中一个改端口。

复验无需再次调用模型。将可信的 `delivery.zip` 和 `evidence.json` 复制到 `dist/live` 下的新目录，再运行 `MADP_E2E_BROWSER=webkit make verify-ticket RUN_DIR=dist/live/实际目录名`。请先安装对应浏览器。

### 试用设备租赁工作台

[镜场 · 设备租赁](examples/rental/README.md)是独立维护的可运行示例。用周排期选择相机和麦克风，查看跨日租金，先归还其中一台，再核对剩余押金。账本仅模拟金额变动，不接入支付。首次构建需要下载依赖。

```bash
make rental-example
cd dist/rental-example
unzip rental-compose.zip
cd rental-compose
docker compose up --build -d --wait
```

打开[本机镜场](http://127.0.0.1:18087)。端口占用时可在启动命令前加 `RENTAL_PORT=18088`。同一份包重启时保留原账本，用 `docker compose down` 停止。服务仅监听本机，未提供身份验证，请只使用模拟数据。

在仓库根目录执行 `make test-rental-example` 可从打包后的 ZIP 启动临时 Compose 项目，核对后端测试、独立业务验收、并发和排期交互。安装 WebKit 后可用 `MADP_E2E_BROWSER=webkit make test-rental-example` 复测。验证使用临时卷，不修改上面的试用账本。

### 设备租赁的单次开发验收

**会向真实模型发送模板需求与生成的代码，可能计费。** 按[真实模型 Compose 验收](#用真实模型验收-docker-compose)准备模型、测试镜像和 Chromium。Docker 需要能读取 `dist/live`，独立验收还使用 `nginx:1.27-alpine`。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1200 make test-rental-live
```

1. 新建 Nginx、FastAPI、PostgreSQL 和 Redis 环境。Chromium 选择[设备租赁模板](frontend/src/templates/rental.json)，创建项目，检查初始文件数与运行数均为 0。只启动一次，允许本轮内部重试和自动修复。不会导入示例代码或手动补跑。
2. 平台须在 Compose 后端的临时 Python 环境中通过至少 14 项生成的业务测试，无失败、跳过或复用。验收脚本检查审查结论、Git 提交、用量、报告和浏览器下载，核对同一交付两次下载的字节一致。
3. 从原始交付 ZIP 提取源码，用另一套 Nginx、双进程 FastAPI 和空 SQLite 账本[独立验收](scripts/verify_rental.py)。覆盖闰日、整单冲突回滚、相邻租期、领用互斥、取消、逐台归还、重复提交和押金守恒。浏览器通过桌面与手机宽度页面写入，逐步核对页面和账本。
4. 并发检查分 5 批，每批 8 组、每组 8 个请求，共 320 个请求。其中 20 次读取与结算同时发生，只能读到操作前或操作后的完整状态。两次重建 API 容器后都要核对账本。

命令打印的 `dist/live/compose-rental-*/` 下，`delivery.zip` 为原始交付，`report.md` 和 `evidence.json` 记录本轮运行、模型调用、测试和摘要。浏览器验收生成独立的 `rental-replay-chromium.html`，打开即可离线回看 34 步操作、业务拦截和押金变化。独立验收通过后生成 `rental-compose.zip`。该包与上方仓库示例同名，解压时请分开保存。

复验无需调用模型。将可信的 `delivery.zip` 和 `evidence.json` 复制到 `dist/live` 下的新目录，运行 `make verify-rental RUN_DIR=dist/live/实际目录名`。脚本核对模板、单次启动和交付摘要，从空账本重新执行第 3、4 步，更新目标目录中的记录、截图和 Compose 包。

### 订单履约与退货的单次开发验收

**此命令会向真实模型发送需求和生成的代码，可能计费。** 按[真实模型 Compose 验收](#用真实模型验收-docker-compose)准备模型配置、Docker 测试镜像和 Chromium。确保 Docker 能读写 `dist/live`，并可使用 `nginx:1.27-alpine`。以下示例为单次请求预留 20 分钟，最多 12 次请求，预算软上限为 100,000 Token。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1200 make test-fulfillment-live
```

1. Chromium 在全新的四服务工作台选择[订单履约模板](frontend/src/templates/fulfillment.json)，核对表单、创建项目。脚本确认成果文件和执行记录均为空，重新打开项目，只点一次「运行 Agent」。允许本轮内自动重试和修复，禁止导入旧代码、手动重跑或追加迭代。
2. Compose 后端的临时 Python 环境须通过至少 12 项业务测试，不能失败、跳过或复用旧结果。脚本核对本轮审查结论 `APPROVE`、Git 提交、用量、工作台页面及交付 ZIP。
3. 关闭测试工作台，从原始 ZIP [独立启动](docker/delivery.compose.yml) Nginx 和双进程 FastAPI，使用空 SQLite 数据库。[独立验收](scripts/verify_fulfillment.py)核对入库、多商品整单预留、缺货回滚、发货与取消、部分和全部退货、超退拦截及重复提交。浏览器在 1280 和 390 像素宽度下录入单据，核对页面与接口数据。
4. 进行 5 批并发验证，每批 6 组、每组 8 个请求，共 240 个并发测试请求。每批中，8 张不同订单应有 4 张预留成功，8 张不同退货单应有 2 张获准。另核对重复单据只记一次、发货与取消只能有一个结果。两次重建 API 容器后均须保留库存与单据。

查看命令打印的 `dist/live/compose-fulfillment-*/` 目录。`delivery.zip` 是模型交付原包，`report.md` 和截图记录开发与操作过程。`evidence.json` 的 `fresh_run`、`requirement_sha256` 和 `delivery_sha256` 对应启动记录、需求和原包。独立验收完成后写入 `fulfillment_checks`、`browser_verified`、`concurrent_fulfillment`，并从原包的四个应用文件生成 `fulfillment-compose.zip`，其摘要为 `portable_sha256`。

**复验原包无需模型密钥。** 用实际目录替换下方路径。命令核对当前模板、验收记录和原包摘要，从空库重做第 3、4 步，并更新记录、截图和 Compose 包。若需保留原记录，请先将可信的 `delivery.zip` 与 `evidence.json` 复制到 `dist/live` 下的新目录，再指定该目录。安装 WebKit 后可加 `MADP_E2E_BROWSER=webkit`。

```bash
make verify-fulfillment RUN_DIR=dist/live/compose-fulfillment-实际目录名
```

### 试用订单履约改进版

[改进版](examples/fulfillment/src/)单独维护，支持筛选订单、预填退货信息，并从同一数据库快照读取库存、订单和退货单。在仓库根目录运行 `make fulfillment-example` 生成 `dist/fulfillment-example/fulfillment-compose.zip`。模型交付目录中也有同名的 Compose 包，解压时请使用不同目录。

解压所选包，在解压出的 `fulfillment-compose` 目录运行以下命令。首次构建需要联网下载镜像和依赖。请先检查代码，只运行可信的包。

```bash
docker compose up --build -d --wait
```

打开[拾单 · 订单履约](http://127.0.0.1:18085)，按包内说明入库、下单、发货和退货。端口占用时可在启动命令前加 `FULFILLMENT_PORT=18086`，再改用该端口访问。示例仅供本机使用，无生产身份验证，请只录入测试数据。运行 `docker compose down` 停止服务，同一份包的 Docker 卷会保留数据。

在仓库根目录运行 `make test-fulfillment-example` 可在临时 Compose 项目中验证改进版。安装相应浏览器后可用 `MADP_E2E_BROWSER=webkit make test-fulfillment-example` 复测。打包和测试改进版均不调用模型。

### 多仓调拨的单次开发验收

网页模板适合自行修改需求。自动验收使用[固定的接口和页面约定](scripts/live_delivery.py)。按上文准备模型配置、Docker 测试镜像和 Chromium，确保 Docker 能读写 `dist/live`。独立部署还使用 `nginx:1.27-alpine`，本机缺少时 Compose 会拉取。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 MADP_SMOKE_TIMEOUT_SECONDS=1200 make test-transfer-live
```

此命令会调用真实模型，可能计费。示例为较慢的模型预留每次最多 20 分钟。最多 12 次请求，包含重试，预算软上限为 100,000 Token。只允许本轮内自动重试和修复，禁止导入已有源码或手动重跑。

1. 新建隔离的 Nginx、FastAPI、PostgreSQL 和 Redis 四服务工作台。Chromium 填写需求并创建项目。脚本确认成果文件和执行记录为空，再由浏览器重新打开项目，点击一次「运行 Agent」。交付需通过至少 10 项 pytest 业务测试、模型审查和 Git 提交核对。
2. 关闭工作台测试栈，核对交付记录和 ZIP 的 SHA-256。用[独立部署配置](docker/delivery.compose.yml)从 ZIP 启动 Nginx 和双进程 FastAPI，使用空 SQLite 数据库。通过 HTTP 核对入库、调拨预留、收货、撤销、重复请求与库存不足时的回滚。Chromium 分别在 1280 和 390 像素宽度下操作页面并刷新核对。
3. 发起 5 批并发测试，每批 32 个请求。核对同单重复入库与预留只生效一次、8 个请求争取 5 件可用库存恰有 5 个成功、同单同时收货与撤销只进入一个终态。脚本分别在有待收货单时和并发测试后重建 API 容器，检查库存和单据是否保留。

查看命令打印的 `dist/live/compose-transfer-*/` 目录。检查 `evidence.json` 中的 `launch` 是否为 `chromium`、`workbench_verified` 是否为 `true`、`fresh_run` 是否记录初始文件和运行均为 0、启动 1 次。独立验收成功后还会写入 `transfer_checks`、`browser_verified` 和 `concurrent_transfers`。同目录保留 `delivery.zip`、`report.md`、工作台截图和交付页面截图。

验收通过后，脚本还会从原始 ZIP 的四个应用文件生成 `transfer-compose.zip`，并在验收记录里保存 `portable_sha256`。将该包解压到单独的目录即可试用，无需配置模型。首次构建需要联网下载镜像和平台测试环境使用的依赖。仅运行自己信任并已检查的代码。

```bash
cd transfer-compose
docker compose up --build -d --wait
```

访问 [本机调拨工作台](http://127.0.0.1:18083)，按包内说明操作。示例只监听本机地址，无生产身份验证，请使用测试数据。用 `docker compose down` 停止服务，库存和单据会留在以交付摘要区分的 Docker 卷中。

仅复验可信的本机交付包时，用实际输出目录替换下面的 `RUN_DIR`。该命令从空数据库重做第 2、3 步，更新验收记录和交付页面截图，无需模型密钥。

```bash
make verify-transfer RUN_DIR=dist/live/compose-transfer-实际目录名
```

### 活动预约与候补的单次开发验收

准备工作、模型调用限制和开发超时计算方式与多仓调拨相同。运行以下命令会调用真实模型，可能计费。

```bash
MADP_SMOKE_REPAIR_SECONDS=0 make test-booking-live
```

1. 四个工作台服务使用新的数据卷。脚本核对项目没有成果文件和执行记录，只启动一次项目。允许本轮内自动重试和修复，禁止手动重跑或导入失败项目的源码。生成的应用至少要通过 8 项 pytest 业务测试、模型审查和 Git 提交核对。
2. 工作台测试栈关闭后，脚本核对交付 ZIP 的 SHA-256，复用库存台账的[独立部署配置](docker/delivery.compose.yml)启动 Nginx 和双进程 FastAPI。通过 HTTP 检查跨场次隔离、候补顺序、取消后重新报名，以及重建 API 容器后数据和递补顺序是否保留。
3. Chromium 在桌面和 390 像素宽的视口中验证报名、重复提示、取消递补和刷新。之后进行 5 批并发测试，每批 12 人争取 3 个名额，再并发提交同名报名和重复取消，逐条核对名单与人数。

查看命令打印的 `dist/live/compose-booking-*/` 目录。核对 `evidence.json` 中的 `fresh_run`，初始文件数和执行记录数应为 0，启动次数应为 1。独立验收完成后还会写入 `booking_checks`、`browser_verified` 和 `concurrent_bookings`。同目录保留 `report.md`、`delivery.zip`、`desktop.png` 和 `mobile.png`。

仅复验可信的本机交付包时，执行 `make verify-booking RUN_DIR=dist/live/compose-booking-实际目录名`。命令检查单次启动记录和 ZIP 摘要，使用空数据库重做第 2、3 步，无需模型密钥。

### 库存台账的端到端验收

新建项目时可选择「库存台账」模板。若要自动核对接口、流水和浏览器操作，沿用上面的真实模型验收环境，执行 `make test-inventory-live`。该命令使用带有明确接口和页面约定的需求，最多调用模型 12 次，可能计费。还需准备 `nginx:1.27-alpine` 镜像（缺失时 Compose 会拉取），并允许 Docker 读写 `dist/live`。

1. 四个工作台服务完成开发，生成的项目必须通过至少 6 项 pytest 业务测试、模型审查和 Git 提交核对。PostgreSQL 保存平台数据，生成的应用独立使用 SQLite。
2. 工作台测试栈关闭后，脚本从交付 ZIP 重新提取源码，用另一套 Compose 启动双进程 FastAPI 和 Nginx。API 只连接内部网络，网页使用本机随机端口。独立请求验证严格整数校验、重复建档、低库存临界点、并发领用和失败回滚。强制重建 API 容器后，再次核对余额和流水并继续记账。
3. Chromium 在桌面和手机宽度下实际建档、入库、领用、筛选和刷新，核对超额领用提示和流水。最后再对 10 个商品逐个发起并发领用，每批 16 个请求争取 5 件库存，逐条核对流水和结余。脚本随后清理临时容器和数据库。报告、交付包、截图和验收记录保存在命令打印的 `dist/live/compose-inventory-*/` 目录中。

使用 `make verify-inventory RUN_DIR=dist/live/compose-inventory-实际目录名` 可对同一个交付包重新执行第 2、3 步，无需模型密钥。只对可信的本机交付目录执行。命令校验 ZIP 摘要，每次使用新数据库，成功后更新 `evidence.json` 和截图。

如果开发失败且已保存包含 `src/backend/app.py` 的 `unfinished.zip`，可执行 `make resume-inventory-live RUN_DIR=dist/live/compose-inventory-失败目录名`。这个命令会将原有后端源码和测试提供给模型，重新调用模型并可能计费。请先核对源码内容和模型地址。新项目只复制允许交付的后端文件，不复制前端、数据库、Git 历史或旧审查结果。全部角色重新执行，验收记录以 `starting_archive_sha256` 标明起始压缩包，保留原目录。

### 本机完整交付验收

1. 先完成 `make install` 和 Chromium 安装，确认 `docker info` 与 `docker buildx version` 均可用。macOS 上使用 Colima 时，确保当前 Docker 上下文对应正在运行的虚拟机，并向它共享仓库的 `workspace` 和 `dist/live` 两个目录（可写）。首次启动虚拟机前可用 `mkdir -p workspace dist/live` 创建目录。Docker 测试报告临时写在项目目录下，在测试后清理，不依赖虚拟机访问 macOS 私有临时目录。
2. 执行 `make test-docker` 构建本机镜像并执行隔离测试。通过后，在当前终端提供上文三项 `MADP_SMOKE_*` 模型配置，运行 `make test-live`。此命令会向模型发送示例需求及生成的代码，产生多次真实调用，可能计费。它不会使用现有项目数据或自动发布仓库。
3. 验收会创建独立 SQLite 数据库和项目工作区，调用平台的项目创建、运行、事件和交付 API。单并发执行需求分析、架构、前后端生成、Docker 测试、审查和 Git 提交。要求模型审查通过并至少通过 4 项业务测试。
4. 脚本核对 Git 提交和 ZIP，再在另一个无外网容器中对导出的折扣计算器执行 17 项独立接口检查，覆盖金额边界、半分进位及错误类型，包含易被自动转换的字符串、布尔值和浮点数。Chromium 使用生成的 HTML，通过请求拦截将计算请求交给 Docker 内的真实 FastAPI 应用，核对金额和手机宽度下的布局。无需对外开放端口。

每次运行的输出保存在 `dist/live/delivery-*/`。其中 `report.md` 为 Markdown 报告，`evidence.json` 为交付记录，`delivery.zip` 为成果，`mobile.png` 和 `desktop.png` 为浏览器截图。单独复验页面时可运行 `node frontend/scripts/check-live-delivery.mjs <验收输出目录>`。

更多资料见[系统架构](docs/architecture.md)、[可靠性与学习路线](docs/reliability-repairs.md)和[许可证](LICENSE)。
