import { useEffect, useState } from "react";
import { listRuns, type Task } from "../api";

const PAGE_SIZE = 10;
const labels: Record<string,string> = {
  running: "执行中", success: "成功", timeout: "超时", failed: "失败", cancelled: "已取消",
};

type Props = {
  projectId: string;
  tasks: Task[];
  initialTask: string;
  revision: number;
};

export default function RunHistory({ projectId, tasks, initialTask, revision }: Props) {
  const [taskId, setTaskId] = useState(initialTask);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Awaited<ReturnType<typeof listRuns>>>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(async () => {
      try {
        const data = await listRuns(projectId, taskId, offset, PAGE_SIZE);
        if (active) {
          setPage(data);
          setError("");
        }
      } catch (err) {
        if (active) setError(String(err));
      }
    }, 120);
    return () => { active = false; window.clearTimeout(timer); };
  }, [projectId, taskId, offset, revision, refresh]);

  function move(next: number) {
    setPage(undefined);
    setError("");
    setOffset(next);
  }

  return (
    <section className="panel history" aria-label="运行记录">
      <div className="section-head">
        <h2>Agent 执行记录{page && ` · ${page.total} 次`}</h2>
        <div className="actions">
          <select aria-label="按任务筛选运行记录" value={taskId} onChange={e => {
            setTaskId(e.target.value);
            move(0);
          }}>
            <option value="">全部任务</option>
            {tasks.map(t => <option key={t.id} value={t.id}>{t.agent_role} · {t.title}</option>)}
          </select>
          <button className="button compact" onClick={() => setRefresh(n => n + 1)}>刷新记录</button>
        </div>
      </div>
      {error && <p role="alert" className="error-note">记录加载失败，点击刷新记录重试。{error}</p>}
      {!page && !error && <p className="empty" role="status">正在读取执行记录…</p>}
      {page?.total === 0 && <p className="empty">暂无执行记录，任务启动后将在这里显示每次尝试。</p>}
      {page?.items.map(run => (
        <article className="run-row" key={run.id}>
          <div>
            <strong>{tasks.find(t => t.id === run.task_id)?.title || run.agent_role}</strong>
            <small>{run.agent_role} · {new Date(run.started_at).toLocaleString("zh-CN")}</small>
          </div>
          <div>{run.model || "未记录模型"}
            <small>{run.model && !run.total_tokens && !run.prompt_tokens && !run.completion_tokens
              ? "服务商未上报 Token 用量"
              : run.total_tokens && run.total_tokens > run.prompt_tokens + run.completion_tokens
              ? `共 ${run.total_tokens.toLocaleString()} Token · 服务商未提供完整明细`
              : `输入 ${run.prompt_tokens.toLocaleString()} · 输出 ${run.completion_tokens.toLocaleString()} Token`}</small>
          </div>
          <span className="mono">{run.status === "running" ? "—" :
            run.duration_ms < 1000 ? run.duration_ms + " ms" : (run.duration_ms / 1000).toFixed(1) + " s"}</span>
          <span className="status-pill" data-status={run.status === "timeout" ? "failed" : run.status}>
            {labels[run.status] ?? run.status}
          </span>
          {run.error && <p className="task-error">{run.error}</p>}
        </article>
      ))}
      {page && page.total > PAGE_SIZE && <div className="section-head">
        <button className="button compact" disabled={!offset} onClick={() => move(offset - PAGE_SIZE)}>上一页</button>
        <span>{offset + 1}–{offset + page.items.length} / {page.total}</span>
        <button className="button compact" disabled={offset + PAGE_SIZE >= page.total}
          onClick={() => move(offset + PAGE_SIZE)}>下一页</button>
      </div>}
    </section>
  );
}
