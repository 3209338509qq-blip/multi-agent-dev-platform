# 成果文件预览、编辑、恢复与下载

## 数据来源与接口

创建接口把项目写入 `Settings.workspace_root/projects/<project_id>`，数据库保存 `Project.workspace_path`。开发 Agent 在该目录的 `src/backend`、`src/frontend` 写入文件。默认配置为仓库根目录的 `workspace`；仓库已有的 `backend/workspace` 示例不会被自动当作其他项目的成果。

复用项目路由及数据库查询，不新增数据库表：

| GET 接口 | 返回 |
| --- | --- |
| `/api/projects/{id}/artifacts` | `{files: [{path, size}]}`，相对路径、字节数 |
| `/api/projects/{id}/artifacts/file?path=src/backend/app.py` | `{path, size, content, revision}`，UTF-8 文本和当前版本 |
| `/api/projects/{id}/artifacts/download?path=src/backend/app.py` | 当前磁盘上的单文件附件，保留原始字节 |
| `/api/projects/{id}/artifacts/download` | `application/zip` 附件，保留相对目录 |

前端详情页增加成果面板：进入时加载列表，手动刷新、选择文件、显示代码或错误、下载 ZIP。快速切换文件会丢弃过时的预览响应。默认以转义文本显示源码。HTML 可显式切换到独立沙箱预览，外部资源受限。全栈试跑会在本机执行生成后端，仅限可信项目。Vite 开发代理保留 `/api`，与 FastAPI 路由一致。

## 历史版本与差异

`/api/projects/{id}/deliveries/{seq}/diff?base_seq={较早的序号}` 先核对项目的成功交付记录，再比较两个 Git 文件清单。两个完整清单都会检查数量和大小限制，只有发生变化的路径才读取内容。同一份内容在单次请求中只读一次。若历史对象缺失，请先恢复对应 Git 历史再刷新。工作台不会用当前磁盘文件代替丢失的历史对象。

单文件补丁最多 64 KiB，一次响应中的补丁总量最多 512 KiB，均按 UTF-8 字节计算。超过预览上限或行数乘积超过 400 万时，仍会列出变更路径，省略补丁。可下载原文件自行比较。

## 在线编辑和恢复文件

- 编辑时，从工作区预览响应读取 `revision`。向 `PUT /api/projects/{id}/artifacts/file` 发送 `path`、`content` 和 `expected_revision`，最后一项填写刚才读取的版本。成功响应包含更新后的 `revision`，下一次保存使用新值。只能编辑已有、可预览的 UTF-8 文件。
- 恢复时，先从 `GET /api/projects/{id}/deliveries/{seq}/workspace-diff` 读取目标行的 `workspace_revision`。向 `POST /api/projects/{id}/deliveries/{seq}/restore-file` 发送 `path` 和 `expected_revision`，后者填写该行的值。只能恢复历史版本中存在的文件，可恢复二进制文件。
- 文件版本是原始字节的 SHA-256 小写十六进制摘要，换行符也参与计算。已删除文件用 `missing` 表示，区别于空文件。工作台始终提交版本。为兼容已有 API 客户端，仍接受省略版本的请求，这类请求无法检测查看后到发起请求前的变化。
- 冲突返回 HTTP 409，请保留草稿并重新读取文件或刷新差异。不要自动用新版本重试。运行中或项目正忙也可能返回 409，请查看响应的 `detail`。写入仅更新工作区，不修改历史 Git 提交。其他工具不受工作台的写入锁约束，请避免在同一时刻写入同一文件。

## 边界与限制

- 先查项目存在性（404），再核对数据库路径必须等于配置根目录下 `projects/<id>`。配置目录有路径别名时，也接受其规范路径下的同一项目。实际读取从规范根目录逐级打开。
- ID 仅允许字母、数字、下划线及连字符；拒绝绝对路径、空路径段、点目录、反斜线、NUL 与越界路径（403）。
- 从可信配置根目录逐级打开项目目录，目录及文件使用 `O_NOFOLLOW`、基于文件描述符读取；拒绝目录/文件符号链接和非普通文件（Linux/POSIX 后端）。
- 列表和 ZIP 排除隐藏文件/目录（含 `.agent`、`.git`、`.env`）、`node_modules`、`__pycache__`、`venv`、`dist`、`build` 以及密钥、证书、Python 字节码、常见 SQLite 数据文件、日志和具有多个硬链接的文件；预览不能直接绕过这些过滤。
- 最多 1000 文件、单文件 8 MiB、总量 32 MiB、目录深度 32；超过返回 413，整个列表/打包失败，不静默截断。ZIP 在内存中构建，放到线程池执行，读取时再次限制大小。
- 单文件预览上限 256 KiB（413），非 UTF-8 或含 NUL 内容返回 415。可以单独下载二进制或超过预览上限的文件，单文件最多 8 MiB。下载接口省略 `path` 时返回 ZIP，传入空路径会被拒绝。
- 存在但为空的项目返回空列表/有效空 ZIP；前端空列表时禁用下载。不存在的工作区返回 404。
- 运行中也可读取，显示当前磁盘内容；并非一致性快照或质量验收结果。并发改写/删除可能使本次请求失败，用户可刷新重试。
- 沿用平台现有访问控制；本次未新增用户认证与项目所有权系统。过滤不等于完整密钥识别：普通源码内的秘密仍可能随成果导出。

