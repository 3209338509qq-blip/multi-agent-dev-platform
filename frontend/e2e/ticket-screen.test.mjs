import assert from "node:assert/strict";
import test from "node:test";
import { browserType } from "./browser.mjs";
import { labels, visibleDesk } from "../scripts/ticket-screen.mjs";

test("ticket acceptance ties money and status to the correct role and seat", async t => {
  const browser = await browserType.launch();
  t.after(() => browser.close());
  const page = await browser.newPage();
  const state = {
    labels, shows: [{ code: "EVE", base: 1000 }],
    orders: [{ ref: "SALE", show: "EVE", status: "paid", charged: 6000, refunded: 3000, net: 3000,
      tickets: [{ seat: "B1", price: 2000, state: "refunded" }, { seat: "A1", price: 3000, state: "used" }] }],
    actions: [{ ref: "BACK", order: "SALE", kind: "refund", seat: "B1", target: "", delta: -2000 }],
  };
  const html = '<div id="shows">场次 EVE 基价 1000</div><div id="orders"><article data-order="SALE">' +
    'SALE · EVE 已收款 <span>B1 2000 分 已退票</span> <span>A1 3000 分 已入场</span>' +
    '收款 6000 退款 3000 净收 3000 分</article></div><div id="actions">BACK 退票 SALE B1 -2000 分</div>';
  await page.setContent(html);
  assert(await page.evaluate(visibleDesk, state));
  for (const broken of [
    html.replace("收款 6000 退款 3000", "收款 3000 退款 6000"),
    html.replace("B1 2000 分 已退票", "B1 2000 分 已入场").replace("A1 3000 分 已入场", "A1 3000 分 已退票"),
    html.replace("-2000", "+2000"),
    html.replace("B1 2000", "B1 3000").replace("A1 3000", "A1 2000"),
    html.replace("净收 3000", "净收 0"),
  ]) {
    await page.setContent(broken);
    assert.equal(await page.evaluate(visibleDesk, state), false, broken);
  }
});
