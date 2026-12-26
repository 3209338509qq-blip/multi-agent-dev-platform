import "./RunBudget.css";

export type Usage = { used: number; limit: number; estimated?: number };

const format = (value: number) => value.toLocaleString("zh-CN");

export default function RunBudget({ used, limit, estimated }: Usage) {
  const reached = limit > 0 && used >= limit;
  const reported = estimated === undefined ? undefined : used - estimated;
  const remaining = !limit ? "未设上限" : reached ? "已达到预算" : "剩余 " + format(limit - used);
  return (
    <details className="run-budget" data-reached={reached}>
      <summary>
        <span className="budget-caption">
          <span>本次运行 Token 用量 {format(used)}{limit > 0 && " / " + format(limit)}</span>
          {!!estimated && <span className="budget-estimate">{reported ? "含估算" : "估算值"}</span>}
          <span className="budget-balance">{remaining}</span>
        </span>
        {limit > 0 && <span className="budget-track" aria-hidden="true">
          <span style={{ width: Math.min(100, 100 * used / limit) + "%" }} />
        </span>}
      </summary>
      {estimated === undefined
        ? <p>这次记录没有区分上报与估算用量。</p>
        : <dl>
          <div><dt>服务商上报</dt><dd>{!reported && used > 0 ? "未提供" : format(reported ?? 0)}</dd></div>
          <div><dt>平台估算</dt><dd>{format(estimated)}</dd></div>
          {used > limit && limit > 0 && <div><dt>超出预算</dt><dd>{format(used - limit)}</dd></div>}
        </dl>}
      <p>按本次运行汇总。服务商未返回用量时按文本估算，实际计费以服务商记录为准。</p>
      {limit > 0 && <p>达到预算会停止新的模型请求，已经发出的请求仍可能产生用量。</p>}
    </details>
  );
}
