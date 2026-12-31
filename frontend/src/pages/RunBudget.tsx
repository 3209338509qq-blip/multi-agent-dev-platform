import { ROLES } from "../components/taskGraph";
import type { Usage } from "./runTimeline";
import "./RunBudget.css";
import { offlineDemo } from "../workbenchMode";

const format = (value: number) => value.toLocaleString("zh-CN");

export default function RunBudget({ used, limit, estimated, roles, startSeq, onInspect, onSettings }: Usage & {
  onInspect: (seq: number) => void; onSettings?: () => void;
}) {
  const reached = limit > 0 && used >= limit;
  if (offlineDemo) return null;
  const reported = estimated === undefined ? undefined : used - estimated;
  const remaining = !limit ? "未设上限" : used > limit ? "超出预算 " + format(used - limit)
    : reached ? "已达到预算" : "剩余 " + format(limit - used);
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
      {roles && <ul className="budget-roles" aria-label="本次运行各角色用量">
        {roles.map(row => (
          <li key={row.role}>
            <span>{ROLES[row.role]?.name ?? row.role}{row.attempts > 1 && ` · ${row.attempts} 次`}</span>
            <span className="budget-meter" aria-hidden="true">
              <span style={{ width: 100 * row.reported / used + "%" }} />
              <span style={{ width: 100 * row.estimated / used + "%" }} />
            </span>
            <span className="budget-counts">
              {!!row.reported && <span>上报 {format(row.reported)}</span>}
              {!!row.estimated && <span>估算 {format(row.estimated)}</span>}
            </span>
          </li>
        ))}
      </ul>}
      <p>本次运行包含失败和重试的用量。服务商未返回用量时按文本估算，实际计费以服务商记录为准。</p>
      {limit > 0 && <p>预算是软上限。达到预算会停止新的模型请求，已经发出的请求仍可能产生用量。</p>}
      {(startSeq || (reached && onSettings)) && <div className="budget-actions">
        {startSeq && <button type="button" className="button compact"
          onClick={() => onInspect(startSeq)}>查看本次执行记录</button>}
        {reached && onSettings && <button type="button" className="button compact"
          onClick={onSettings}>查看运行设置</button>}
      </div>}
    </details>
  );
}
