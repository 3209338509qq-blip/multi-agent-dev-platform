import { type Ref, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError, errorMessage, listRuns, type AgentRun, type Event, type Task } from "../api";
import { projectStatus } from "../status";
import { runTimeline } from "./runTimeline";
import { literalOffsets } from "./textSearch";
import { RETRY_DELAYS, watchProjectResume } from "./useProjectSync";
import "./RunHistory.css";

const PAGE_SIZE = 10;
const labels: Record<string, string> = {
  "": "全部状态", running: "执行中", success: "成功", failed: "失败", timeout: "超时", cancelled: "已取消",
};

type Filters = Omit<Parameters<typeof listRuns>[1], "limit">;
type Origin = { filters: Filters; id: string; expanded: boolean };
type Query = Filters & { origin?: Origin };
type Page = Awaited<ReturnType<typeof listRuns>>;

type Props = {
  projectId: string;
  tasks: Task[];
  initialTask: string;
  events: Event[];
  startSeq?: number;
  onScope: (seq?: number) => void;
};

function useRuns(projectId: string, initialTask: string, revision: number, startSeq?: number) {
  const [query, setQuery] = useState<Query>({ taskId: initialTask, status: "", offset: 0, startSeq });
  // Back/Forward can change only the run. Reset pagination before showing any
  // result and keep the user's task/status filters for comparing runs.
  if (query.startSeq !== startSeq) setQuery({ ...query, startSeq, offset: 0, origin: undefined });
  const [result, setResult] = useState<{ query: Query; page?: Page; error?: string }>();
  const [loading, setLoading] = useState(true);
  const refresh = useRef<(immediate?: boolean) => void>(null);

  // A burst of live events shares one read and at most one pending refresh.
  useEffect(() => { refresh.current?.(); }, [revision]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const { offset } = query;
    let timer: number | undefined;
    let retries = 0;
    let busy = false;
    let queued = false;

    function schedule(immediate = false) {
      if (busy) {
        queued = true;
      } else if (immediate || timer === undefined || retries > 0) {
        // Fresh events supersede the backoff, never add a second timer.
        retries = 0;
        window.clearTimeout(timer);
        timer = window.setTimeout(load, immediate ? 0 : 200);
      }
    }

    async function load() {
      timer = undefined;
      busy = true;
      queued = false;
      setLoading(true);
      try {
        const page = await listRuns(projectId, { ...query, limit: PAGE_SIZE }, signal);
        if (signal.aborted) return;
        // Finishing runs can remove the last page of the "running" filter.
        if (offset && offset >= page.total) {
          const last = Math.max(0, Math.ceil(page.total / PAGE_SIZE) - 1) * PAGE_SIZE;
          setQuery(current => current === query ? { ...query, offset: last } : current);
          return;
        }
        retries = 0;
        setResult({ query, page });
      } catch (err) {
        if (signal.aborted) return;
        const transient = !(err instanceof ApiError) || err.status >= 500 || err.status === 408 || err.status === 429;
        const retry = !queued && transient && retries < RETRY_DELAYS.length;
        const error = (retry ? "将自动重试。" : "") + errorMessage(err);
        setResult(previous => ({ query, error, page: previous?.query === query ? previous.page : undefined }));
        if (retry) timer = window.setTimeout(load, RETRY_DELAYS[retries++]);
      } finally {
        busy = false;
        if (!signal.aborted) {
          setLoading(false);
          if (queued) schedule();
        }
      }
    }

    refresh.current = schedule;
    watchProjectResume(projectId, () => schedule(), signal);
    schedule(true);
    return () => {
      refresh.current = null;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [projectId, query]);

  const current = result?.query === query ? result : undefined;
  return {
    query, setQuery, page: current?.page, error: current?.error,
    loading: loading || !current, refresh: () => refresh.current?.(true),
  };
}

type ErrorHit = { id: string; start: number; end: number };
type ErrorFind = { query: Query; text: string; selected?: ErrorHit; reveal?: boolean };

function ErrorExcerpt({ message, hit: { start, end } }: { message: string; hit: ErrorHit }) {
  // Keep context on the matching line. A neighbouring stack frame can be unrelated.
  const left = message.slice(Math.max(0, start - 32), start).replace(/^[\uDC00-\uDFFF]/, "").replace(/^[\s\S]*[\r\n]/, "");
  const right = message.slice(end, end + 48).split(/[\r\n]/, 1)[0].replace(/[\uD800-\uDBFF]$/, "");
  return <>
    {start > left.length && "…"}{left}<mark>{message.slice(start, end)}</mark>
    {right}{end + right.length < message.length && "…"}
  </>;
}

function RunError({ message, hit, marker, onBack }: {
  message: string; hit?: ErrorHit; marker: Ref<HTMLElement>; onBack: () => void;
}) {
  const content = hit ? <>
    {message.slice(0, hit.start)}
    <mark ref={marker} tabIndex={-1} onKeyDown={event => {
      if (event.key === "Escape") onBack();
    }}>{message.slice(hit.start, hit.end)}</mark>
    {message.slice(hit.end)}
  </> : message;
  const back = hit && <button type="button" className="button compact" onClick={onBack}>返回查找</button>;
  if (message.length <= 180 && message.split("\n").length <= 3) {
    return <div className="task-error"><p>{content}</p>{back}</div>;
  }
  return (
    <details className="task-error">
      <summary>错误详情<span>{message.trim().split("\n", 1)[0]}</span></summary>
      <p tabIndex={0}>{content}</p>{back}
    </details>
  );
}

function duration(ms: number) {
  if (ms < 1000) return ms + " ms";
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return (tenths / 10).toFixed(1) + " s";
  const seconds = Math.round(ms / 1000);
  return Math.floor(seconds / 60) + "分" + (seconds % 60) + "秒";
}

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

// Attempt estimates are separate from the amount reported by the provider.
// Never substitute the cumulative project estimate for a missing value.
function usage(run: AgentRun) {
  if (run.status === "running") return { tokens: 0, estimated: 0, detail: "结束后更新用量" };
  const { prompt_tokens: input, completion_tokens: output, total_tokens: total } = run;
  const estimated = count(run.estimated_tokens) ? run.estimated_tokens : 0;
  const parts = count(input) && count(output) ? input + output : 0;
  const tokens = Math.max(parts, count(total) ? total : 0);
  const detail = !tokens ? (run.model || estimated ? "服务商未上报 Token 用量" : "未记录用量")
    : tokens > parts ? `共 ${tokens.toLocaleString("zh-CN")} Token · 服务商未提供完整明细`
    : `输入 ${input.toLocaleString("zh-CN")} · 输出 ${output.toLocaleString("zh-CN")} Token`;
  return { tokens, estimated, detail };
}

function RunScope({ events, startSeq, onScope }: Pick<Props, "events" | "startSeq" | "onScope">) {
  const rows = useMemo(() => runTimeline(events).filter(row => row.start), [events]);
  if (!rows.length && !startSeq) return null;
  const selected = rows.find(row => row.start?.seq === startSeq);
  const payload = selected?.end?.payload;
  const summary = payload?.delivery as { repairs?: number; commit?: string; failure?: string } | undefined;
  const date = selected?.start && new Date(selected.start.ts);
  const failure = selected?.end?.type === "project_failed" ? summary?.failure || payload?.reason : undefined;
  return <div className="run-scope">
    <label>运行轮次
      <select value={startSeq ?? ""} onChange={e => onScope(Number(e.target.value) || undefined)}>
        <option value="">全部运行</option>
        {startSeq && !selected && <option value={startSeq}>运行起点 #{startSeq}</option>}
        {rows.map(({ start, end, incomplete, number }) =>
          <option key={start!.seq} value={start!.seq}>第 {number} 次运行 · {
            end ? projectStatus(end.type.slice("project_".length)) : incomplete ? "未记录结果" : "执行中"
          }</option>)}
      </select>
    </label>
    {!startSeq && <span>选择一次运行，单独查看其中的任务和重试。</span>}
    {date && Number.isFinite(date.getTime()) && <time dateTime={date.toISOString()}>{date.toLocaleString("zh-CN")} 开始</time>}
    {typeof summary?.repairs === "number" && <span>自动修复 {summary.repairs} 轮</span>}
    {count(payload?.run_tokens) && <span>本轮用量 {payload.run_tokens.toLocaleString("zh-CN")} Token
      {Number(payload.estimated_tokens) > 0 && "（含估算）"}</span>}
    {typeof summary?.commit === "string" && <code>Git {summary.commit.slice(0, 10)}</code>}
    {typeof failure === "string" && <p className="task-error">{failure}</p>}
  </div>;
}

export default function RunHistory({ projectId, tasks, initialTask, events, startSeq, onScope }: Props) {
  const { query, setQuery, page, error, loading, refresh } = useRuns(projectId, initialTask, events.length, startSeq);
  const heading = useRef<HTMLHeadingElement>(null);
  const longest = useRef<HTMLElement>(null);
  const restoring = useRef<Origin | null>(null);
  const { taskId, status, offset, sort, origin } = query;
  const filtered = !!(taskId || status || startSeq);
  const rows = (page?.items ?? []).map(run => ({
    run, title: tasks.find(t => t.id === run.task_id)?.title || run.agent_role,
    ms: run.status !== "running" && count(run.duration_ms) ? run.duration_ms : undefined,
    ...usage(run),
  }));
  const finished = rows.filter(row => row.run.status !== "running");
  const max = Math.max(0, ...finished.map(row => row.ms ?? 0));
  const slowest = max > 0 && finished.find(row => row.ms === max);
  const reported = finished.reduce((sum, row) => sum + row.tokens, 0);
  const estimated = finished.reduce((sum, row) => sum + row.estimated, 0);
  const unreported = finished.filter(row => (row.run.model || row.estimated) && !row.tokens).length;
  const search = useRef<HTMLInputElement>(null);
  const marker = useRef<HTMLElement>(null);
  const [find, setFind] = useState<ErrorFind>();
  // Query identity covers the page, sort, run and task/status filters. Search
  // only the already-loaded diagnostics and keep the term out of URLs and logs.
  if (find && find.query !== query) setFind(undefined);
  const term = find?.text.trim() ?? "";
  const diagnostics = useMemo(() => (page?.items ?? []).flatMap(({ id, error }) => error ? [{ id, error }] : []), [page]);
  const hits = useMemo(() => diagnostics.flatMap(({ id, error }) =>
    literalOffsets(error, term).map(start => ({ id, start, end: start + term.length }))
  ), [diagnostics, term]);
  const selected = find?.selected;
  const current = selected ? hits.findIndex(hit => hit.id === selected.id && hit.start === selected.start) : -1;
  const position = Math.max(0, current);
  const hit = hits[position];
  const revealed = find?.reveal && current >= 0 ? hit : undefined;
  const rowIndex = hit ? rows.findIndex(row => row.run.id === hit.id) : -1;
  const message = rows[rowIndex]?.run.error;
  function navigateHit(delta: number) {
    if (!hit || !find) return;
    const next = hits[(position + delta + hits.length) % hits.length];
    setFind({ ...find, selected: next, reveal: delta === 0 });
  }
  useLayoutEffect(() => {
    // Only an explicit jump should take focus, never typing or a live refresh.
    if (!find?.reveal || !marker.current) return;
    const details = marker.current.closest("details");
    if (details) details.open = true;
    marker.current.focus({ preventScroll: true });
    marker.current.scrollIntoView({ block: "center" });
  }, [find]);

  // A live update can move the original attempt to a different page. Never
  // focus another row by position, or steal focus after a new interaction.
  useLayoutEffect(() => {
    const target = restoring.current;
    if (!target) return;
    if (target.filters !== query) restoring.current = null;
    else if (page) {
      restoring.current = null;
      if (document.activeElement !== heading.current) return;
      const controls = heading.current?.closest("section")?.querySelectorAll<HTMLButtonElement>(".run-attempts");
      const button = Array.from(controls ?? []).find(item => item.dataset.attempt === target.id);
      const details = button?.closest("article")?.querySelector("details");
      if (details && target.expanded) details.open = true;
      button?.focus({ preventScroll: true });
      button?.scrollIntoView({ block: "center" });
    }
  }, [page, query]);

  function move(next: Query) {
    // The pager may disappear on the next page. Keep keyboard focus with the results.
    heading.current?.focus({ preventScroll: true });
    heading.current?.scrollIntoView({ block: "start" });
    setQuery(next);
  }

  return (
    <section className="panel history" aria-label="运行记录">
      <div className="section-head">
        <div className="run-title">
          <h2 ref={heading} tabIndex={-1} aria-live="polite">Agent 执行记录{page && ` · ${page.total} 次`}</h2>
          <button type="button" className="button compact run-sort" aria-pressed={sort === "duration"}
            title="按筛选结果的耗时从长到短排列，执行中置后。再次点击恢复最新优先"
            onClick={() => setQuery({ ...query, sort: sort === "duration" ? "latest" : "duration", offset: 0 })}>
            <span aria-hidden="true">↓</span>耗时优先
          </button>
          {filtered && <button className="button compact ghost"
            onClick={() => {
              if (startSeq) onScope();
              move({ taskId: "", status: "", offset: 0, sort });
            }}>清除筛选</button>}
        </div>
        <div className="actions">
          <select aria-label="按任务筛选运行记录" value={taskId}
            onChange={e => setQuery({ ...query, taskId: e.target.value, offset: 0, origin: undefined })}>
            <option value="">全部任务</option>
            {taskId && !tasks.some(t => t.id === taskId) && <option value={taskId}>原任务已移除</option>}
            {tasks.map(t => <option key={t.id} value={t.id}>{t.agent_role} · {t.title}</option>)}
          </select>
          <button className="button compact" disabled={loading} onClick={refresh}>
            {loading ? "读取中…" : error ? "重试加载" : "刷新记录"}
          </button>
        </div>
      </div>
      <RunScope events={events} startSeq={startSeq} onScope={onScope} />
      {origin && <div className="run-origin">
        <button type="button" className="button compact" onClick={() => {
          restoring.current = origin;
          move(origin.filters);
        }}>返回原列表</button>
        <span>{labels[origin.filters.status]} · 第 {origin.filters.offset / PAGE_SIZE + 1} 页</span>
      </div>}
      <div role="group" aria-label="按执行状态筛选" className="run-statuses">
        {Object.entries(labels).map(([value, label]) => (
          <button key={value} className="filter-tab" aria-pressed={status === value}
            onClick={() => status !== value && setQuery({ ...query, status: value, offset: 0 })}>
            {label}
          </button>
        ))}
      </div>
      {error && <div role="alert" className="error-note">
        {page ? "刷新失败，当前显示上次读取的结果。" : "记录加载失败。"}{error}
        {!page && offset > 0 && <button className="button compact" onClick={() => move({ ...query, offset: 0 })}>返回第一页</button>}
      </div>}
      {!page && !error && <p className="empty" role="status">正在读取执行记录…</p>}
      {page?.total === 0 && <p className="empty" role="status">
        {filtered ? "没有符合筛选条件的执行记录。请切换任务或清除筛选。" : "暂无执行记录，任务启动后将在这里显示每次尝试。"}
      </p>}
      {finished.length > 0 && <div className="run-insights" role="group" aria-label="本页已结束的执行记录">
        <span>本页已结束 {finished.length} / {rows.length} 次</span>
        {slowest && <button type="button" className="button compact"
          title={slowest.title + " · 耗时条以本页最长记录为基准"}
          aria-label={`定位本页耗时最长 ${duration(max)}，${slowest.title}`}
          onClick={() => {
            longest.current?.focus({ preventScroll: true });
            longest.current?.scrollIntoView({ block: "center" });
          }}>耗时最长 {duration(max)} <span aria-hidden="true">↓</span></button>}
        {reported > 0 && <span>已上报 <strong>{reported.toLocaleString("zh-CN")}</strong> Token</span>}
        {estimated > 0 && <span>平台估算 <strong>{estimated.toLocaleString("zh-CN")}</strong> Token</span>}
        {unreported > 0 && <span>{unreported} 次用量未上报</span>}
      </div>}
      {(find || diagnostics.length > 0) && <div className="run-find" role="search" aria-label="本页错误查找">
        <input type="search" ref={search} aria-label="查找本页错误" placeholder="查找本页错误…"
          title="↑ ↓ 切换匹配，Enter 定位原文，Esc 清空" maxLength={256}
          autoComplete="off" autoCapitalize="none" spellCheck={false} enterKeyHint="search" value={find?.text ?? ""}
          onChange={e => setFind(e.target.value ? { query, text: e.target.value } : undefined)}
          onKeyDown={e => {
            if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229 || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
            if (e.key === "Escape") setFind(undefined);
            else if (hit && ["Enter", "ArrowUp", "ArrowDown"].includes(e.key)) {
              e.preventDefault();
              navigateHit(e.key === "Enter" ? 0 : e.key === "ArrowUp" ? -1 : 1);
            }
          }} />
        <span role="status" aria-atomic="true">{!term ? `${diagnostics.length} 条错误 · 含折叠详情` :
          hit ? `${position + 1} / ${hits.length}` : "本页无匹配"}</span>
        {hit && <>
          <button className="button compact" type="button" aria-label="上一处错误匹配"
            disabled={hits.length < 2} onClick={() => navigateHit(-1)}>↑</button>
          <button className="button compact" type="button" aria-label="下一处错误匹配"
            disabled={hits.length < 2} onClick={() => navigateHit(1)}>↓</button>
          <button className="button compact" type="button" onClick={() => navigateHit(0)}>定位原文</button>
        </>}
        {message && <div className="run-excerpt">
          <strong>第 {offset + rowIndex + 1} 条 · {rows[rowIndex].title}</strong>
          <ErrorExcerpt message={message} hit={hit} />
        </div>}
      </div>}
      {rows.map(row => {
        const { run, title, ms, detail } = row;
        const started = Date.parse(run.started_at);
        return <article className="run-row" key={run.id} tabIndex={-1}
          ref={row === slowest ? longest : null} aria-label={title + " · " + (labels[run.status] ?? run.status)}>
          <div>
            <strong>{title}</strong>
            <small>{run.agent_role} · {Number.isFinite(started) ? new Date(started).toLocaleString("zh-CN") : "开始时间未知"}</small>
            {run.task_id && (run.status === "failed" || run.status === "timeout") &&
              (taskId !== run.task_id || status) && <button className="run-attempts" type="button" data-attempt={run.id}
                aria-label={`查看同任务全部尝试，${title}`}
                onClick={event => {
                  const expanded = !!event.currentTarget.closest("article")?.querySelector("details")?.open;
                  move({ ...query, taskId: run.task_id, status: "", offset: 0,
                    origin: origin ?? { filters: query, id: run.id, expanded } });
                }}>
                查看同任务全部尝试
              </button>}
          </div>
          <div>{run.model || (run.status === "running" ? "正在执行" : "未记录模型")}
            <small>{detail}</small>
            {row.estimated > 0 && <small>平台估算 {row.estimated.toLocaleString("zh-CN")} Token</small>}
          </div>
          <span className="mono run-duration">
            {ms === undefined ? "—" : duration(ms)}
            {ms !== undefined && ms > 0 && <span className="run-track" role="img"
              aria-label={`耗时 ${ms} 毫秒，本页最长 ${max} 毫秒`}>
              <span style={{ width: 100 * ms / max + "%" }} />
            </span>}
          </span>
          <span className="status-pill" data-status={run.status === "timeout" ? "failed" : run.status}>
            {labels[run.status] ?? run.status}
          </span>
          {run.error && <RunError message={run.error} marker={marker}
            hit={revealed?.id === run.id ? revealed : undefined}
            onBack={() => {
              search.current?.focus({ preventScroll: true });
              search.current?.scrollIntoView({ block: "center" });
            }} />}
        </article>;
      })}
      {page && page.total > PAGE_SIZE && <nav className="run-pager" aria-label="执行记录分页">
        <button className="button compact" disabled={!offset}
          onClick={() => move({ ...query, offset: offset - PAGE_SIZE })}>上一页</button>
        <span aria-live="polite">{offset + 1}–{offset + page.items.length} / {page.total}</span>
        <button className="button compact" disabled={offset + PAGE_SIZE >= page.total}
          onClick={() => move({ ...query, offset: offset + PAGE_SIZE })}>下一页</button>
      </nav>}
    </section>
  );
}
