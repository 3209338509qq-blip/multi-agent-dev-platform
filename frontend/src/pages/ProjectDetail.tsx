import RunHistory from "./RunHistory";
import QualityPanel from "./QualityPanel";
import ProjectArtifacts from "./ProjectArtifacts";
import { useEffect, useState, useCallback, useRef } from "react";
import { getProject, runProject, cancelProject, connectWS, type Project, type Task, type Event } from "../api";
import { projectStatus } from "../status";

const TASK_STATUS: Record<string, string> = {
  pending: "等待", running: "执行中", success: "成功", failed: "失败",
  retrying: "重试中", blocked: "阻塞", cancelled: "已取消",
};

const ROLES: Record<string, { name: string; code: string }> = {
  pm: { name: "需求分析", code: "PM" }, architect: { name: "架构设计", code: "AR" },
  backend: { name: "后端开发", code: "BE" }, frontend: { name: "前端开发", code: "FE" },
  test: { name: "自动测试", code: "QA" }, review: { name: "代码审查", code: "CR" },
  debug: { name: "问题修复", code: "DB" }, git: { name: "Git 交付", code: "GT" },
};

function formatDuration(start: string | null, end: string | null): string | null {
  if (!start || !end) return null;
  const ms = new Date(end).getTime() - new Date(start).getTime();
  if (!Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1000) return `${ms}ms`;
  const sec = ms / 1000;
  return sec < 60 ? `${sec.toFixed(1)}s` : `${Math.floor(sec / 60)}m${Math.round(sec % 60)}s`;
}

