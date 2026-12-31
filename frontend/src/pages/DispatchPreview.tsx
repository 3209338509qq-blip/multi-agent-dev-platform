import { useState } from "react";
import "./DispatchPreview.css";

const stops = ["锁舱", "收款", "改派", "首段收货", "二段收货", "签收"];
const headings = ["累计收款", "累计退款", "净收"];

// The preview mirrors the brief's A → B → A route. Loss only changes
// subsequent segments, never the charge for an already travelled segment.
function simulate(step: number, dryLoss: number, coldLoss: number) {
  const moved = step >= 2;
  const left = { dry: 3 - dryLoss, cold: 2 - coldLoss };
  const secondLoss = Math.min(1, left.cold);
  const units = left.dry + 2 * left.cold;
  const afterSecond = units - 2 * secondLoss;
  const lastStep = !units ? 3 : !afterSecond ? 4 : 5;
  const lost = lastStep < 5 && step >= lastStep;
  const charges = step === 0 ? 0 : moved ? 3640 : 3360;
  const start = { dry: 3, cold: 2 };
  const second = step >= 3 ? left : start;
  const third = step >= 4 ? { ...left, cold: left.cold - secondLoss } : second;
  const legs = [
    { truck: "A", from: 1, to: 2, rate: 100, ...start },
    { truck: moved ? "C" : "B", from: 2, to: 4, rate: moved ? 80 : 140, ...second },
    { truck: moved ? "B" : "A", from: 4, to: 5, rate: moved ? 140 : 100, ...third },
  ].map(s => ({ ...s, fee: s.rate * (s.to - s.from) * (s.dry + 2 * s.cold) }));
  const net = step === 0 ? 0 : legs.reduce((sum, leg) => sum + leg.fee, 0);
  const note = [
    "普货 3 箱、冷货 2 箱。冷货同时占用总容量和冷藏容量，按双倍基价计费。",
    "三段运费一次收齐。相邻路段可以复用同一车次的容量。",
    "第二段换到 C，退 840 分。第三段换到 B，补 280 分。",
    `剩普货 ${left.dry} 箱、冷货 ${left.cold} 箱。后两段合计退 ${(7 - units) * 300} 分。`,
    secondLoss ? "第二段收货时再损失 1 箱冷货。只退第三段运费 280 分。" : "没有冷货继续运输。第二段无损收货，第三段费用不变。",
    `最后一段无损收货。送达普货 ${left.dry} 箱、冷货 ${left.cold - secondLoss} 箱。`,
  ][step];
  return { legs, lastStep, note, lost, totals: [charges, charges - net, net] };
}

export default function DispatchPreview() {
  const [step, visit] = useState(0);
  const [dry, setDry] = useState(1);
  const [cold, setCold] = useState(1);
  const { legs, lastStep, note, lost, totals } = simulate(step, dry, cold);

  return <section className="scenario-preview dispatch-preview" aria-label="流程演练">
    <header><strong>流程演练</strong><span>模拟运单 · 单位为分</span></header>
    <div role="group" aria-label="选择步骤" className="scenario-steps">
      {stops.map((title, i) => <button type="button" key={title} disabled={i > lastStep}
        aria-pressed={step === i} onClick={() => visit(i)}>{title}</button>)}
    </div>
    <div aria-live="polite" aria-atomic="true">
      <ol className="dispatch-legs" aria-label="各段运费">
        {legs.map(({ from, to, truck, fee, dry, cold }, i) => <li key={from} data-complete={step >= i + 3 && fee > 0}>
          <span>{from} → {to} 站</span><strong>{truck}<i aria-hidden="true"> · </i><b>{fee} 分</b></strong>
          <span aria-label={`普货 ${dry} 箱，冷货 ${cold} 箱`}>普 {dry} · 冷 {cold}</span>
          <small>{!fee ? "已释放" : step >= i + 3 ? "已收货" : !step ? "已锁定" : "待发车"}</small>
        </li>)}
      </ol>
      <div className="scenario-detail"><strong>{lost ? "已全损" : stops[step]}</strong>
        {note}{lost && " 运单结束，后续运力已释放。"}</div>
      <dl>{headings.map((name, i) => <div key={name}><dt>{name}</dt><dd>{totals[i]}</dd></div>)}</dl>
    </div>
    <fieldset className="dispatch-loss">
      <legend>试算首段货损</legend>
      <label>普货<select value={dry} onChange={e => { setDry(Number(e.target.value)); visit(3); }}>
        {[0, 1, 2, 3].map(i => <option key={i} value={i}>{i} 箱</option>)}
      </select></label>
      <label>冷货<select value={cold} onChange={e => { setCold(Number(e.target.value)); visit(3); }}>
        {[0, 1, 2].map(i => <option key={i} value={i}>{i} 箱</option>)}
      </select></label>
      <button type="button" onClick={() => { setDry(1); setCold(1); visit(0); }}>重置</button>
    </fieldset>
    <small>仅用于试算，不修改需求或调用模型。</small>
  </section>;
}
