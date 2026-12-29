import { useEffect, useState } from "react";
import Icon from "../components/Icon";
import { modalTrigger } from "../components/useModalDialog";
import { ROLES } from "../components/taskGraph";
import type { Task } from "../api";
import type { BackendProgress } from "./runTimeline";
import "./ProjectActivity.css";

function Elapsed({ start }: { start: string }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const elapsed = Math.floor((now - Date.parse(start)) / 1000);
  if (!Number.isFinite(elapsed) || elapsed < 0) return null;
  return <span className="mono">{Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}</span>;
}

type Props = {
  tasks: Task[];
  stages: Map<string, BackendProgress | undefined>;
  failed: boolean;
  reason: unknown;
  onInspect: (id: string) => void;
  onQuality: () => void;
  onSettings?: () => void;
};

export default function ProjectActivity({ tasks, stages, failed, reason, onInspect, onQuality, onSettings }: Props) {
  const relevant = tasks.filter(t => failed ? t.status === "failed" : ["running", "retrying"].includes(t.status));
  const blocked = tasks.filter(t => t.status === "blocked").length;
  const error = (typeof reason === "string" && reason.trim()) || relevant.find(t => t.error)?.error;
  const diagnostics = failed ? [error, ...relevant.map(t => t.error)] : [];
  const outputFailure = diagnostics.some(message =>
    message && /^(?:模型(?:返回的 JSON|输出的 JSON|输出不是有效 JSON|输出达到 token 上限|未返回可解析的正文)|JSON missing required fields|需求计划字段为空或格式错误)/.test(message));
  const modelFailure = outputFailure || diagnostics.some(message =>
    message && /模型(?:接口|网关|服务|请求|配置)|API Key/.test(message));
  const splitFailure = failed && relevant.some(t =>
    t.agent_role === "backend" && stages.get(t.id)?.failed && t.error && /模型|JSON/.test(t.error));
  if (!failed && !relevant.length) return null;

  return (
    <section className="project-activity" data-failed={failed} aria-label={failed ? "失败诊断" : "当前执行"}>
      <div className="activity-summary">
        <Icon name={failed ? "warning" : "running"} size={20} />
        <strong>{failed ? "运行中断" : "正在执行"}</strong>
        {failed && blocked > 0 && <span>{blocked} 项后续任务受阻</span>}
        {failed && relevant.some(t => ["test", "review"].includes(t.agent_role)) &&
          <button type="button" className="activity-quality" onClick={onQuality}>查看质量报告 <Icon name="arrow" size={15} /></button>}
      </div>
      {failed && error && <p role="alert">{error}</p>}
    {splitFailure && <p className="activity-hint">
      后端已使用分阶段生成。模型请求中断时，本次实现与测试不会写入项目。请先检查执行记录和模型设置。若后端目录仍为空，手动重新运行会从生成实现开始，可能产生费用。
    </p>}
    {outputFailure && !splitFailure && <p className="activity-hint">
        这次回复无法解析。先查看失败任务的执行记录，核对模型是否支持完整的 JSON 输出。可在设置中更换模型，保存后需手动重新运行。
        {relevant.some(t => t.agent_role === "backend" && t.error?.includes("JSON")) &&
          "若长回复反复中断且还没有后端源码，可在「后端生成方式」中选择分两次生成，会多一次模型请求。"}
      </p>}
      {(relevant.length > 0 || (modelFailure && onSettings)) && <div className="activity-tasks">
        {modelFailure && onSettings && <button type="button" onClick={modalTrigger(onSettings)} aria-haspopup="dialog">
          检查模型设置 <Icon name="arrow" size={14} />
        </button>}
        {relevant.map(task => {
          const name = ROLES[task.agent_role]?.name ?? task.agent_role;
          const progress = task.agent_role === "backend" ? stages.get(task.id) : undefined;
          const stage = progress?.failed === failed && task.status !== "retrying"
            ? (failed ? "中断于 " : "") + progress.label : undefined;
          return <button type="button" key={task.id} onClick={() => onInspect(task.id)}
            aria-label={`查看${name}执行记录 · ${task.title}${stage ? " · " + stage : ""}`} title={task.title}>
            {name}{task.status === "retrying" ? " · 重试中" : ""}
            {stage && <span role="status">{stage}</span>}
            {task.status === "running" && task.started_at && <Elapsed start={task.started_at} />}
            <Icon name="arrow" size={14} />
          </button>;
        })}
      </div>}
    </section>
  );
}