## 历史版本

「成果文件」读取当前工作区。「交付记录」按本地 Git 提交读取文件。即使下一轮迭代失败，也可以下载之前成功交付的版本。下载和对比都不会切换分支或覆盖当前文件。

- `GET /api/projects/{id}/deliveries/{seq}/artifacts` 列出指定交付的路径和字节数。只读取 Git 文件清单。
- `GET /api/projects/{id}/deliveries/{seq}/artifacts/file?path=src/frontend/index.html` 预览指定文件，大小和格式限制同工作区。历史文件只读，不返回工作区版本。历史 HTML 可在浏览器沙箱预览，本地试跑始终使用当前工作区。
- `GET /api/projects/{id}/deliveries/{seq}/download` 下载指定交付的 ZIP。传入 `?path=src/frontend/index.html` 时只下载该文件。路径必须与交付文件清单中的一项完全匹配，缺失时返回 404，不会改读工作区。
- `GET /api/projects/{id}/deliveries/{seq}/diff?base_seq={earlier}` 返回新增、删除和修改的文件。省略基准时视为空目录。
- `GET /api/projects/{id}/deliveries/{seq}/workspace-diff` 将指定交付与当前工作区对比。选择「对比工作区」后，绿色新增行来自当前磁盘，红色删除行来自该次交付。再次编辑后点击「刷新差异」。工作区按成果下载规则过滤，运行期间文件可能继续变化。
- 展开变更项即可下载对应文件。新增项只提供新版，删除项只提供旧版，修改项同时提供两侧。点击「下载工作区文件」读取点击时磁盘上的内容。页面下载的历史文件名带运行序号，如 `run-2-index.html`。单文件响应使用 `application/octet-stream`，禁用缓存和内容类型嗅探。
- 编号取自同一项目的 `project_completed` 事件序号，不能填运行次数或任意 Git 引用。找不到记录返回 404，提交缺失或不可读返回 409。
- 历史版本沿用成果路径过滤和文件数量、大小限制，跳过符号链接和子模块。Git 不保存硬链接信息，新交付会在暂存前检查可导出文件的硬链接。旧提交的来源仍需自行核对。
- 二进制文件只显示变更状态。任一版本超过 256 KiB、双方行数乘积超过 400 万或对比总额度用完时跳过正文。每个文件最多展示 65,536 个差异字符，每次请求累计最多 524,288 个字符。完整内容可通过单文件或 ZIP 下载获取。

## 从一次交付新建项目

如果要在旧版上尝试另一条开发路线，在「交付记录」中选择「从此版本新建项目」。填写要保留的功能和新需求，点击「创建并打开副本」。副本处于规划状态，只有一个待执行的需求分析任务。检查文件后再点击「运行 Agent」。新项目的来源链接可跳回原项目，删除原项目后副本文件仍然可用。

`POST /api/projects/{id}/deliveries/{seq}/fork` 只接受新名称和新需求。例如：

```json
{"name":"词汇练习 · 听写版","requirement":"保留现有词库和错题本，增加听写练习。"}
```

- 响应为 201 和新项目，`config.forked_from` 记录来源项目 ID、交付事件序号和 Git 提交。服务端只读取该项目成功交付对应的本地 Git 对象。
- 复制范围与该版本 ZIP 一致，包括二进制文件和空文件。不会复制当前未提交的改动、Git 历史、隐藏文件、平台的原项目配置、运行记录或 GitHub 关联。文件按新工作区的默认权限创建。
- 副本拥有独立的工作区。创建时不调用模型或执行源码。若没有可复制文件、项目目录已存在或复制失败，返回 409。复制失败时清理新建目录，原工作区不受影响。

## GitHub 发布

`POST /api/projects/{id}/publish-github` 仅接受当前状态为已交付的项目。发布读取最近成功交付对应的提交，之后手动修改的文件不会随之上传。只有缺少交付数据的旧项目才读取当前工作区。已有交付数据但提交丢失时，发布会停止。

平台在临时仓库创建单次提交，使用本机已登录的 GitHub CLI 推送，不上传工作区 Git 历史。发布期间该项目无法同时迭代或删除。发布前请检查对应 ZIP 中是否有凭据或个人数据。

## 相关代码

- `backend/app/api/projects.py` 提供成果、历史版本和发布接口。
- `backend/app/services/artifacts.py` 负责路径过滤、工作区读取和打包，`deliveries.py` 读取交付提交并计算差异。
- `backend/tests/test_artifacts.py` 和 `test_deliveries.py` 覆盖工作区和真实 Git 仓库。
- `frontend/src/pages/ProjectArtifacts.tsx` 和 `DeliveryHistory.tsx` 分别展示当前成果和历史交付。
