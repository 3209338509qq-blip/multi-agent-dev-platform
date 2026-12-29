import assert from "node:assert/strict";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { labels, visibleDesk } from "../scripts/rail-screen.mjs";

test("the rail verifier binds each seat to its interval, balance, version and signed entry", async t => {
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  const state = {
    labels, trains: [{ code: "G1", rate: 500 }],
    orders: [{ ref: "SALE", status: "paid", version: 3, charged: 1500, refunded: 500, net: 1000, tickets: [
      { train: "G1", seat: "B1", start: 1, end: 3, price: 1000, state: "used" },
      { train: "G1", seat: "B1", start: 4, end: 5, price: 500, state: "refunded" },
    ] }],
    actions: [{ ref: "BACK", order: "SALE", kind: "refund", leg: 2, delta: -500 }],
  };
  const html = '<div id="trains">车次 G1 基价 500</div><div id="orders"><article data-order="SALE">' +
    'SALE · 已收款 版本 3 <p>G1 B1 1站至3站 1,000 分 已乘车</p> <p>G1 B1 4 → 5 站 500 分 已退款</p>' +
    '收款 1500 退款 500 净收 1000 分</article></div><div id="actions">BACK 退程 SALE 第2段 -500 分</div>';
  await page.setContent(html);
  assert(await page.evaluate(visibleDesk, state));
  for (const broken of [
    html.replace("版本 3", "版本 13"),
    html.replace("收款 1500 退款 500", "收款 500 退款 1500"),
    html.replace("1站至3站", "1站至4站"),
    html.replace("4 → 5", "5 → 4"),
    html.replace("已乘车", "已退款"),
    html.replace("500 分 已退款", "1500 分 已退款"),
    html.replace("500 分 已退款", "−500 分 已退款"),
    html.replace("基价 500", "基价 - 500"),
    html.replace("净收 1000", "净收 0"),
    html.replace("-500", "+500"),
    html.replace("-500", "3-4 500"),
    html.replace("-500", '<span style="opacity:0">-500</span>'),
    html.replace("BACK 退程 SALE 第2段 -500 分", '<div style="opacity:0"><p>BACK 退程 SALE 第2段 -500 分</p></div>'),
    html.replace("第2段", "第1段 版本 2"),
    html.replace("第2段", "第1段"),
    html.replace('data-order="SALE"', 'data-order="OTHER"'),
    html.replace("</article>", '<button hidden data-pay="SALE">收款</button></article>'),
  ]) {
    await page.setContent(broken);
    assert.equal(await page.evaluate(visibleDesk, state), false, broken);
  }
  state.actions[0] = { ...state.actions[0], kind: "change", delta: 500 };
  for (const [amount, expected] of [["+500", true], ["补收 500", true], ["应退 500", false], ["－500", false]]) {
    await page.setContent(html.replace("退程", "改签").replace("-500", amount));
    assert.equal(await page.evaluate(visibleDesk, state), expected, amount);
  }
});
