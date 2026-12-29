import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import NumberFlow from "@number-flow/react";
import TaskDag from "../components/TaskDag";
import type { AgentRun, Connection, Event, ProjectMetrics, Task } from "../api";
import { buildTaskGraph, ROLES, TASK_STATUS } from "../components/taskGraph";
import { projectStatus } from "../status";
import { runTimeline } from "./runTimeline";
import { escapeSearch } from "./textSearch";
import "./ProjectTasks.css";

const progressTiming = { duration: 320, easing: "cubic-bezier(0.22, 1, 0.36, 1)" };
const digitFade = { duration: 140, easing: "ease-out" };

const eventNames: Record<string, string> = {
  project_created: "创建项目", project_started: "开始运行", project_completed: "交付完成",
  project_cancelled: "运行已取消", project_failed: "运行失败", agent_started: "开始执行",
  agent_completed: "执行完成", agent_failed: "执行失败", task_started: "任务启动",
  task_completed: "任务完成", task_failed: "任务失败", task_blocked: "任务阻塞",
  task_retrying: "准备重试", task_cancelled: "任务取消",
};
const connectionLabels = { live: "实时同步", connecting: "连接中", polling: "定时同步", offline: "已断开，正在重连" };

function formatDuration(start: string | null, end: string | null): string | null {
  if (!start || !end) return null;
  const ms = new Date(end).getTime() - new Date(start).getTime();
  if (!Number.isFinite(ms) || ms <= 0) return null;
  return formatMs(ms);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function formatMs(ms: number): string {
  // Interrupted attempts can have a finish timestamp but retain the default zero.
  if (!isCount(ms) || !ms) return "—";
  if (ms < 1000) return `${ms}ms`;
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return `${(tenths / 10).toFixed(1)}s`;
  const seconds = Math.round(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, "0")}m${String(seconds % 60).padStart(2, "0")}s`;
}

function runTokens(run: AgentRun) {
  const { prompt_tokens: input, completion_tokens: output, total_tokens: total } = run;
  const parts = isCount(input) && isCount(output) ? input + output : 0;
  return Math.max(parts, isCount(total) ? total : 0);
}

function attemptSummary(run: AgentRun) {
  const status = run.status === "timeout" ? "超时" : TASK_STATUS[run.status] ?? run.status;
  const label = `${run.agent_role.toUpperCase()} · ${status}`;
  if (run.status === "running") return label;
  const tokens = runTokens(run);
  const usage = tokens ? `${tokens.toLocaleString("zh-CN")} Token` : run.model ? "用量未上报" : "";
  return [label, formatMs(run.duration_ms), usage].filter(Boolean).join(" · ");
}

function retrySummary(task: Task, runs: AgentRun[]) {
  // The metrics feed spans every project run, including separate debug attempts
  // on a test task. Only attribute a timeout to the current task attempt.
  const latest = runs[runs.length - 1];
  const current = latest?.agent_role === task.agent_role && task.started_at &&
    Date.parse(latest.started_at) === Date.parse(task.started_at);
  const count = task.retry_count;
  if (current && latest.status === "timeout" && task.status === "failed") {
    return count > 0 ? `重试 ${count} 次后超时` : "执行超时";
  }
  if (!isCount(count) || !count) return null;
  if (task.status === "retrying") {
    return `${current && latest.status === "timeout" ? "超时 · " : ""}等待第 ${count} 次重试`;
  }
  if (task.status === "running") return `第 ${count} 次重试中`;
  if (task.status === "cancelled" || task.status === "blocked") return "重试中断";
  if (task.status !== "success") return `重试 ${count} 次`;
  const previous = runs.slice(-count - 1, -1);
  const timeout = current && latest.status === "success" && previous.length === count &&
    previous.every(run => run.agent_role === task.agent_role && ["failed", "timeout"].includes(run.status)) &&
    previous.some(run => run.status === "timeout");
  return `${timeout ? "曾超时 · " : ""}重试 ${count} 次后成功`;
}

export function ProjectMetricsBar({ metrics }: { metrics: ProjectMetrics }) {
  const estimated = isCount(metrics.estimated_tokens) ? metrics.estimated_tokens : 0;
  const runs = metrics.runs ?? [];
  const active = runs.filter(run => run.status === "running").length;
  const reported = isCount(metrics.total_tokens) && metrics.total_tokens > 0;
  const missing = runs.some(run => run.status !== "running" && run.model && !runTokens(run));
  const pending = active > 0 && !missing && !estimated;
  const duration = active && !metrics.total_duration_ms ? "执行中" : formatMs(metrics.total_duration_ms);
  return (
    <div className="metrics metrics-mini" aria-label="运行指标">
      <div><span title="Agent 执行次数"><span className="metric-prefix">Agent </span>执行次数</span><strong>{metrics.total_runs}</strong></div>
      <div>
        <span title="各 Agent 执行耗时之和，含并行任务">累计耗时</span>
        <strong className="metric-duration" data-long={duration.length > 6}>{duration}</strong>
      </div>
      <div>
        <span title="服务商上报 Token"><span className="metric-prefix">服务商</span>上报 Token</span>
        <strong>{reported ? metrics.total_tokens.toLocaleString("zh-CN") : pending ? "待上报" : "未提供"}</strong>
      </div>
      {(active > 0 || (reported && missing) || estimated > 0) && <small className="usage-estimate">
        {active > 0 && `${active} 次执行中，耗时和用量将在结束后更新。`}
        {reported && missing && "部分模型执行未上报用量。"}
        {estimated > 0 && `已结束运行中，未上报的用量约为 ${estimated.toLocaleString("zh-CN")} Token。此估算仅用于预算管理。`}
      </small>}
    </div>
  );
}

const eventTime = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});

function describeEvent(e: Event, taskRole?: string) {
  const role = typeof e.payload?.role === "string" ? e.payload.role : taskRole;
  const label = [role && ROLES[role]?.name, eventNames[e.type]].filter(Boolean).join(" · ");
  const error = e.payload?.error ?? e.payload?.reason;
  return { role, label, detail: typeof error === "string" ? error : "" };
}

// Highlight one occurrence per field so even a very repetitive traceback has
// a bounded number of DOM nodes. Use the original text's Unicode offsets.
function highlight(text: string, pattern: RegExp | null) {
  const match = pattern?.exec(text);
  if (!match) return text;
  return <>{text.slice(0, match.index)}<mark>{match[0]}</mark>{text.slice(match.index + match[0].length)}</>;
}

const EventRow = memo(function EventRow({ event: e, taskRole, pattern }: {
  event: Event; taskRole?: string; pattern: RegExp | null;
}) {
  const { role, label, detail } = describeEvent(e, taskRole);
  const timestamp = Date.parse(e.ts);
  return (
    <div data-event-seq={e.seq} className="event-row" data-event-kind={e.type.includes("fail") ? "failed" : e.type.includes("complete") ? "success" : "neutral"}>
      <time dateTime={e.ts}>{Number.isFinite(timestamp) ? eventTime.format(timestamp) : "—"}</time>
      <div>
        {label && <span>{highlight(label, pattern)}</span>}
        {role && pattern?.test(role) && <code>{highlight(role, pattern)}</code>}
        <small>{highlight(e.type, pattern)}</small>
        {detail && <p>{highlight(detail, pattern)}</p>}
      </div>
    </div>
  );
});

const BATCH = 100;

// Replay is append-only. Pin both ends of the visible slice while the user is
// reading, including on a partially filled page, so incoming rows never evict it.
function useEventWindow(total: number, scope: string, visible: boolean) {
  const log = useRef<HTMLDivElement>(null);
  const position = useRef(0);
  const followed = useRef({ scope: "", end: 0 });
  const [page, setPage] = useState<{ start: number; end: number }>();
  const end = page?.end ?? total;
  const start = page?.start ?? Math.max(0, end - BATCH);

  useLayoutEffect(() => { setPage(undefined); }, [scope]);
  useLayoutEffect(() => {
    const el = log.current;
    if (!visible || !el) {
      followed.current = { scope: "", end: 0 };
      return;
    }
    // Writing the same position can interrupt a native smooth scroll in WebKit.
    if (!page) {
      el.scrollTop = el.scrollHeight;
      // The latest traceback can be taller than the log. Show its first hit
      // on a new result without moving the surrounding page or search field.
      if (followed.current.scope !== scope || followed.current.end !== end) {
        const hit = el.lastElementChild?.querySelector("mark")?.getClientRects()[0];
        if (hit) {
          const offset = hit.top - el.getBoundingClientRect().top;
          if (offset < 0) el.scrollTop += offset - 24;
        }
        followed.current = { scope, end };
      }
      position.current = el.scrollTop;
    } else if (el.scrollTop !== position.current) el.scrollTop = position.current;
  }, [visible, page, scope, end]);

  function onScroll() {
    const el = log.current;
    if (!visible || !el || (!page && el.scrollTop === position.current)) return;
    position.current = el.scrollTop;
    const bottom = el.scrollHeight - el.clientHeight - el.scrollTop < 12;
    if (!bottom && !page) setPage({ start, end });
    if (bottom && page && end === total && el.scrollTop > 0) setPage(undefined);
  }

  function move(direction: "older" | "next" | "latest") {
    position.current = 0;
    if (direction === "older") setPage({ start: Math.max(0, start - BATCH), end: start });
    else if (direction === "next") setPage({ start: end, end: Math.min(end + BATCH, total) });
    else setPage(undefined);
    log.current?.focus({ preventScroll: true });
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key !== "Home" && event.key !== "End") return;
    event.preventDefault();
    const el = event.currentTarget;
    el.scrollTop = event.key === "Home" ? 0 : el.scrollHeight;
    onScroll();
  }

  return { log, onScroll, onKeyDown, move, start, end, paused: !!page };
}

type Props = {
  visible: boolean;
  tasks: Task[];
  metrics: ProjectMetrics | null;
  events: Event[];
  connection: Connection;
  activeSkills: Map<string, string[]>;
  selectedId: string;
  setSelectedId: (id: string) => void;
  onShowRuns: () => void;
};

export default memo(function ProjectTasks({
  visible, tasks, metrics, events, connection, activeSkills, selectedId, setSelectedId, onShowRuns,
}: Props) {
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const [eventFilter, setEventFilter] = useState("");
  const [failuresOnly, setFailuresOnly] = useState(false);
  const [round, setRound] = useState("");
  // The event feed is immutable and append-only. Keep a stable search space
  // during manual pause, even when changing filters or switching tabs.
  const [snapshot, setSnapshot] = useState<Event[]>();
  const history = snapshot ?? events;
  const searchInput = useRef<HTMLInputElement>(null);
  const inspector = useRef<HTMLElement>(null);
  const previousSelection = useRef("");

  useEffect(() => {
    if (selectedId !== previousSelection.current && window.matchMedia("(max-width: 820px)").matches) {
      inspector.current?.focus({ preventScroll: true });
      inspector.current?.scrollIntoView({ block: "start" });
    }
    previousSelection.current = selectedId;
  }, [selectedId]);

  const graph = useMemo(() => buildTaskGraph(tasks), [tasks]);
  const taskMap = graph.byId;
  const runsByTask = useMemo(() => {
    const groups = new Map<string, AgentRun[]>();
    for (const run of metrics?.runs ?? []) {
      const runs = groups.get(run.task_id);
      if (runs) runs.push(run);
      else groups.set(run.task_id, [run]);
    }
    return groups;
  }, [metrics]);

  const selected = taskMap.get(selectedId);
  const search = eventFilter.trim();
  const pattern = useMemo(() => search ? new RegExp(escapeSearch(search), "iu") : null, [search]);
  const rounds = useMemo(() => visible ? runTimeline(history) : [], [visible, history]);
  const matches = useMemo(() => {
    if (!visible) return [];
    if (!round && !selected && !failuresOnly && !pattern) return history;
    const index = rounds.findIndex(r => String(r.start?.seq ?? r.end?.seq) === round);
    if (round && index < 0) return [];
    // Timeline is newest first. A lost terminal event ends at the next start.
    // With only a terminal snapshot, never infer which earlier events belong to it.
    const first = round ? Number(round) : 0;
    const last = rounds[index]?.end?.seq ?? ((rounds[index - 1]?.start?.seq ?? Infinity) - 1);
    return history.filter(e => {
      if (e.seq < first || e.seq > last || (selected && e.task_id !== selected.id)) return false;
      if (failuresOnly && !e.type.endsWith("_failed") && e.type !== "task_blocked") return false;
      if (!pattern) return true;
      const { role, label, detail } = describeEvent(e, taskMap.get(e.task_id ?? "")?.agent_role);
      return pattern.test([e.type, label, detail, role].join(" "));
    });
  }, [visible, history, selected, taskMap, rounds, round, failuresOnly, pattern]);
  const stream = useEventWindow(matches.length, JSON.stringify([selected?.id, round, failuresOnly, search]), visible);
  const paused = !!snapshot || stream.paused;
  const filtered = round || search || failuresOnly;

  // Keep the filter and expanded row on other tabs without rendering the entire event log.
  if (!visible) return null;
  const doneCount = tasks.filter(t => t.status === "success").length;
  const percent = tasks.length ? Math.round(doneCount / tasks.length * 100) : 0;

  return (
    <div className="detail-grid">
      <section className="panel task-progress">
        <div className="section-head">
          <h2>任务进度</h2>
          <div className="task-completion mono">
            <span className="subtle">{doneCount}/{tasks.length} 已完成</span>
            {tasks.length > 0 && <strong className="task-percent" aria-hidden="true">
              <NumberFlow value={percent} locales="zh-CN" transformTiming={progressTiming} opacityTiming={digitFade} />%
            </strong>}
          </div>
        </div>
        <div className="progress-track" role="progressbar" aria-label="任务完成度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
          <div className="progress-fill" style={{ transform: `scaleX(${percent / 100})` }} />
        </div>
        {tasks.length > 1 && <TaskDag graph={graph} selectedId={selectedId} onSelect={setSelectedId} />}
      </section>
      <section className="panel" aria-label="任务列表">
        <ul className="task-list">
          {graph.ordered.map(t => {
            const role = ROLES[t.agent_role] ?? { name: t.agent_role, code: "··" };
            const skills = activeSkills.get(t.id) ?? [];
            const diagnostic = t.agent_role === "test" ? t.output_data?.output : undefined;
            const duration = formatDuration(t.started_at, t.finished_at);
            const isExpanded = expandedTaskId === t.id;
            const taskRuns = runsByTask.get(t.id) ?? [];
            const retry = retrySummary(t, taskRuns);
            const hasOutput = t.output_data && Object.keys(t.output_data).length > 0;
            return (
              <li key={t.id} className="task-row">
                <span className="role-mark" data-status={t.status} aria-hidden="true">{role.code}</span>
                <div className="task-copy">
                  <button className="task-open" aria-pressed={selectedId === t.id}
                    onClick={() => setSelectedId(selectedId === t.id ? "" : t.id)}>{role.name} ›</button>
                  <small>{t.title} · {t.dependency_ids.length ? t.dependency_ids.length + " 个依赖" : "入口任务"}</small>
                  {retry && <button type="button" className="task-retry-link"
                    title="查看该任务的执行记录" aria-label={`${t.title}，${retry}，查看执行记录`}
                    onClick={() => { setSelectedId(t.id); onShowRuns(); }}>
                    {retry} ›
                  </button>}
                  {skills.length > 0 && <small className="task-skills">技能 · {skills.join(" · ")}</small>}
                  {t.error && <p className="task-error">{t.error}</p>}
                  {t.error && typeof diagnostic === "string" && diagnostic && (
                    <details className="task-diagnostic">
                      <summary>查看测试诊断</summary>
                      <pre>{diagnostic}</pre>
                    </details>
                  )}
                  {isExpanded && (hasOutput || taskRuns.length > 0) && (
                    <div className="task-detail-box">
                      {taskRuns.length > 0 && (
                        <div className="run-chips">
                          {taskRuns.map((run, idx) => (
                            <span key={run.id} className="run-chip">
                              #{idx + 1} {attemptSummary(run)}
                            </span>
                          ))}
                        </div>
                      )}
                      {hasOutput && (
                        <pre>{JSON.stringify(t.output_data, null, 2).slice(0, 3000)}</pre>
                      )}
                    </div>
                  )}
                </div>
                <div className="task-meta">
                  {duration && <span className="task-duration">{duration}</span>}
                  <span className="status-pill" data-status={t.status}>{TASK_STATUS[t.status] ?? t.status}</span>
                  {(hasOutput || taskRuns.length > 0) && (
                    <button
                      type="button"
                      className="button compact ghost"
                      onClick={() => setExpandedTaskId(isExpanded ? null : t.id)}
                    >
                      {isExpanded ? "收起" : "详情"}
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
        {tasks.length === 0 && <p className="empty">等待 PM 创建任务</p>}
      </section>

      <div className="task-inspector">
        {selected && <section className="panel" ref={inspector} tabIndex={-1} aria-label="任务详情">
          <div className="section-head">
            <h2>{selected.title}</h2>
            <button className="button compact" onClick={() => setSelectedId("")}>取消筛选</button>
          </div>
          <div className="inspect-body">
            {selected.description && <p>{selected.description}</p>}
            <div>上游任务 · {selected.dependency_ids.length ? selected.dependency_ids.map(id => {
              const parent = taskMap.get(id);
              return parent ? <button className="task-open" key={id} onClick={() => setSelectedId(id)}>
                {parent.title}（{TASK_STATUS[parent.status]}）
              </button> : id;
            }) : "无"}</div>
            <div>{selected.status === "retrying" && selected.retry_count > 0
              ? `等待第 ${selected.retry_count} 次重试，最多 ${selected.max_retries} 次`
              : `已重试 ${selected.retry_count} / ${selected.max_retries} 次`}</div>
            {selected.output_data ? <details className="task-diagnostic" key={selected.id}>
              <summary>查看任务产出</summary>
              <pre>{JSON.stringify(selected.output_data, null, 2)}</pre>
            </details> : <p className="subtle">暂无任务产出</p>}
            <button className="button compact" onClick={onShowRuns}>查看该任务的执行记录</button>
          </div>
        </section>}
        <section className="panel event-stream">
          <div className="section-head">
            <h2>{selected ? "任务事件" : "实时事件"}</h2>
            <span className="subtle" role="status" aria-live={paused ? "off" : "polite"}>
              {connectionLabels[connection]} · {matches.length} 条
            </span>
          </div>
          <div className="event-filter">
            <input className="search-input" type="search" aria-label="筛选事件类型" ref={searchInput}
              placeholder="搜索角色、事件或错误信息" maxLength={255} autoComplete="off" spellCheck={false}
              value={eventFilter} onChange={e => setEventFilter(e.target.value)} />
            {rounds.length > 0 && <select aria-label="事件轮次" value={round} onChange={e => setRound(e.target.value)}>
              <option value="">全部轮次</option>
              {rounds.map(({ start, end, number, beforeStart, incomplete }) =>
                <option key={start?.seq ?? end?.seq} value={start?.seq ?? end?.seq}>
                  {beforeStart ? "启动前取消" : `第 ${number} 次运行 · ${!start ? "仅有结果" :
                    end ? projectStatus(end.type.slice("project_".length)) : incomplete ? "未记录结果" : "执行中"}`}
                </option>)}
            </select>}
            <button type="button" className="button compact" aria-pressed={failuresOnly}
              onClick={() => setFailuresOnly(value => !value)}>只看失败与阻塞</button>
          </div>
          <div ref={stream.log} onScroll={stream.onScroll} onKeyDown={stream.onKeyDown} tabIndex={0} role="log" aria-label="实时事件"
            aria-live={paused ? "off" : "polite"} className="event-log">
            {matches.slice(stream.start, stream.end).map(e => (
              <EventRow key={e.seq} event={e} taskRole={taskMap.get(e.task_id ?? "")?.agent_role} pattern={pattern} />
            ))}
            {!matches.length && <p className="empty">{filtered ? "没有匹配的事件" : "暂无事件"}</p>}
          </div>
          {(stream.start > 0 || matches.length > stream.end) && <div className="event-pager">
            <button className="button compact" type="button" disabled={!stream.start} onClick={() => stream.move("older")}>更早事件</button>
            <span className="mono" role="status" aria-live={paused ? "off" : "polite"}>{stream.start + 1}–{stream.end} / {matches.length}</span>
            <button className="button compact" type="button" disabled={stream.end >= matches.length} onClick={() => stream.move("next")}>后续事件</button>
          </div>}
          {(history.length > 0 || filtered) && <div className="event-controls">
            {filtered && <button type="button" className="button compact ghost" onClick={() => {
              setEventFilter(""); setFailuresOnly(false); setRound(""); searchInput.current?.focus();
            }}>清除事件筛选</button>}
            {paused && <span className="event-paused">
              {snapshot ? "已暂停跟随" : "正在回看"}
              {snapshot && events.length > snapshot.length && ` · 共新增 ${events.length - snapshot.length} 条`}
              {!snapshot && matches.length > stream.end && ` · 后续 ${matches.length - stream.end} 条`}
            </span>}
            {history.length > 0 && <button type="button" className="button compact event-follow"
              title={paused ? "恢复跟随当前筛选的最新事件" : "暂停更新列表，仍在后台接收全部事件"}
              onClick={() => {
                if (!paused) setSnapshot(events);
                else { setSnapshot(undefined); stream.move("latest"); }
              }}>
              {paused ? "回到最新事件 ↓" : "暂停跟随"}
            </button>}
          </div>}
        </section>
      </div>
    </div>
  );
});
