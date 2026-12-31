import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import "./DeliveryHistory.css";
import { runTimeline } from "./runTimeline";
import { errorMessage, request, forkDelivery, newSubmissionKey, restoreDeliveryFile, type DeliveryVersion as Version, type Event, type Project } from "../api";
import { TestEvidence, versionFor, type Evidence } from "./DeliveryReceipt";
import { useZipDownload } from "./ZipDownload";
import { projectStatus } from "../status";
import { escapeSearch } from "./textSearch";
import ProjectArtifacts, { FileDownload } from "./ProjectArtifacts";

type Sides = { projectId: string; before?: Version; after?: Version };
type Change = {
  path: string;
  status: "added" | "deleted" | "modified";
  patch: string | null;
  workspace_revision?: string;
  binary: boolean;
  truncated: boolean;
};
const changes = { added: "新增", deleted: "删除", modified: "修改" };

function FileChange({ file, projectId, before, after, onRestored, highlight }: Sides & {
  file: Change; onRestored?: (path: string) => void; highlight: RegExp | null;
}) {
  const [open, setOpen] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [restoreErr, setRestoreErr] = useState("");
  const canRestore = Boolean(before && !after && file.status !== "added" && file.workspace_revision);

  async function handleRestore() {
    if (!before || restoring || !file.workspace_revision) return;
    setRestoring(true);
    setConfirming(false);
    setRestoreErr("");
    try {
      await restoreDeliveryFile(projectId, before.seq, file.path, file.workspace_revision);
      onRestored?.(file.path);
    } catch (err) {
      setRestoreErr(errorMessage(err));
    } finally {
      setRestoring(false);
    }
  }

  return <details onToggle={e => { setOpen(e.currentTarget.open); setConfirming(false); }}>
    <summary aria-label={changes[file.status] + " " + file.path}>
      <b data-kind={file.status}>{changes[file.status]}</b>
      <code>{highlight ? file.path.split(highlight).map((part, i) =>
        i % 2 ? <mark key={i}>{part}</mark> : part) : file.path}</code>
    </summary>
    {open && <>
      <div className="delivery-file-actions">
        {before && file.status !== "added" &&
          <FileDownload projectId={projectId} path={file.path} version={before} label={`下载第 ${before.run} 次文件`} />}
        {canRestore && !confirming && (
          <button type="button" className="button compact" disabled={restoring}
            onClick={() => { setRestoreErr(""); setConfirming(true); }}>
            {restoring ? "恢复中…" : "恢复到工作区"}
          </button>
        )}
        {file.status !== "deleted" &&
          <FileDownload projectId={projectId} path={file.path} version={after}
            label={after ? `下载第 ${after.run} 次文件` : "下载工作区文件"} />}
        {confirming && <>
          <span>{file.status === "deleted" ? "将重新创建已删除的文件。" : "将覆盖工作区中的文件，请先下载需要保留的修改。"}</span>
          <button type="button" className="button compact primary" onClick={handleRestore}>确认恢复</button>
          <button type="button" className="button compact" onClick={() => setConfirming(false)}>取消恢复</button>
        </>}
        {restoreErr && <span className="task-error" role="alert">恢复失败。{restoreErr}</span>}
      </div>
      {file.binary ? <p>二进制文件，请下载后查看。</p> :
        file.patch ? <pre>{file.patch.split("\n").map((line, i) => {
          const kind = line.startsWith("@@") ? "modified" : line.startsWith("+") ? "added" :
            line.startsWith("-") ? "deleted" : undefined;
          return <span key={i} data-kind={kind}>{line}</span>;
        })}</pre> : !file.truncated && <p>没有可显示的文本差异。</p>}
      {file.truncated && <p>差异超出预览限制，请下载文件查看完整内容。</p>}
    </>}
  </details>;
}

