// Executed in the delivery page. Never use the text of a different order
// or a hidden receipt as proof that a particular amount is on screen.
export function dispatchScreen({ trucks, orders, actions }) {
  const labels = { held: "已锁舱", cancelled: "已取消", paid: "已收款", lost: "已全损", delivered: "已送达",
    locked: "已锁定", ready: "待发车", moving: "在途", received: "已收货", released: "已释放",
    send: "发车", receive: "收货", move: "改派" };
  function visible(el) {
    if (!el?.getClientRects().length || getComputedStyle(el).visibility !== "visible") return false;
    for (let node = el; node; node = node.parentElement) if (getComputedStyle(node).opacity === "0") return false;
    return true;
  }
  const clean = text => text.replace(/(\d)[,，](?=\d{3}(?!\d))/g, "$1").replace(/[−－]/g, "-")
    .replace(/＋/g, "+").replace(/\s+/g, " ");
  function shown(el) {
    if (!visible(el)) return "";
    if (![...el.querySelectorAll("*")].some(n => getComputedStyle(n).opacity === "0")) return clean(el.innerText);
    const read = n => n.nodeType === Node.TEXT_NODE ? n.nodeValue : visible(n) ? [...n.childNodes].map(read).join(" ") : "";
    return clean(read(el));
  }
  const id = (text, key) => new RegExp("(?:^|[^A-Z0-9])" + key + "(?![A-Z0-9])").test(text);
  function numbers(text, expected) {
    const digits = [...text.matchAll(/\d+(?:\.\d+)?/g)].map(m => Number(m[0]));
    for (const value of expected) {
      const i = digits.indexOf(value);
      if (i < 0) return false;
      digits.splice(i, 1);
    }
    return true;
  }
  function field(text, name, amount) {
    const re = new RegExp("(?:" + name + ")(?:金额|运费|箱数|号|量)?(?:[（(][分箱][)）])?[：:\\s]*[vV]?\\s*([+-]?\\d+(?:\\.\\d+)?)");
    const result = text.match(re);
    return !!result && Number(result[1]) === amount;
  }
  for (const name of ["trucks", "orders", "actions"]) if (!document.getElementById(name)) return "缺少 #" + name;
  const vehicles = [...document.querySelectorAll("#trucks, #trucks *")].filter(visible).map(shown);
  for (const row of trucks) {
    if (!vehicles.some(text => id(text, row.code) && trucks.every(t => t === row || !id(text, t.code)) &&
        field(text, "总容量|总运力|容量", row.capacity) && field(text, "冷藏容量|冷藏上限|冷藏|冷货", row.cold_limit)
        && field(text, "基价|费率|单价", row.rate))) return "车次 " + row.code;
  }

  const cards = [...document.querySelectorAll("#orders [data-order]")].filter(visible);
  if (cards.length !== orders.length) return "运单数量";
  for (const order of orders) {
    const card = cards.find(node => node.dataset.order === order.ref);
    const text = shown(card);
    if (!id(text, order.ref) || !text.includes(labels[order.status])) return "运单状态 " + order.ref;
    for (const [name, value] of [["收款|已收|累计收取", order.charged], ["退款|已退|累计退还", order.refunded],
      ["净收|净额", order.net], ["版本|[Vv]", order.version]]) {
      if (!field(text, name, value)) return order.ref + " " + name + " 应为 " + value;
    }
    const lines = [...card.querySelectorAll("[data-leg]")].filter(visible);
    if (lines.length !== order.segments.length) return order.ref + " 行程段数量";
    for (const [i, s] of order.segments.entries()) {
      const line = shown(lines.find(node => node.dataset.leg === String(i + 1)));
      const route = new RegExp("(^|\\D)" + s.start + "[\\s号站]*(?:→|➝|➜|至|到|[-~—–]|->|\\s)+[第\\s]*" + s.end + "(?!\\d)");
      const rest = line.replaceAll(s.truck, "").replace(/第\s*\d+\s*段/, "");
      if (!id(line, s.truck) || !line.includes(labels[s.state]) || !route.test(rest) ||
          !numbers(rest, [s.start, s.end, s.dry, s.cold, s.fee])) return order.ref + " 第 " + (i + 1) + " 段";
      if (!field(line, "普货|普通货|干货", s.dry)) return order.ref + " 普货数量";
      if (!field(line, "冷货|冷藏货", s.cold)) return order.ref + " 冷货数量";
      if (!field(line, "段费|运费|段价", s.fee)) return order.ref + " 段费";
    }
    for (const kind of ["pay", "cancel"]) {
      const buttons = [...card.querySelectorAll("button[data-" + kind + "]")];
      if (order.status === "held" ? buttons.length !== 1 || !visible(buttons[0]) || buttons[0].disabled ||
          buttons[0].dataset[kind] !== order.ref : buttons.length !== 0) return order.ref + " " + kind;
    }
  }
  const slips = [...document.querySelectorAll("#actions [data-action]")].filter(visible);
  if (slips.length !== actions.length) return "流水数量";
  for (const a of actions) {
    const text = shown(slips.find(row => row.dataset.action === a.ref));
    if (!id(text, a.order) || !id(text, a.ref) || !text.includes(labels[a.kind])) return "流水 " + a.ref;
    const info = text.replaceAll(a.order, "").replaceAll(a.ref, "");
    const position = /(?:第\s*(\d+)\s*段|段(?:序号|号)?[\s:：]*(\d+)|(\d+)\s*段)/.exec(info);
    if (!position || Number(position[1] ?? position[2] ?? position[3]) !== a.leg) return "流水段号 " + a.ref;
    const remaining = info.replace(position[0], "");
    const match = remaining.match(/(?:差价|价差)(?:[（(]分[)）])?\s*[:：]?\s*(?:退还|退款|应退|退差|减收|退|补收|补差|应收|加收|补)?\s*([+-]?)\s*(\d+)\s*分/);
    if (!match || Number(match[2]) !== Math.abs(a.delta)) return "差价 " + a.ref;
    const refund = /退还|退款|应退|退差|减收|退\s*\d/.test(match[0]);
    const debit = /补收|补差|应收|加收|补\s*\d/.test(match[0]);
    if (a.delta < 0 && (debit || match[1] === "+" || (match[1] !== "-" && !refund))) return "退款 " + a.ref;
    if (a.delta > 0 && (refund || match[1] === "-" || (match[1] !== "+" && !debit))) return "加收 " + a.ref;
  }
  return "";
}
