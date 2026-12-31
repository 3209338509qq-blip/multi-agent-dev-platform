import { useState } from "react";
import type { Preset } from "../templates/presets";
import DispatchPreview from "./DispatchPreview";
import "./ScenarioPreview.css";

// Local examples from the acceptance cases, independent of the editable brief.
type Featured = Extract<Preset, { flow: readonly string[] }>;
type Triple<T> = readonly [T, T, T];
type Scenario = {
  unit: string;
  measures: Triple<string>;
  steps: readonly [string, string, Triple<number>][];
};
const scenarios: Record<Exclude<Featured["icon"], "truck">, Scenario> = {
  train: {
    unit: "分",
    measures: ["累计收款", "累计退款", "净收"],
    steps: [
      ["联程", "联订 1 到 3 站、3 到 4 站、4 到 5 站，三段共 3100 分。", [0, 0, 0]],
      ["收款", "一次支付三段票价。相邻区间可复用同车同座。", [3100, 0, 3100]],
      ["退差价", "第 2 段由 G2 的 A2 改为 G1 的 A1，退回 600 分。", [3100, 600, 2500]],
      ["补差价", "第 1 段由 G1 的 B1 改为 G2 的 B3，补收 600 分。", [3700, 600, 3100]],
      ["验票", "第 1 段已乘车。不能再改签这段，仍能退后两段。", [3700, 600, 3100]],
      ["退程", "从第 2 段起退程，两段共退 1500 分。只收已乘车的票款。", [3700, 2100, 1600]],
    ],
  },
  ticket: {
    unit: "分",
    measures: ["累计收款", "累计退款", "净收"],
    steps: [
      ["锁座", "锁定 A1 和 C1。两张票合计 4000 分，尚未收款。", [0, 0, 0]],
      ["收款", "一次收齐 4000 分，两张票都可以入场。", [4000, 0, 4000]],
      ["退差价", "A1 换到 B1，退回 1000 分。A1 重新开放。", [4000, 1000, 3000]],
      ["补差价", "C1 换到空出的 A1，补收 2000 分。", [6000, 1000, 5000]],
      ["退票", "退掉 B1，退回 2000 分。A1 仍可入场。", [6000, 3000, 3000]],
      ["核销", "持 A1 入场。已核销的票不能再换座或退款。", [6000, 3000, 3000]],
    ],
  },
  camera: {
    unit: "分",
    measures: ["租金报价", "占用押金", "已退押金"],
    steps: [
      ["预订", "相机和麦克风合租 3 天，每天共 1500 分。", [4500, 0, 0]],
      ["领用", "一起领用两件设备，分别收取 5000 和 2000 分押金。", [4500, 7000, 0]],
      ["归还", "先还相机，扣除 250 分后退押金 4750 分。", [4500, 2000, 4750]],
      ["结清", "麦克风完好归还，再退 2000 分。押金结清。", [4500, 0, 6750]],
    ],
  },
  box: {
    unit: "件",
    measures: ["A 可用", "B 可用", "整单预留"],
    steps: [
      ["入库", "商品 A 入库 10 件，商品 B 入库 4 件。", [10, 4, 0]],
      ["预留", "一单预留 A 6 件、B 3 件。可用量减少，在库量不变。", [4, 1, 9]],
      ["发货", "两种商品一起发货，同时扣减在库量和预留量。", [4, 1, 0]],
      ["退货", "退回 2 件 A，库存恢复到 6 件。订单标记为部分退货。", [6, 1, 0]],
    ],
  },
};

export default function ScenarioPreview({ preset }: { preset: Featured }) {
  const [position, select] = useState(0);
  if (preset.icon === "truck") return <DispatchPreview />;
  const { measures, steps, unit } = scenarios[preset.icon];
  const [name, detail, values] = steps[position];
  return (
    <section className="scenario-preview" aria-label="流程演练">
      <header><strong>流程演练</strong><span>示例数据 · 单位为{unit}</span></header>
      <div role="group" aria-label="选择步骤" className="scenario-steps">
        {steps.map(([title], i) => (
          <button type="button" key={title} aria-pressed={i === position} onClick={() => select(i)}>
            <span aria-hidden="true">{i + 1}</span>{title}
          </button>
        ))}
      </div>
      <div aria-live="polite" aria-atomic="true">
        <div className="scenario-detail"><strong>{name}</strong>{detail}</div>
        <dl>{measures.map((label, i) => <div key={label}><dt>{label}</dt><dd>{values[i]}</dd></div>)}</dl>
      </div>
    </section>
  );
}
