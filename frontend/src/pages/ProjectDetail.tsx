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
  const logRef = useRef<HTMLDivElement>(null);
  const requestId = useRef(0);

  const load = useCallback(async () => {
    const id = ++requestId.current;
    try {
      const updated = await getProject(projectId);
      if (id === requestId.current) setProject(updated);
    } catch (err) {
      if (id === requestId.current) setError(String(err));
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
    });
    return () => {
      close();
      window.clearTimeout(refresh);
      requestId.current++;
    };
  }, [projectId, load]);

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight });
  }, [events]);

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
    return error ? (
      <div className="page-stack" role="alert">
        <button onClick={onBack} className="back-link">← 返回列表</button>
        <p className="error-note">{error}</p>
      </div>
    ) : <p className="empty" role="status">加载中…</p>;
  }

  const tasks = project.tasks || [];
  const activeSkills = new Map<string, string[]>();
  for (const event of events) {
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

      <div className="detail-grid">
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
                  <div key={t.id} className="pipeline-step" data-status={t.status}>
                    <span className="pipeline-step-dot" aria-hidden="true" />
                    <div className="pipeline-step-copy">
                      <strong>{role.code} · {role.name}</strong>
                      <small>{TASK_STATUS[t.status] ?? t.status}</small>
                    </div>
                  </div>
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
                    <strong>{role.name}</strong>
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

        <section className="panel">
          <div className="section-head">
            <h2>实时事件</h2>
            <span className="mono subtle">{events.length}</span>
          </div>
          <div ref={logRef} role="log" aria-label="实时事件" className="event-log">
            {events.map(e => (
              <div key={e.seq} data-event-seq={e.seq} className="event-row" data-event-kind={e.type.includes("fail") ? "failed" : e.type.includes("complete") ? "success" : "neutral"}>
                <time dateTime={e.ts}>{new Date(e.ts).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</time>
                <span>{e.type}</span>
              </div>
            ))}
            {events.length === 0 && <p className="empty">暂无事件</p>}
          </div>
        </section>
      </div>

      <ProjectArtifacts key={projectId} projectId={projectId} projectStatus={project.status} />
    </div>
  );
}