export default function ProjectDetail({ projectId, onBack }: { projectId: string; onBack: () => void }) {
  const [project, setProject] = useState<(Project & { tasks: Task[] }) | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [pendingAction, setPendingAction] = useState<"run" | "cancel" | null>(null);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [view, setView] = useState("任务协作");
  const [selectedId, setSelectedId] = useState("");
  const [eventFilter, setEventFilter] = useState("");
  const logRef = useRef<HTMLDivElement>(null);
  const requestId = useRef(0);

  const load = useCallback(async () => {
    const id = ++requestId.current;
    try {
      const updated = await getProject(projectId);
      if (id === requestId.current) {
        setProject(updated);
        setLoadError("");
      }
    } catch (err) {
      if (id === requestId.current) setLoadError(String(err));
    }
  }, [projectId]);

  useEffect(() => {
    let refresh: number | undefined;
    void load();
    const close = connectWS(projectId, (event) => {
      setEvents(previous => [...previous, event]);
      if (event.type.startsWith("task_") || event.type.startsWith("project_")) {
        window.clearTimeout(refresh);
        refresh = window.setTimeout(load, 100);
      }
    }, load);
    return () => {
      close();
      window.clearTimeout(refresh);
      requestId.current++;
    };
  }, [projectId, load]);

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [events, selectedId, eventFilter, view]);

  const handleAction = async (action: "run" | "cancel") => {
    setPendingAction(action);
    setError("");
    try {
      await (action === "run" ? runProject(projectId) : cancelProject(projectId));
    } catch (err) {
      setError(String(err));
    } finally {
      await load();
      setPendingAction(null);
    }
  };

  if (!project) {
    return loadError ? (
      <div className="page-stack" role="alert">
        <button onClick={onBack} className="back-link">← 返回列表</button>
        <p className="error-note">{loadError}</p>
        <button className="button" onClick={load}>重新加载</button>
      </div>
    ) : <p className="empty" role="status">加载中…</p>;
  }

  const tasks = project.tasks || [];
  const selected = tasks.find(t => t.id === selectedId);
  const visibleEvents = events.filter(e =>
    (!selected || e.task_id === selected.id) && e.type.includes(eventFilter.toLowerCase().trim()));
  const activeSkills = new Map<string, string[]>();
  let usage: { used: number; limit: number } | undefined;
  for (const event of events) {
    if (event.type === "project_started") usage = undefined;
    const { run_tokens, token_budget } = event.payload ?? {};
    if (typeof run_tokens === "number" && typeof token_budget === "number") {
      usage = { used: run_tokens, limit: token_budget };
    }
    const ids = event.payload?.skill_ids;
    if (event.type === "agent_started" && event.task_id && Array.isArray(ids)) {
      activeSkills.set(event.task_id, ids.filter((id): id is string => typeof id === "string"));
    }
  }
  const doneCount = tasks.filter(t => t.status === "success").length;
  const percent = tasks.length ? Math.round(doneCount / tasks.length * 100) : 0;

  return (
    <div className="page-stack">
      <button onClick={onBack} className="back-link">← 返回列表</button>

      <section className="project-heading">
        <div>
          <p className="eyebrow">研发工作台 / 项目详情</p>
          <h1>{project.name}</h1>
          <p className="requirement">{project.requirement}</p>
          {usage && <p className="subtle mono" title="按模型服务已返回的用量统计">
            本次运行 Token 用量 {usage.used.toLocaleString("zh-CN")}
            {usage.limit > 0 && ` / ${usage.limit.toLocaleString("zh-CN")}`}
            {usage.limit > 0 && usage.used >= usage.limit && "（已达到预算）"}
          </p>}
        </div>
        <div className="actions">
          <span className="status-pill" data-status={project.status}>{projectStatus(project.status)}</span>
          {["planning", "failed", "cancelled"].includes(project.status) && (
            <button onClick={() => handleAction("run")} disabled={pendingAction !== null} className="button primary">
              {pendingAction === "run" ? "启动中..." : project.status === "planning" ? "运行 Agent" : "重新运行"}
            </button>
          )}
          {["architecting", "coding", "testing", "reviewing"].includes(project.status) && (
            <button onClick={() => handleAction("cancel")} disabled={pendingAction !== null} className="button">
              {pendingAction === "cancel" ? "取消中..." : "取消运行"}
            </button>
          )}
        </div>
      </section>

      {error && <p role="alert" className="error-note">{error}</p>}
      {loadError && <div role="alert" className="error-note">
        项目状态刷新失败，当前信息可能已过期。{loadError}
        <button className="button compact" onClick={load}>重新加载</button>
      </div>}

      <nav className="filter-tabs work-views" aria-label="项目视图">
        {["任务协作", "运行历史", "测试与审查"].map(name => (
          <button key={name} className="filter-tab" aria-pressed={view === name}
            onClick={() => setView(name)}>{name}</button>
        ))}
      </nav>
      {view === "运行历史" && <RunHistory projectId={projectId} tasks={tasks}
        initialTask={selected?.id ?? ""} revision={events.length} />}
      {view === "测试与审查" && <QualityPanel tasks={tasks} />}
      {view === "任务协作" && <div className="detail-grid">
        <section className="panel">
          <div className="section-head">
            <h2>任务进度</h2>
            <span className="mono subtle">{doneCount}/{tasks.length} 已完成</span>
          </div>
          <div className="progress-track" role="progressbar" aria-label="任务完成度" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
            <div className="progress-fill" style={{ width: `${percent}%` }} />
          </div>
          {tasks.length > 1 && (
            <div className="pipeline-strip" aria-label="Agent 流水线阶段">
              {tasks.map(t => {
                const role = ROLES[t.agent_role] ?? { name: t.agent_role, code: "··" };
                return (
                  <button key={t.id} className="pipeline-step" data-status={t.status}
                    aria-pressed={selectedId === t.id} onClick={() => setSelectedId(selectedId === t.id ? "" : t.id)}>
                    <span className="pipeline-step-dot" aria-hidden="true" />
                    <span className="pipeline-step-copy">
                      <strong>{role.code} · {role.name}</strong>
                      <small>{TASK_STATUS[t.status] ?? t.status}</small>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          <ul className="task-list">
            {tasks.map(t => {
              const role = ROLES[t.agent_role] ?? { name: t.agent_role, code: "··" };
              const skills = activeSkills.get(t.id) ?? [];
              const diagnostic = t.agent_role === "test" ? t.output_data?.output : undefined;
              const duration = formatDuration(t.started_at, t.finished_at);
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
                  </div>
                  <div className="task-meta">
                    {duration && <span className="task-duration">{duration}</span>}
                    <span className="status-pill" data-status={t.status}>{TASK_STATUS[t.status] ?? t.status}</span>
                    {t.retry_count > 0 && <small className="subtle mono">×{t.retry_count}</small>}
                  </div>
                </li>
              );
            })}
          </ul>
          {tasks.length === 0 && <p className="empty">等待 PM 创建任务</p>}
        </section>

        <div className="task-inspector">
          {selected && <section className="panel" aria-label="任务详情">
            <div className="section-head">
              <h2>{selected.title}</h2>
              <button className="button compact" onClick={() => setSelectedId("")}>取消筛选</button>
            </div>
            <div className="inspect-body">
              {selected.description && <p>{selected.description}</p>}
              <div>上游任务 · {selected.dependency_ids.length ? selected.dependency_ids.map(id => {
                const parent = tasks.find(task => task.id === id);
                return parent ? <button className="task-open" key={id} onClick={() => setSelectedId(id)}>
                  {parent.title}（{TASK_STATUS[parent.status]}）
                </button> : id;
              }) : "无"}</div>
              <div>已重试 {selected.retry_count} / {selected.max_retries} 次</div>
              {selected.output_data ? <details className="task-diagnostic" key={selected.id}>
                <summary>查看任务产出</summary>
                <pre>{JSON.stringify(selected.output_data, null, 2)}</pre>
              </details> : <p className="subtle">暂无任务产出</p>}
              <button className="button compact" onClick={() => setView("运行历史")}>查看该任务的执行记录</button>
            </div>
          </section>}
          <section className="panel">
          <div className="section-head">
            <h2>{selected ? "任务事件" : "实时事件"}</h2>
            <span className="mono subtle">{visibleEvents.length}</span>
          </div>
          <div className="event-filter">
            <input className="search-input" type="search" aria-label="筛选事件类型"
              placeholder="筛选事件，如 failed" value={eventFilter} onChange={e => setEventFilter(e.target.value)} />
          </div>
          <div ref={logRef} role="log" aria-label="实时事件" className="event-log">
            {visibleEvents.map(e => (
              <div key={e.seq} data-event-seq={e.seq} className="event-row" data-event-kind={e.type.includes("fail") ? "failed" : e.type.includes("complete") ? "success" : "neutral"}>
                <time dateTime={e.ts}>{new Date(e.ts).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
                <span>{e.type}</span>
              </div>
            ))}
            {visibleEvents.length === 0 && <p className="empty">{eventFilter ? "没有匹配的事件" : "暂无事件"}</p>}
          </div>
        </section>
        </div>
      </div>}

      <ProjectArtifacts key={projectId} projectId={projectId} projectStatus={project.status} />
    </div>
  );
}
