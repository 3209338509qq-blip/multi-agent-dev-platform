import type { AgentRun, Project, ProjectMetrics, Task } from "./api";

// A JSON 200 can still contain a proxy error or a stale response from a
// different project. Reject it before React replaces the last usable state.
function object(value: unknown) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown) {
  return value == null || typeof value === "string";
}

function matchesProject(data: Project, id: string) {
  return data?.id === id && typeof data.name === "string" && typeof data.status === "string" &&
    text(data.requirement) && text(data.updated_at) && (data.config === undefined || object(data.config));
}

function validTask(task: Task) {
  return typeof task?.id === "string" && typeof task.title === "string" &&
    typeof task.agent_role === "string" && typeof task.status === "string" &&
    text(task.error) && text(task.description) &&
    (task.dependency_ids === undefined || (Array.isArray(task.dependency_ids) &&
      task.dependency_ids.every(id => typeof id === "string")));
}

export function projectDetail(id: string, data: Project & { tasks: Task[] }) {
  if (!matchesProject(data, id) || !Array.isArray(data.tasks) || !data.tasks.every(validTask)) {
    throw new Error("项目详情与请求不符或数据不完整，请重新加载。");
  }
  return { ...data, config: data.config ?? {}, requirement: data.requirement ?? "" };
}

export type ProjectChanges = Partial<Pick<Project, "name" | "requirement" | "description">> & { skill_ids?: string[] };

export function savedProject(id: string, changes: ProjectChanges, data: Project) {
  if (!matchesProject(data, id) || typeof data.requirement !== "string" || !data.updated_at || !data.config ||
      (changes.name !== undefined && changes.name.trim() !== data.name) ||
      (changes.requirement !== undefined && changes.requirement.trim() !== data.requirement) ||
      (changes.description !== undefined && changes.description !== data.description) ||
      (changes.skill_ids && JSON.stringify(changes.skill_ids) !== JSON.stringify(data.config.skill_ids ?? []))) {
    throw new Error("无法确认项目信息已保存。已保留草稿，请核对最新项目。");
  }
  return data;
}

function validRun(run: AgentRun) {
  return object(run) && text(run.model) && text(run.error) && text(run.status) &&
    text(run.started_at) && text(run.finished_at) &&
    (run.task_id == null || (typeof run.task_id === "string" && typeof run.agent_role === "string"));
}

export function projectMetrics(id: string, data: ProjectMetrics) {
  // Older metrics can be aggregate-only and omit individual attempts.
  if (!Number.isSafeInteger(data?.total_runs) || data.total_runs < 0 ||
      (data.project_id !== undefined && data.project_id !== id) ||
      (data.runs !== undefined && (!Array.isArray(data.runs) || !data.runs.every(validRun)))) {
    throw new Error("运行指标数据不完整。");
  }
  return { ...data, runs: data.runs ?? [] };
}

export function runPage(data: { total: number; items: AgentRun[] }) {
  if (!Number.isSafeInteger(data?.total) || data.total < 0 || !Array.isArray(data.items) ||
      !data.items.every(run => validRun(run) && typeof run.id === "string" &&
        typeof run.agent_role === "string" && typeof run.status === "string")) {
    throw new Error("执行记录数据不完整。");
  }
  return data;
}
