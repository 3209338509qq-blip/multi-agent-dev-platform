import { memo, useEffect, useMemo, useRef, useState } from "react";
import TaskDag from "../components/TaskDag";
import type { AgentRun, Connection, Event, ProjectMetrics, Task } from "../api";
import { buildTaskGraph, ROLES, TASK_STATUS } from "../components/taskGraph";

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
  if (!Number.isFinite(ms) || ms < 0) return null;
  return formatMs(ms);
}

function formatMs(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  const sec = ms / 1000;
  const seconds = Math.round(sec);
  return sec < 60 ? `${sec.toFixed(1)}s` : `${Math.floor(seconds / 60)}m${seconds % 60}s`;
}

export function ProjectMetricsBar({ metrics }: { metrics: ProjectMetrics }) {
  const estimated = metrics.estimated_tokens ?? 0;
  const unreported = metrics.total_tokens === 0 && metrics.runs.some(run => !!run.model);
  return (
    <div className="metrics metrics-mini" aria-label="运行指标">
      <div><span>Agent 执行次数</span><strong>{metrics.total_runs}</strong></div>
      <div><span title="各 Agent 执行耗时之和，含并行任务">累计耗时</span><strong>{formatMs(metrics.total_duration_ms)}</strong></div>
      <div>
        <span>服务商上报 Token</span>
        <strong>{unreported ? "未提供" : metrics.total_tokens.toLocaleString("zh-CN")}</strong>
      </div>
      {estimated > 0 && <small className="usage-estimate">
        已结束运行中，未上报的用量约为 {estimated.toLocaleString("zh-CN")} Token。此估算仅用于预算管理。
      </small>}
    </div>
  );
}

const eventTime = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit",
});

const EventRow = memo(function EventRow({ event: e, label, detail }: {
  event: Event; label: string; detail: string;
}) {
  const timestamp = Date.parse(e.ts);
  return (
    <div data-event-seq={e.seq} className="event-row" data-event-kind={e.type.includes("fail") ? "failed" : e.type.includes("complete") ? "success" : "neutral"}>
      <time dateTime={e.ts}>{Number.isFinite(timestamp) ? eventTime.format(timestamp) : "—"}</time>
      <div>
        {label && <span>{label}</span>}
        <small>{e.type}</small>
        {detail && <p>{detail}</p>}
      </div>
    </div>
  );
});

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
  const [follow, setFollow] = useState(true);
  const logRef = useRef<HTMLDivElement>(null);
  const inspector = useRef<HTMLElement>(null);
  const previousSelection = useRef("");

  useEffect(() => {
    if (selectedId !== previousSelection.current && window.matchMedia("(max-width: 820px)").matches) {
      inspector.current?.focus({ preventScroll: true });
      inspector.current?.scrollIntoView({ block: "start" });
    }
    previousSelection.current = selectedId;
  }, [selectedId]);

  useEffect(() => {
    if (visible && follow) logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [events, selectedId, eventFilter, failuresOnly, visible, follow]);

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
  const search = eventFilter.toLowerCase().trim();
  const eventRows = useMemo(() => {
    if (!visible) return [];
    return events.filter(e => !selected || e.task_id === selected.id).map(e => {
      const role = typeof e.payload?.role === "string" ? e.payload.role : taskMap.get(e.task_id ?? "")?.agent_role;
      const label = [role && ROLES[role]?.name, eventNames[e.type]].filter(Boolean).join(" · ");
      const error = e.payload?.error ?? e.payload?.reason;
      const detail = typeof error === "string" ? error : "";
      return { e, label, detail, text: [e.type, label, detail].join(" ").toLowerCase() };
    });
  }, [visible, events, selected, taskMap]);

  // Keep the filter and expanded row on other tabs without rendering the entire event log.
  if (!visible) return null;
  const visibleEvents = eventRows.filter(({ e, text }) =>
    (!failuresOnly || e.type.endsWith("_failed") || e.type === "task_blocked") && text.includes(search));
  const doneCount = tasks.filter(t => t.status === "success").length;
  const percent = tasks.length ? Math.round(doneCount / tasks.length * 100) : 0;

  return (
    <div className="detail-grid">
      <section className="panel task-progress">
        <div className="section-head">
          <h2>任务进度</h2>
          <span className="mono subtle">{doneCount}/{tasks.length} 已完成</span>
        </div>
        <div className="progress-track" role="progressbar" aria-label="任务完成度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
          <div className="progress-fill" style={{ width: `${percent}%` }} />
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
            const hasOutput = t.output_data && Object.keys(t.output_data).length > 0;
            return (
              <li key={t.id} className="task-row">
                <span className="role-mark" data-status={t.status} aria-hidden="true">{role.code}</span>
                <div className="task-copy">
                  <button className="task-open" aria-pressed={selectedId === t.id}
                    onClick={() => setSelectedId(selectedId === t.id ? "" : t.id)}>{role.name} ›</button>
                  <small>{t.title} · {t.dependency_ids.length ? t.dependency_ids.length + " 个依赖" : "入口任务"}</small>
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
                              #{idx + 1} {run.agent_role.toUpperCase()} · {run.status} · {formatMs(run.duration_ms)}
                              {(run.total_tokens ?? run.prompt_tokens + run.completion_tokens) > 0 && ` · ${(run.total_tokens ?? run.prompt_tokens + run.completion_tokens)} tok`}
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
                  {t.retry_count > 0 && <small className="subtle mono">×{t.retry_count}</small>}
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
            <div>已重试 {selected.retry_count} / {selected.max_retries} 次</div>
            {selected.output_data ? <details className="task-diagnostic" key={selected.id}>
              <summary>查看任务产出</summary>
              <pre>{JSON.stringify(selected.output_data, null, 2)}</pre>
            </details> : <p className="subtle">暂无任务产出</p>}
            <button className="button compact" onClick={onShowRuns}>查看该任务的执行记录</button>
          </div>
        </section>}
        <section className="panel">
          <div className="section-head">
            <h2>{selected ? "任务事件" : "实时事件"}</h2>
            <span className="subtle" role="status">{connectionLabels[connection]} · {visibleEvents.length} 条</span>
          </div>
          <div className="event-filter">
            <input className="search-input" type="search" aria-label="筛选事件类型"
              placeholder="搜索角色、事件或错误信息" value={eventFilter} onChange={e => setEventFilter(e.target.value)} />
            <button type="button" className="button compact" aria-pressed={failuresOnly}
              onClick={() => setFailuresOnly(value => !value)}>只看失败与阻塞</button>
          </div>
          <div ref={logRef} onScroll={event => {
            const el = event.currentTarget;
            setFollow(el.scrollHeight - el.clientHeight - el.scrollTop < 30);
          }} role="log" aria-label="实时事件" className="event-log">
            {visibleEvents.map(({ e, label, detail }) => (
              <EventRow key={e.seq} event={e} label={label} detail={detail} />
            ))}
            {visibleEvents.length === 0 && <p className="empty">{eventFilter || failuresOnly ? "没有匹配的事件" : "暂无事件"}</p>}
          </div>
          {!follow && <button className="button compact resume-events" onClick={() => setFollow(true)}>回到最新事件 ↓</button>}
        </section>
      </div>
    </div>
  );
});
