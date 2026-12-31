// Playwright serialises this function into the page. Scope each check to the
// order, ticket or receipt it belongs to, including repeated seats on one trip.
export const labels = { held: "已锁座", paid: "已收款", cancelled: "已取消", valid: "待乘车", locked: "已锁定",
  refunded: "已退款", used: "已乘车", released: "已释放", change: "改签", refund: "退程", board: "验票" };

export function visibleDesk({ trains, orders, actions, labels }) {
  function visible(el) {
    if (!(el instanceof HTMLElement) || !el.getClientRects().length || getComputedStyle(el).visibility !== "visible") return false;
    for (let node = el; node; node = node.parentElement) {
      if (getComputedStyle(node).opacity === "0") return false;
    }
    return true;
  }
  function shownText(el) {
    // innerText includes fully transparent text. A hidden amount must never
    // serve as evidence that the operator could see a debit or a refund.
    if (![...el.querySelectorAll("*")].some(n => getComputedStyle(n).opacity === "0")) return clean(el.innerText);
    function text(node) {
      if (node.nodeType === Node.TEXT_NODE) return node.nodeValue;
      return visible(node) ? [...node.childNodes].map(text).join(" ") : "";
    }
    return clean(text(el));
  }
  const clean = text => text.replace(/(\d)[,，](?=\d{3}(?!\d))/g, "$1").replace(/[−－]/g, "-").replace(/＋/g, "+");
  const includesNumber = (text, n) => new RegExp("(?:^|[^0-9.-])" + n + "(?![0-9.])").test(text.replace(/-\s+/g, "-"));
  function rows(id, data, key, check) {
    const list = document.getElementById(id);
    if (!data.length) return !!list;
    if (!visible(list)) return false;
    const candidates = [list, ...list.querySelectorAll("*")].filter(visible).map(shownText);
    return data.every(item => candidates.some(text => text.includes(item[key]) &&
      data.every(other => item === other || !text.includes(other[key])) && check(text, item)));
  }
  if (!rows("trains", trains, "code", (text, row) => includesNumber(text.replaceAll(row.code, ""), row.rate))) return false;
  if (!rows("actions", actions, "ref", (text, row) => {
    if (!text.includes(row.order) || !text.includes(labels[row.kind])) return false;
    const info = text.replaceAll(row.order, "").replaceAll(row.ref, "")
      .replace(/(?:版本号?|[Vv])[\s:：]*\d+/g, "").replace(/[AB][1-3]/g, "")
      .replace(/[1-5]\s*站?\s*(?:[-–—→~至]|->)\s*[1-5](?!\d)/g, "");
    const leg = /(?:第\s*(\d+)\s*段|段(?:序号|号)?[\s:：]*(\d+))/.exec(info);
    if (!leg || Number(leg[1] ?? leg[2]) !== row.leg) return false;
    const remaining = info.replace(leg[0], "");
    const amount = new RegExp("(?:^|[^\\d.])([+-]?)\\s*" + Math.abs(row.delta) + "(?![\\d.])");
    const match = remaining.match(amount);
    if (!match) return false;
    const debit = /退还|退款|应退|退差|减收/.test(remaining), credit = /补收|补差|应收|加收/.test(remaining);
    if (row.delta < 0) return !credit && match[1] !== "+" && (match[1] === "-" || debit);
    if (row.delta > 0) return !debit && match[1] !== "-" && (match[1] === "+" || credit);
    return true;
  })) return false;
  const cards = [...document.querySelectorAll("#orders [data-order]")].filter(visible);
  return orders.every(order => {
    const found = cards.filter(el => el.dataset.order === order.ref);
    if (found.length !== 1) return false;
    const card = found[0], text = shownText(card);
    if (!text.includes(order.ref) || !text.includes(labels[order.status])) return false;
    for (const [name, value] of [["收款", order.charged], ["退款", order.refunded], ["净收", order.net],
      ["(?:版本|[Vv])", order.version]]) {
      const field = new RegExp(name + "(?:金额|票款|号)?[：:\\s]*[vV]?\\s*([+-]?\\d+(?:\\.\\d+)?)");
      const result = text.match(field);
      if (!result || Number(result[1]) !== value) return false;
    }
    const lines = [...card.querySelectorAll("*")].filter(visible).map(shownText)
      .filter(line => (line.match(/[AB][1-3]/g) ?? []).length === 1);
    for (const ticket of order.tickets) {
      const { train, seat, start, end, state, price } = ticket;
      const interval = new RegExp("(^|\\D)" + start + "(?:[\\s号站]*)(?:→|➝|➜|至|到|[-~—–]|->|\\s)+[第\\s]*" + end + "(?!\\d)");
      if (!lines.some(line => line.includes(train) && line.includes(seat) && line.includes(labels[state]) &&
        interval.test(line.replaceAll(train, "").replaceAll(seat, "")) && includesNumber(line, price))) return false;
    }
    return ["pay", "cancel"].every(name => {
      const buttons = [...card.querySelectorAll("button[data-" + name + "]")];
      return order.status === "held" ? buttons.length === 1 && visible(buttons[0]) && !buttons[0].disabled &&
        buttons[0].dataset[name] === order.ref : !buttons.length;
    });
  });
}
