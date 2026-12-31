import assert from "node:assert/strict";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { dispatchScreen } from "../scripts/dispatch-screen.mjs";

test("a freight receipt must show this truck, cargo, order and signed amount together", async t => {
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  const state = {
    trucks: [{ code: "A", capacity: 10, cold_limit: 4, rate: 100 }],
    orders: [{ ref: "O1", version: 3, charged: 480, refunded: 180, net: 300, status: "paid",
      segments: [{ truck: "A", start: 1, end: 2, dry: 1, cold: 1, state: "moving", fee: 300 }] }],
    actions: [{ ref: "S1", order: "O1", kind: "send", leg: 1, delta: 0 },
      { ref: "M1", order: "O1", kind: "move", leg: 1, delta: -180 }],
  };
  const html = '<div id="trucks"><p>车次 A 总容量 10 箱 冷藏 4 箱 基价 100 分</p></div>' +
    '<section id="orders"><div data-order="O1">O1 已收款 版本 3 收款 480 分 退款 180 分 净收 300 分' +
    '<div data-leg="1">第 1 段 · 车次 A · 1 → 2 站 · 普货 1 箱 · 冷货 1 箱 · 段费 300 分 在途</div></div></section>' +
    '<section id="actions"><div data-action="S1">S1 运单 O1 发车 第 1 段 差价 0 分 货损普货 0 箱</div>' +
    '<div data-action="M1">M1 运单 O1 改派 第 1 段 差价 -180 分</div></section>';
  const check = async content => {
    await page.setContent(content);
    return page.evaluate(dispatchScreen, state);
  };
  assert.equal(await check(html), "");
  assert.equal(await check(html.replace("收款 480", "收款（分） 480").replace("-180", "退 180")), "");
  for (const [original, replacement] of [
    ["10 箱 冷藏 4", "4 箱 冷藏 10"], ["总容量 10", "总容量 100"], ["基价 100", "基价 -100"],
    ["车次 A", "车次 NA"], ["O1 已收款", "NO1 已收款"], ["在途", "已收货"], ["版本 3", "版本 13"],
    ["收款 480", "收款 180"], ["退款 180", "退款 480"], ["净收 300", "净收 0"],
    ["1 → 2", "2 → 1"], ["冷货 1", "冷货 2"], ["普货 1", "普货 0"], ["段费 300", "段费 -300"],
    ["运单 O1 发车", "运单 O3 发车"], ["差价 0", "差价 +90"], ["差价 -180", "差价 +180"],
    ["改派 第 1 段", "改派 第 2 段"], ["-180 分", "<b style='opacity:0'>-180 分</b>"],
    ["净收 300 分", "净收 <span hidden>300 分</span>"], ['data-action="S1"', 'data-action="M1"'],
    ["在途", '在途<button data-pay="O1">支付</button>'],
  ]) assert(await check(html.replace(original, replacement)), original + " => " + replacement);
});