function Comparison({ url, onRestored, ...sides }: Sides & { url: string; onRestored?: (path: string) => void }) {
  const [files, setFiles] = useState<Change[]>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("all");
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const path = query.trim().replace(/\\/g, "/").replace(/^\.\//, "");
  const { matches, highlight } = useMemo(() => {
    const terms = [...new Set(path.split(/\s+/).filter(Boolean))].sort((a, b) => b.length - a.length);
    const patterns = terms.map(term => new RegExp(escapeSearch(term), "iu"));
    const matches = (files ?? []).filter(file => patterns.every(pattern => pattern.test(file.path)));
    const exact = matches.findIndex(file => file.path === path);
    if (exact > 0) matches.unshift(...matches.splice(exact, 1));
    const highlight = terms.length ? new RegExp("(" + terms.map(escapeSearch).join("|") + ")", "iu") : null;
    return { matches, highlight };
  }, [files, path]);

  useLayoutEffect(() => {
    if (list.current) list.current.scrollTop = 0;
  }, [path, kind]);

  function clear() {
    setQuery("");
    setKind("all");
    search.current?.focus();
  }

  function navigate(event: KeyboardEvent<HTMLElement>) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 ||
        event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const typing = event.target === search.current;
    // Leave download and restore controls, and native summary activation, alone.
    if (!typing && !(event.target instanceof HTMLElement && event.target.tagName === "SUMMARY")) return;
    if (event.key === "Escape") {
      event.preventDefault();
      if (typing) clear();
      else { search.current?.focus(); search.current?.select(); }
      return;
    }
    const open = typing && event.key === "Enter";
    if (!open && event.key !== "ArrowDown" && event.key !== "ArrowUp" &&
        (typing || (event.key !== "Home" && event.key !== "End"))) return;
    const rows = Array.from(list.current?.querySelectorAll<HTMLElement>("details > summary") ?? []);
    if (!rows.length) return;
    event.preventDefault();
    const up = event.key === "ArrowUp";
    const current = rows.indexOf(event.target as HTMLElement);
    if (up && current === 0) return search.current?.focus();
    const index = event.key === "Home" ? 0 : event.key === "End" || (typing && up) ? rows.length - 1 :
      Math.min(rows.length - 1, current + (up ? -1 : 1));
    const row = rows[index];
    if (open) row.closest("details")!.open = true;
    row.focus();
    row.scrollIntoView({ block: "nearest" });
  }
  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30000)]);
    async function load() {
      try {
        const data = await request<{ files: Change[] }>(url, { signal, cache: "no-store" });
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
  const visible = matches.filter(file => kind === "all" || file.status === kind);
  return <>
    <div className="delivery-summary">
      <span role="status">共 {files.length} 个变更文件{(path || kind !== "all") && ` · 匹配 ${visible.length} 个`}</span>
      <input ref={search} className="search-input" type="search" aria-label="筛选变更路径" placeholder="搜路径，空格分词"
        title="空格分隔多个关键词，↑ ↓ 浏览，Enter 打开首项，Esc 清空筛选"
        autoComplete="off" autoCapitalize="none" spellCheck={false} maxLength={2048} enterKeyHint="search"
        value={query} onChange={e => setQuery(e.target.value)} onKeyDown={navigate} />
      {(query || kind !== "all") && <button type="button" className="button compact" onClick={clear}>清空筛选</button>}
      <div className="filter-tabs" role="group" aria-label="变更类型">
        <button type="button" className="filter-tab" aria-pressed={kind === "all"} onClick={() => setKind("all")}>全部</button>
        {Object.entries(changes).map(([key, value]) =>
          <button key={key} type="button" className="filter-tab" aria-pressed={kind === key}
            onClick={() => setKind(key)}>{value} {matches.filter(f => f.status === key).length}</button>)}
      </div>
    </div>
    <div className="delivery-changes" ref={list} onKeyDown={navigate}>
      {visible.map(file => <FileChange key={file.path} file={file} {...sides} highlight={highlight} onRestored={onRestored} />)}
      {!visible.length && <p className="delivery-no-match">{matches.length
        ? "此类型下无匹配文件，选择「全部」可查看其他类型。"
        : "无匹配文件，请调整路径关键词或清空筛选。"}</p>}
    </div>
  </>;
}

export type ForkDraft = {
  name: string; goal: string; submission?: string; busy?: boolean; error?: string; copyId?: string;
};
type Forks = {
  forks: ReadonlyMap<number, ForkDraft>;
  onForkChange: (seq: number, draft?: ForkDraft) => void;
};

function ForkForm({ project, version, draft, onChange }: {
  project: Project; version: Version; draft?: ForkDraft; onChange: (next?: ForkDraft) => void;
}) {
  const suggested = project.name.slice(0, 235) + " · 版本 " + version.run + " 副本";
  const { name, goal, busy, error, copyId } = draft ?? { name: suggested, goal: "" };
  const form = useRef<HTMLFormElement>(null);
  const openAfterCommit = useRef(false);

  useEffect(() => {
    // Leave navigation to the user if they changed views while copying.
    // The parent has already removed this submission from its dirty drafts.
    if (!openAfterCommit.current || !copyId) return;
    openAfterCommit.current = false;
    if (form.current?.getClientRects().length) window.location.hash = "/projects/" + copyId;
  }, [copyId]);

  function edit(name: string, goal: string) {
    onChange(name === suggested && !goal ? undefined : { name, goal });
  }

  async function submit() {
    if (busy || copyId || !name.trim() || !goal.trim()) return;
    const submission = draft?.submission ?? newSubmissionKey();
    onChange({ name, goal, busy: true, submission });
    try {
      const copy = await forkDelivery(project.id, version.seq, name.trim(), goal.trim(), submission);
      openAfterCommit.current = true;
      onChange({ name, goal, copyId: copy.id });
    } catch (err) {
      onChange({ name, goal, submission, error: errorMessage(err) });
    }
  }

  return <form ref={form} className="form-panel delivery-compare" aria-label="从交付新建项目"
    onSubmit={event => { event.preventDefault(); void submit(); }}>
    <strong>从第 {version.run} 次运行新建项目</strong>
    <p>只复制此版本可下载的文件。原项目保持不变，新项目需手动启动，运行记录和 GitHub 关联独立。</p>
    <label>新项目名称<input required maxLength={255} value={name} disabled={busy}
      onChange={e => edit(e.target.value, goal)} /></label>
    <label>新项目需求<textarea rows={4} required value={goal} disabled={busy}
      placeholder="说明要保留的功能，以及下一步想做的改动" onChange={e => edit(name, e.target.value)} /></label>
    {error && <p className="task-error" role="alert">{error} 保留原内容重试，可避免重复创建副本。</p>}
    <div className="actions">
      {copyId ? <a className="button primary" href={"#/projects/" + copyId}>打开已创建的副本</a> :
        <button className="button primary" disabled={busy || !name.trim() || !goal.trim()}>
          {busy ? "正在复制…" : "创建并打开副本"}
        </button>}
      {draft && !busy && !copyId && <button type="button" className="button compact" onClick={() => {
        if (window.confirm("放弃此版本的新项目草稿？")) onChange();
      }}>放弃副本草稿</button>}
    </div>
  </form>;
}

type WorkspaceSync = Forks & { workspaceRevision: number; onRestore: () => void };

function VersionTools({ project, version, versions, visible, workspaceRevision, onRestore, forks, onForkChange }: WorkspaceSync & {
  project: Project; version: Version; versions: Version[]; visible: boolean;
}) {
  const projectId = project.id;
  const draft = forks.get(version.seq);
  const [base, setBase] = useState<string>();
  const [mode, setMode] = useState<"history" | "workspace" | "files" | "fork" | null>(draft ? "fork" : null);
  const [refresh, setRefresh] = useState(0);
  const [restored, setRestored] = useState("");
  const { download, busy, result } = useZipDownload(projectId, version);
  if (!visible) return null;
  const root = `/projects/${encodeURIComponent(projectId)}/deliveries/${version.seq}`;
  // Fork drafts live with the project. Hiding a comparison discards its
  // restore confirmation and fetches the latest revision when opened again.
  const previous = visible && mode === "history" ? versions.filter(v => v.seq < version.seq) : [];
  const selected = base === "" || previous.some(v => String(v.seq) === base) ? base : String(previous[0]?.seq ?? "");
  const url = root + "/diff" + (selected ? "?base_seq=" + selected : "");
  return <div className="delivery-tools">
    <div className="delivery-controls">
      <button type="button" className="button compact" aria-expanded={mode === "files"}
        onClick={() => setMode(mode === "files" ? null : "files")}>{mode === "files" ? "收起文件" : "浏览文件"}</button>
      <button type="button" className="button compact" aria-expanded={mode === "history"}
        onClick={() => setMode(mode === "history" ? null : "history")}>{mode === "history" ? "收起对比" : "对比版本"}</button>
      <button type="button" className="button compact" aria-expanded={mode === "workspace"}
        onClick={() => setMode(mode === "workspace" ? null : "workspace")}>
        {mode === "workspace" ? "收起工作区对比" : "对比工作区"}
      </button>
      <button type="button" className="button compact" disabled={busy} onClick={download}>
        {busy ? "正在打包…" : "下载此版本 ZIP"}
      </button>
      <button type="button" className="button compact" aria-expanded={mode === "fork"}
        onClick={() => setMode(mode === "fork" ? null : "fork")}>
        {mode === "fork" ? "收起新建表单" : "从此版本新建项目"}
      </button>
    </div>
    {mode === "fork" && <ForkForm project={project} version={version} draft={draft}
      onChange={next => onForkChange(version.seq, next)} />}
    {result}
    {visible && mode === "files" && <ProjectArtifacts key={version.seq} projectId={projectId} version={version} />}
    {visible && mode === "workspace" && <div className="delivery-compare">
      <div className="delivery-bases">
        <span>第 {version.run} 次运行 → 当前工作区</span>
        <button type="button" className="button compact" onClick={() => { setRestored(""); setRefresh(n => n + 1); }}>刷新差异</button>
      </div>
      {restored && <span className="subtle" role="status">已恢复到工作区 · {restored}</span>}
      <Comparison key={workspaceRevision + ":" + refresh} url={root + "/workspace-diff"} projectId={projectId} before={version}
        onRestored={path => { setRestored(path); onRestore(); }} />
    </div>}
    {visible && mode === "history" && <div className="delivery-compare">
      <label className="delivery-bases">对比基准
        <select value={selected} onChange={event => setBase(event.target.value)}>
          {previous.map(item => <option key={item.seq} value={item.seq}>
            第 {item.run} 次运行 · {item.commit.slice(0, 10)}
          </option>)}
          <option value="">空版本（显示全部文件）</option>
        </select>
        <span>→ 第 {version.run} 次运行</span>
      </label>
      <Comparison key={url} url={url} projectId={projectId}
        before={previous.find(item => String(item.seq) === selected)} after={version} />
    </div>}
  </div>;
}

const results = [["all", "全部"], ["snapshot", "有快照"], ["failed", "失败"], ["cancelled", "已取消"]] as const;

export default function DeliveryHistory({ events, project, inspection, onInspect, ...sync }: WorkspaceSync & {
  events: Event[]; project: Project; inspection: number; onInspect: (seq: number) => void;
}) {
  const [filter, setFilter] = useState<typeof results[number][0]>("all");
  const [query, setQuery] = useState("");
  const search = useRef<HTMLInputElement>(null);
  // The current receipt must reveal its version even if this view is already
  // open. Keep comparison panels, fork drafts and in-flight actions mounted.
  useLayoutEffect(() => {
    setFilter("all");
    setQuery("");
  }, [inspection]);
  // Number runs and resolve comparison bases against the entire timeline,
  // including runs hidden by the current filters.
  const rows = useMemo(() => runTimeline(events).map(row => {
    const data = row.end?.payload;
    const summary = data?.delivery as Evidence | undefined;
    const version = versionFor(row);
    const result = version ? "snapshot" : row.end?.type === "project_failed" ? "failed"
      : row.end?.type === "project_cancelled" ? "cancelled" : "other";
    const round = summary?.iteration;
    const iterations = project.config.iterations;
    const feedback = round && Array.isArray(iterations) ? iterations[round - 1]?.feedback : undefined;
    const failure = summary?.failure || data?.reason;
    const paths = Array.isArray(summary?.files) ? summary.files.filter(p => typeof p === "string") : [];
    return { ...row, summary, version, result, round, feedback, failure, paths };
  }), [events, project.config.iterations]);
  const versions = rows.flatMap(({ version }) => version ? [version] : []);
  const term = query.trim().toLowerCase();
  const run = /^#\d+$/.test(term) ? Number(term.slice(1)) : null;
  const filtered = !!term || filter !== "all";
  const matches = new Set(rows.filter(row => {
    if (filter !== "all" && row.result !== filter) return false;
    if (run !== null) return !row.beforeStart && row.number === run;
    return !term || [row.version?.commit, row.failure, row.feedback, ...row.paths]
      .some(value => typeof value === "string" && value.toLowerCase().includes(term));
  }));
  return <section className="panel deliveries" aria-label="交付记录">
    <div className="section-head">
      <h2>交付记录</h2>
      <span className="subtle" role="status">
        {filtered ? `匹配 ${matches.size} / ${rows.length} 条` : "按运行时间倒序"}
      </span>
    </div>
    {(rows.length > 1 || filtered || query) && <div className="delivery-filters">
      <div className="filter-tabs" role="group" aria-label="按交付结果筛选">
        {results.map(([key, label]) => <button key={key} type="button" className="filter-tab"
          aria-pressed={filter === key} onClick={() => setFilter(key)}>
          {label} {key === "all" ? rows.length : rows.filter(row => row.result === key).length}
        </button>)}
      </div>
      <input type="search" className="search-input" ref={search} aria-label="搜索交付记录"
        placeholder="提交、文件、原因或 #轮次" title="按提交号、文件路径、失败原因或迭代反馈搜索。输入 #3 精确查找第 3 次运行。"
        value={query} maxLength={255}
        onChange={e => setQuery(e.target.value)} />
      {(filtered || query) && <button type="button" className="button compact" onClick={() => {
        setFilter("all"); setQuery(""); search.current?.focus();
      }}>清除交付筛选</button>}
    </div>}
    {!rows.length && <p className="empty">暂无记录。运行项目后，可在这里对照每次测试和交付结果。</p>}
    {!!rows.length && !matches.size && <p className="empty">没有符合条件的记录。请修改关键词或清除交付筛选。</p>}
    {rows.map(row => {
      const { start, end, number, incomplete, beforeStart, summary, version, round, feedback, failure, paths } = row;
      const visible = matches.has(row);
      const data = end?.payload;
      const test = summary?.tests;
      const status = end ? end.type.slice("project_".length) : incomplete ? "未记录结果" : project.status;
      const date = start?.ts ?? end?.ts;
      const seconds = start && end && (Date.parse(end.ts) - Date.parse(start.ts)) / 1000;
      const matchedPath = visible && term && run === null && paths.find(path => path.toLowerCase().includes(term));
      return <article key={project.id + ":" + (start?.seq ?? end?.seq)} className="delivery" hidden={!visible}>
        <div className="delivery-title">
          <strong>{beforeStart ? "启动前取消" : `第 ${number} 次运行`}{round ? " · 迭代 #" + round : ""}</strong>
          <span className="status-pill" data-status={status}>{projectStatus(status)}</span>
          {start && <button type="button" className="button compact" onClick={() => onInspect(start.seq)}
            aria-label={`查看第 ${number} 次运行的执行记录`}>查看执行记录</button>}
          {date && <time dateTime={date}>{new Date(date).toLocaleString("zh-CN")}</time>}
        </div>
        {typeof feedback === "string" && <p>{feedback}</p>}
        {typeof failure === "string" && <p className="task-error">{failure}</p>}
        <div className="delivery-facts">
          {seconds !== undefined && seconds >= 0 && <span>用时 {seconds.toFixed(1)} 秒</span>}
          {typeof data?.run_tokens === "number" && <span>{data.run_tokens.toLocaleString()} Token
            {typeof data.estimated_tokens === "number" && data.estimated_tokens > 0 && `（含估算 ${data.estimated_tokens.toLocaleString()}）`}</span>}
          {typeof summary?.repairs === "number" && <span>自动修复 {summary.repairs} 轮</span>}
          {summary?.retest_reason === "source_changed" && <span>源码已变化，旧验证结果已失效</span>}
          {summary?.retest_reason === "missing_revision" && <span>缺少源码版本，旧验证结果已失效</span>}
          {summary?.retest_reason === "environment_changed" && <span>测试环境已变化或无法确认，旧验证结果已失效</span>}
          {test && <TestEvidence test={test} />}
          {test?.sandbox === "docker" && <span title={test.image_id}>Docker
            {test.image_id && /^sha256:[0-9a-f]{64}$/.test(test.image_id) && " · " + test.image_id.slice(7, 19)}
          </span>}
          {test?.sandbox === "local" && <span>本地 Python</span>}
          {summary?.verdict === "APPROVE" && <span>{summary.review_reused && "沿用上次结果 · "}审查通过</span>}
          {summary?.verdict === "FILES_CHECKED" && <span>仅核对示例文件</span>}
          {summary?.verdict === "REQUEST_CHANGES" && <span>审查要求修改</span>}
          {version && <code title={version.commit}>Git {version.commit.slice(0, 10)}</code>}
        </div>
        {version && <VersionTools {...sync} key={version.seq + ":" + version.commit} project={project}
          version={version} versions={versions} visible={visible} />}
        {matchedPath && <small>匹配文件 · <code>{matchedPath}</code></small>}
        {paths.length > 0 && <details className="task-diagnostic">
          <summary>查看变更文件（{paths.length}）</summary><pre>{paths.join("\n")}</pre>
        </details>}
        {summary?.commit && summary.files?.length === 0 && <small>本次没有文件变更，沿用上次提交。</small>}
        {end && !summary && !beforeStart && <small>这次运行未记录交付详情。</small>}
      </article>;
    })}
  </section>;
}
