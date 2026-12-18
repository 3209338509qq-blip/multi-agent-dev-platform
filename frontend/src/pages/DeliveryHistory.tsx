import { useEffect, useState } from "react";
import "./DeliveryHistory.css";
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

type Version = { seq: number; run: number; commit: string };
type Change = {
  path: string;
  status: "added" | "deleted" | "modified";
  patch: string | null;
  binary: boolean;
  truncated: boolean;
};
const changes = { added: "新增", deleted: "删除", modified: "修改" };

async function request(url: string, signal: AbortSignal) {
  const response = await fetch(url, { signal, cache: "no-store" });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `请求失败 (${response.status})`);
  }
  return response;
}

function errorMessage(error: unknown) {
  if (error instanceof DOMException && error.name === "TimeoutError") return "请求超时，请重试。";
  return error instanceof Error ? error.message : "请检查网络后重试。";
}

function FileChange({ file }: { file: Change }) {
  const [open, setOpen] = useState(false);
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary><b data-kind={file.status}>{changes[file.status]}</b><code>{file.path}</code></summary>
    {open && <>
      {file.binary ? <p>二进制文件，请下载版本后查看。</p> :
        file.patch ? <pre>{file.patch.split("\n").map((line, i) => {
          const kind = line.startsWith("@@") ? "modified" : line.startsWith("+") ? "added" :
            line.startsWith("-") ? "deleted" : undefined;
          return <span key={i} data-kind={kind}>{line}</span>;
        })}</pre> : !file.truncated && <p>没有可显示的文本差异。</p>}
      {file.truncated && <p>差异超出预览限制，请下载 ZIP 查看完整文件。</p>}
    </>}
  </details>;
}

function Comparison({ url }: { url: string }) {
  const [files, setFiles] = useState<Change[]>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
    async function load() {
      try {
        const data = await (await request(url, signal)).json();
        if (!Array.isArray(data.files)) throw new Error("缺少变更清单");
        if (!controller.signal.aborted) setFiles(data.files);
      } catch (err) {
        if (!controller.signal.aborted) setError(errorMessage(err));
      }
    }
    const start = window.setTimeout(load, 0);
    return () => { window.clearTimeout(start); controller.abort(); };
  }, [url, attempt]);
  if (error) return <div role="alert" className="task-error">对比失败。{error}{" "}
    <button type="button" className="button compact" onClick={() => { setError(""); setAttempt(n => n + 1); }}>重试对比</button>
  </div>;
  if (!files) return <p role="status">正在读取变更…</p>;
  if (!files.length) return <p role="status">两个版本的文件内容相同。</p>;
  return <>
    <div className="delivery-summary" role="status">
      共 {files.length} 个变更文件
      {Object.entries(changes).map(([key, value]) =>
        <span key={key}>{value} {files.filter(f => f.status === key).length}</span>)}
    </div>
    <div className="delivery-changes">
      {files.map(file => <FileChange key={file.path} file={file} />)}
    </div>
  </>;
}

function VersionTools({ projectId, version, previous }: {
  projectId: string; version: Version; previous: Version[];
}) {
  const [base, setBase] = useState<string>();
  const [mode, setMode] = useState<"history" | "workspace" | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const root = `/api/projects/${encodeURIComponent(projectId)}/deliveries/${version.seq}`;
  const selected = base ?? String(previous[0]?.seq ?? "");
  const url = root + "/diff" + (selected ? "?base_seq=" + selected : "");
  async function download() {
    setBusy(true);
    setError("");
    try {
      const response = await request(root + "/download", AbortSignal.timeout(60000));
      const href = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = href;
      link.download = `project-${projectId}-run-${version.run}-${version.commit.slice(0, 10)}.zip`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return <div className="delivery-tools">
    <div className="delivery-controls">
      <button type="button" className="button compact" aria-expanded={mode === "history"}
        onClick={() => setMode(mode === "history" ? null : "history")}>{mode === "history" ? "收起对比" : "对比版本"}</button>
      <button type="button" className="button compact" aria-expanded={mode === "workspace"}
        onClick={() => setMode(mode === "workspace" ? null : "workspace")}>
        {mode === "workspace" ? "收起工作区对比" : "对比工作区"}
      </button>
      <button type="button" className="button compact" disabled={busy} onClick={download}>
        {busy ? "正在打包…" : "下载此版本 ZIP"}
      </button>
    </div>
    {error && <p role="alert" className="task-error">版本下载失败。{error}</p>}
    {mode === "workspace" && <div className="delivery-compare">
      <div className="delivery-bases">
        <span>第 {version.run} 次运行 → 当前工作区</span>
        <button type="button" className="button compact" onClick={() => setRefresh(n => n + 1)}>刷新差异</button>
      </div>
      <Comparison key={refresh} url={root + "/workspace-diff"} />
    </div>}
    {mode === "history" && <div className="delivery-compare">
      <label className="delivery-bases">对比基准
        <select value={selected} onChange={event => setBase(event.target.value)}>
          {previous.map(item => <option key={item.seq} value={item.seq}>
            第 {item.run} 次运行 · {item.commit.slice(0, 10)}
          </option>)}
          <option value="">空版本（显示全部文件）</option>
        </select>
        <span>→ 第 {version.run} 次运行</span>
      </label>
      <Comparison key={url} url={url} />
    </div>}
  </div>;
}

export default function DeliveryHistory({ events, project }: { events: Event[]; project: Project }) {
  const rows = records(events);
  const versions = rows.flatMap(({ end }, i) => {
    const commit = (end?.payload?.delivery as Evidence | undefined)?.commit;
    return end?.type === "project_completed" && typeof commit === "string" &&
      /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(commit)
      ? [{ seq: end.seq, run: rows.length - i, commit }] : [];
  });
  const iterations = Array.isArray(project.config.iterations) ? project.config.iterations : [];
  return <section className="panel deliveries" aria-label="交付记录">
    <div className="section-head"><h2>交付记录</h2><span className="subtle">按运行时间倒序</span></div>
    {!rows.length && <p className="empty">暂无记录。运行项目后，可在这里对照每次测试和交付结果。</p>}
    {rows.map(({ start, end }, index) => {
      const data = end?.payload;
      const summary = data?.delivery as Evidence | undefined;
      const version = versions.find(v => v.seq === end?.seq);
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
          {version && <code title={version.commit}>Git {version.commit.slice(0, 10)}</code>}
        </div>
        {version && <VersionTools projectId={project.id} version={version}
          previous={versions.filter(v => v.seq < version.seq)} />}
        {paths.length > 0 && <details className="task-diagnostic">
          <summary>查看变更文件（{paths.length}）</summary><pre>{paths.join("\n")}</pre>
        </details>}
        {summary?.commit && summary.files?.length === 0 && <small>本次没有文件变更，沿用上次提交。</small>}
        {end && !summary && <small>这次运行未记录交付详情。</small>}
      </article>;
    })}
  </section>;
}
