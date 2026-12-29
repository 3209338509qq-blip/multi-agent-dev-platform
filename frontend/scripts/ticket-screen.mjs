// Runs inside the page. Only visible values attached to the right order and ticket count.
export const labels = { held: "已锁座", paid: "已收款", cancelled: "已取消", valid: "可入场", locked: "已锁定",
  refunded: "已退票", used: "已入场", released: "已释放", move: "换座", refund: "退票", check: "核销" };

export function visibleDesk({ shows, orders, actions, labels }) {
  const visible = el => el instanceof HTMLElement && el.getClientRects().length &&
    getComputedStyle(el).visibility === "visible";
  const amounts = (text, expected) => {
    const numbers = (text.replace(/\b[ABC][1-6]\b/g, " ").replace(/(\d),(?=\d{3}(?!\d))/g, "$1")
      .replaceAll("−", "-").match(/-?\d+(?:\.\d+)?/g) ?? []).map(Number);
    return expected.every(n => {
      const i = numbers.indexOf(n);
      if (i < 0) return false;
      numbers.splice(i, 1);
      return true;
    });
  };
  function list(id, rows, key, verify) {
    const container = document.getElementById(id);
    if (!rows.length) return !!container;
    if (!visible(container)) return false;
    const candidates = [container, ...container.querySelectorAll("*")].filter(visible);
    return rows.every(row => candidates.some(node => {
      const text = node.innerText;
      return text.includes(row[key]) && !rows.some(x => x !== row && text.includes(x[key])) && verify(text, row);
    }));
  }
  if (!list("shows", shows, "code", (text, row) => amounts(text, [row.base]))) return false;
  if (!list("actions", actions, "ref", (text, row) => {
    if (![row.order, labels[row.kind], row.seat, row.target].every(v => text.includes(v))) return false;
    if (row.kind === "move" && text.indexOf(row.seat) > text.indexOf(row.target)) return false;
    if (amounts(text, [row.delta])) return true;
    // The action label 退票 alone does not make a positive amount a refund.
    return row.delta < 0 && !/[+＋]\s*\d/.test(text) && /退还|退款|应退|退差|减收/.test(text) &&
      amounts(text, [-row.delta]);
  })) return false;
  const cards = [...document.querySelectorAll("#orders [data-order]")].filter(visible);
  return orders.every(order => {
    const matches = cards.filter(n => n.dataset.order === order.ref);
    if (matches.length !== 1) return false;
    const card = matches[0], text = card.innerText;
    if (![order.ref, order.show, labels[order.status]].every(v => text.includes(v))) return false;
    const money = text.replace(/(\d),(?=\d{3}(?!\d))/g, "$1");
    for (const [name, value] of [["收款", order.charged], ["退款", order.refunded], ["净收", order.net]]) {
      const amount = money.match(new RegExp(name + "(?:金额|票款)?[：:\\s]*([+-]?\\d+(?:\\.\\d+)?)"));
      if (!amount || Number(amount[1]) !== value) return false;
    }
    const rows = [...card.querySelectorAll("*")].filter(visible).map(el => el.innerText)
      .filter(value => (value.match(/[ABC][1-6]/g) ?? []).length === 1);
    for (const t of order.tickets) {
      if (!rows.some(value => value.includes(t.seat) && value.includes(labels[t.state]) &&
        amounts(value, [t.price]))) return false;
    }
    return ["pay", "cancel"].every(name => {
      const buttons = [...card.querySelectorAll("button[data-" + name + "]")].filter(visible);
      return order.status === "held" ? buttons.length === 1 && !buttons[0].disabled &&
        buttons[0].dataset[name] === order.ref : !buttons.length;
    });
  });
}
