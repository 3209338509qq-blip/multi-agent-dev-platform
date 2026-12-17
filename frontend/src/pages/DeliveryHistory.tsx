import type { Event, Project } from "../api";
import { projectStatus } from "../status";

type Evidence = {
  iteration?: number;
  repairs?: number;
  failure?: string;
  tests?: { passed?: number; total?: number; smoke_only?: boolean; report_valid?: boolean; sandbox?: string };
  verdict?: string;
  commit?: string;
  files?: string[];
};

function records(events: Event[]) {
  const rows: { start?: Event; end?: Event }[] = [];
  let pending: Event | undefined;
  for (const event of events) {
    if (event.type === "project_started") pending = event;
    if (["project_completed", "project_failed", "project_cancelled"].includes(event.type)) {
      rows.push({ start: pending, end: event });
      pending = undefined;
    }
  }
  if (pending) rows.push({ start: pending });
  return rows.reverse();
}

export default function DeliveryHistory({ events, project }: { events: Event[]; project: Project }) {
  const rows = records(events);
  const iterations = Array.isArray(project.config.iterations) ? project.config.iterations : [];
  return <section className="panel deliveries" aria-label="交付记录">
    <div className="section-head"><h2>交付记录</h2><span className="subtle">按运行时间倒序</span></div>
    {!rows.length && <p className="empty">暂无记录。运行项目后，可在这里对照每次测试和交付结果。</p>}
    {rows.map(({ start, end }, index) => {
      const data = end?.payload;
      const summary = data?.delivery as Evidence | undefined;
      const test = summary?.tests;
      const status = end ? end.type.slice("project_".length) : project.status;
      const round = summary?.iteration;
      const feedback = round ? iterations[round - 1]?.feedback : undefined;
      const failure = summary?.failure || data?.reason;
      const date = start?.ts ?? end?.ts;
      const seconds = start && end && (Date.parse(end.ts) - Date.parse(start.ts)) / 1000;
      const paths = Array.isArray(summary?.files) ? summary.files : [];
      return <article key={start?.seq ?? end?.seq} className="delivery">
        <div className="delivery-title">
          <strong>第 {rows.length - index} 次运行{round ? " · 迭代 #" + round : ""}</strong>
          <span className="status-pill" data-status={status}>{projectStatus(status)}</span>
          {date && <time dateTime={date}>{new Date(date).toLocaleString("zh-CN")}</time>}
        </div>
        {typeof feedback === "string" && <p>{feedback}</p>}
        {typeof failure === "string" && <p className="task-error">{failure}</p>}
        <div className="delivery-facts">
          {seconds !== undefined && seconds >= 0 && <span>用时 {seconds.toFixed(1)} 秒</span>}
          {typeof data?.run_tokens === "number" && <span>{data.run_tokens.toLocaleString()} Token</span>}
          {typeof summary?.repairs === "number" && <span>自动修复 {summary.repairs} 轮</span>}
          {test?.smoke_only ? <span>仅基础检查</span> : test?.report_valid && <span>测试通过 {test.passed} / {test.total}</span>}
          {test?.sandbox === "docker" && <span>Docker</span>}
          {summary?.verdict === "APPROVE" && <span>审查通过</span>}
          {summary?.verdict === "REQUEST_CHANGES" && <span>审查要求修改</span>}
          {summary?.commit && <code title={summary.commit}>Git {summary.commit.slice(0, 10)}</code>}
        </div>
        {paths.length > 0 && <details className="task-diagnostic">
          <summary>查看变更文件（{paths.length}）</summary><pre>{paths.join("\n")}</pre>
        </details>}
        {summary?.commit && summary.files?.length === 0 && <small>本次没有文件变更，沿用上次提交。</small>}
        {end && !summary && <small>这次运行未记录交付详情。</small>}
      </article>;
    })}
  </section>;
}
