# 光幕 · 演出票务

小剧场的售票与入场演示。每个场次有 18 个座位，A、B、C 排分别按基价的 3 倍、2 倍、1 倍售票。金额单位是分，只模拟记账。没有身份认证、实际支付或锁座过期机制，请在本机使用测试数据。

这是单独维护的示例。工作台的[演出票务模板](../../frontend/src/templates/ticket.json)提供业务需求。[真实模型验收](../../README.md#演出票务的单次开发验收)从空项目生成代码，不会把本示例交给模型。

## 本机启动

需要 uv、Docker 和 Compose。首次构建需要下载依赖。在仓库根目录运行以下命令。

```bash
make ticket-example
cd dist/ticket-example
unzip ticket-compose.zip
cd ticket-compose
docker compose up --build -d --wait
```

打开[售票台](http://127.0.0.1:18089/)。端口占用时，在启动命令前加 `TICKET_PORT=18090` 并访问对应端口。用 `docker compose down` 停止，SQLite 账本留在数据卷中。

## 复核一笔订单

先创建场次 S1，基价填 1000。点选 A1 和 C1，订单号填 O1。试用已有账本时，换用一组未使用的编号。下表给出每步完成后该订单的金额。

| 操作 | 累计收款 | 累计退款 | 净收 |
| --- | ---: | ---: | ---: |
| 锁座，另一单不能再锁 A1 | 0 | 0 | 0 |
| 订单 O1 收款 | 4000 | 0 | 4000 |
| 点 A1 的「办理」，流水 M1 换到 B1 | 4000 | 1000 | 3000 |
| 用 M2 将 C1 换到刚空出的 A1 | 6000 | 1000 | 5000 |
| 用 R1 退掉 B1 | 6000 | 3000 | 3000 |
| 用 G1 核销 A1，再试退票，应被拒绝 | 6000 | 3000 | 3000 |

点击已占用的座位可以找到订单。订单内保留原始选座顺序，换座只改对应票的当前座位和票价。已核销的票仍占用座位。净收应等于所有可入场和已入场票的当前票价之和。

- 成功提交后列表读取失败，点「重新读取」只会查询账本。结果未知时，先按原编号核对，需要重试就保持原编号和原内容。
- 两个窗口同时操作时，同一订单的另一张票可能换到旧座位。示例页面通过 `X-Original-Seat` 携带选中票的原始座号。服务端核对失败会拒绝操作，刷新后需重新选择票。直接调用接口且省略这个可选请求头时，只按订单和当前座号匹配。

## 独立验收

在仓库根目录安装前端依赖与 Playwright 浏览器，然后运行以下命令。每次都启动独立的临时服务，验收会生成模拟订单。不要把测试脚本指向需要保留的账本。

```bash
make test-ticket-example
MADP_E2E_BROWSER=webkit make test-ticket-example
```

脚本从 ZIP 构建应用，执行[接口测试](src/backend/tests/test_app.py)、[独立业务和并发验证](../../scripts/verify_ticket.py)、[浏览器业务流程](../../frontend/scripts/check-ticket.mjs)和[选座与故障恢复检查](../../frontend/scripts/check-ticket-ux.mjs)。验收还会重建两次 API 容器，核对重启后的订单、票价和流水。

在 `dist/ticket-example/checks/<包摘要前12位>/<浏览器>/` 查看截图和 `verified.json`，或直接打开其中的 `ticket-replay-chromium.html` 或 `ticket-replay-webkit.html` 离线回看桌面和手机宽度下的 40 步操作。
