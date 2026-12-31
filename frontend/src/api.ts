import { projectDetail, projectMetrics, runPage, savedProject, type ProjectChanges } from "./projectResponses";

const BASE = "/api";

export interface Project {
  id: string; name: string; description: string; status: string;
  requirement: string; workspace_path: string; config: Record<string, unknown>;
  created_at: string; updated_at: string;
}

export interface Task {
  id: string; agent_role: string; title: string; description: string;
  status: string; priority: number; retry_count: number; max_retries: number;
  input_data: Record<string, unknown> | null; output_data: Record<string, unknown> | null;
  error: string | null; started_at: string | null; finished_at: string | null;
  created_at: string; dependency_ids: string[];
}

export interface Event {
  seq: number; type: string; task_id: string | null; run_id?: string | null; payload: Record<string, unknown> | null; ts: string;
}

export function errorMessage(error: unknown) {
  if (error instanceof DOMException && error.name === "TimeoutError") return "请求超时，请重试。";
  return error instanceof Error ? error.message : "请检查网络后重试。";
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function checkedFetch(path: string, expected: string, options: RequestInit): Promise<Response> {
  const response = await fetch(BASE + path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    if (Array.isArray(detail)) {
      throw new ApiError(response.status, detail.map(item => [item?.loc?.at?.(-1), item?.msg].filter(Boolean).join(" · ")).join("，"));
    }
    if (typeof detail === "string") throw new ApiError(response.status, detail);
    if ([502, 503, 504].includes(response.status)) {
      throw new ApiError(response.status, `后端暂时不可用（HTTP ${response.status}），请稍后重试。`);
    }
    throw new ApiError(response.status, `请求失败 (${response.status})`);
  }
  // A misconfigured SPA fallback can return 200 and the workbench HTML for any endpoint.
  const type = response.headers.get("content-type")?.split(";")[0].trim().toLowerCase();
  if (type !== expected) {
    if (expected === "application/octet-stream" && type === "application/zip") {
      throw new Error("服务器没有返回单个文件，请检查后端版本。");
    }
    throw new Error("服务器返回的内容格式不正确，请检查后端或反向代理配置。");
  }
  return response;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const timeout = options?.method ? (path.includes("/preview/") ? 270_000 : 65_000) : 15_000;
  const response = await checkedFetch(path, "application/json", { signal: AbortSignal.timeout(timeout), ...options });
  return response.json();
}

export interface AgentSkill {
  name: string; title: string; description: string; roles: string[]; source: string; builtin?: boolean;
  revision?: string;
}

export interface AgentSkillDetail extends AgentSkill {
  instructions: string;
}

export async function listSkills(): Promise<AgentSkill[]> {
  const skills = await request<AgentSkill[]>("/skills", { cache: "no-store" });
  if (!Array.isArray(skills) || !skills.every(skill => typeof skill?.name === "string" &&
      typeof skill.title === "string" && typeof skill.description === "string" &&
      (skill.roles === undefined || (Array.isArray(skill.roles) && skill.roles.every(role => typeof role === "string"))))) {
    throw new Error("技能目录数据不完整，请重试。");
  }
  return skills.map(skill => ({ ...skill, roles: skill.roles ?? [] }));
}

export function getSkillDetail(name: string): Promise<AgentSkillDetail> {
  return request("/skills/" + encodeURIComponent(name), { cache: "no-store" });
}

export function createSkill(data: {
  name: string; title: string; description: string; roles: string[]; instructions: string;
}): Promise<AgentSkillDetail> {
  return request("/skills", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function updateSkill(name: string, data: {
  title: string; description: string; roles: string[]; instructions: string;
  expected_revision?: string;
}): Promise<AgentSkillDetail> {
  return request("/skills/" + encodeURIComponent(name), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function deleteSkill(name: string, revision?: string): Promise<{ status: string; name: string }> {
  const query = revision ? "?expected_revision=" + encodeURIComponent(revision) : "";
  return request("/skills/" + encodeURIComponent(name) + query, { method: "DELETE" });
}

export type ProjectCategory = "all" | "planning" | "active" | "completed" | "failed" | "cancelled";
export type ProjectSort = "updated" | "created" | "name";
export type ProjectSummary = Pick<Project, "id" | "name" | "status" | "requirement" | "created_at" | "updated_at"> & {
  task_count: number; completed_tasks: number;
  match_excerpt?: string;
  stages?: { role: string; status: "running" | "retrying" | "failed"; count: number }[];
  blocked_tasks?: number;
};
export interface ProjectPage {
  total: number; active: number; completed: number; failed: number;
  matched: number; page: number; items: ProjectSummary[];
}
export interface ProjectSearch {
  query: string; category?: ProjectCategory; scope?: "name" | "all";
  stage?: string | null;
  sort?: ProjectSort; page?: number; limit?: number;
}

export function searchProjects(search: ProjectSearch, signal: AbortSignal): Promise<ProjectPage> {
  return request("/projects/search", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...search, stage: search.stage ?? undefined,
      include_match: search.query && search.scope !== "name" ? true : undefined }),
    signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]),
  });
}

// Only stale reads are cancelled on navigation. A submitted mutation must finish.
function projectRead<T>(path: string, lifetime?: AbortSignal): Promise<T> {
  const signal = AbortSignal.timeout(15_000);
  return request(path, { cache: "no-store", signal: lifetime ? AbortSignal.any([lifetime, signal]) : signal });
}

export async function getProject(id: string, lifetime?: AbortSignal): Promise<Project & { tasks: Task[] }> {
  return projectDetail(id, await projectRead("/projects/" + encodeURIComponent(id) + "?include_inputs=false", lifetime));
}

export function newSubmissionKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
}

type ProjectInput = { name: string; requirement: string; description?: string; config?: { skill_ids: string[] } };

async function submitProject(path: string, data: ProjectInput, submission: string): Promise<Project> {
  const project = await request<Project>(path, {
    method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": submission },
    body: JSON.stringify(data),
  });
  if (typeof project?.id !== "string" || !/^[\w-]+$/.test(project.id)) {
    throw new Error("没有收到有效的项目编号。");
  }
  return project;
}

export function createProject(data: ProjectInput, submission: string): Promise<Project> {
  return submitProject("/projects", data, submission);
}

export function forkDelivery(id: string, seq: number, name: string, requirement: string, submission: string) {
  return submitProject(`/projects/${encodeURIComponent(id)}/deliveries/${seq}/fork`, { name, requirement }, submission);
}

// Keep the original precision and timezone. JavaScript Date would drop microseconds.
function projectAction(id: string, action: string, updatedAt: string) {
  return "/projects/" + encodeURIComponent(id) + action + "?expected_updated_at=" + encodeURIComponent(updatedAt);
}

export function runProject(id: string, updatedAt: string): Promise<{ status: string }> {
  return request(projectAction(id, "/run", updatedAt), { method: "POST" });
}

export function cancelProject(id: string, updatedAt: string): Promise<{ status: string }> {
  return request(projectAction(id, "/cancel", updatedAt), { method: "POST" });
}

export interface SystemStatus {
  version: string;
  compose_mode?: boolean;
  sandbox_backend: string;
  debug_max_rounds: number;
  llm: {
    configured: boolean;
    provider: string;
    model: string;
    base_url_host: string | null;
    error: string | null;
  };
  github: {
    cli_available: boolean;
    authenticated: boolean;
    account: string | null;
  };
}

export interface AgentRun {
  id: string;
  task_id: string;
  agent_role: string;
  status: string;
  model: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens?: number;
  estimated_tokens?: number | null;
  duration_ms: number;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface ProjectMetrics {
  project_id: string;
  total_runs: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  estimated_tokens?: number;
  total_duration_ms: number;
  runs: AgentRun[];
}

export async function getSystemStatus(): Promise<SystemStatus> {
  const status = await request<SystemStatus>("/system/status", { cache: "no-store" });
  if (typeof status?.llm?.configured !== "boolean" ||
      (status.llm.configured && typeof status.llm.model !== "string") ||
      (status.llm.error != null && typeof status.llm.error !== "string")) {
    throw new Error("模型状态暂时不可用。");
  }
  return status;
}

export interface SystemConfig {
  revision?: string;
  compose_mode?: boolean;
  backend_split_tests?: boolean;
  llm_provider: string;
  llm_base_url: string;
  llm_model: string;
  has_api_key: boolean;
  sandbox_backend: string;
  debug_max_rounds: number;
  project_token_budget: number;
  max_parallel_tasks: number;
}

export interface LLMTestResult {
  ok: boolean;
  model: string;
  latency_ms: number;
  reply?: string;
  error?: string;
}

async function systemConfig(path: string, options: RequestInit) {
  const config = await request<SystemConfig>(path, { cache: "no-store", ...options });
  if (typeof config?.llm_base_url !== "string" || typeof config.llm_model !== "string" ||
      typeof config.has_api_key !== "boolean" || (config.revision !== undefined && typeof config.revision !== "string")) {
    throw new Error("模型配置响应不完整，请重新读取。");
  }
  return config;
}

export function getSystemConfig(): Promise<SystemConfig> {
  return systemConfig("/system/config", {});
}

export function clearModelKey(revision: string): Promise<SystemConfig> {
  return systemConfig("/system/config/api-key?expected_revision=" + encodeURIComponent(revision), { method: "DELETE" });
}

export function updateSystemConfig(data: {
  backend_split_tests?: boolean;
  llm_base_url: string;
  llm_model: string;
  llm_api_key?: string;
  expected_revision?: string;
  sandbox_backend?: string;
  debug_max_rounds: number;
  project_token_budget: number;
  max_parallel_tasks: number;
}): Promise<SystemConfig> {
  return systemConfig("/system/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function testLLMConnection(data?: {
  expected_revision?: string;
  llm_base_url?: string;
  llm_model?: string;
  llm_api_key?: string;
}): Promise<LLMTestResult> {
  return request("/system/test-llm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data ?? {}),
  });
}

export interface PreviewStatus {
  running: boolean;
  mode: string | null;
  port: number | null;
  url: string | null;
  available_modes?: string[];
  disabled_reason?: string;
}

export function getPreviewStatus(id: string): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/status");
}

export function startPreview(id: string, mode: "auto" | "frontend" | "backend" | "fullstack" = "auto"): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/start?mode=" + encodeURIComponent(mode), {
    method: "POST",
  });
}

export function stopPreview(id: string): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/stop", {
    method: "POST",
  });
}

export async function getProjectMetrics(id: string, lifetime?: AbortSignal): Promise<ProjectMetrics> {
  return projectMetrics(id, await projectRead("/projects/" + encodeURIComponent(id) + "/metrics", lifetime));
}

export async function deleteProject(id: string, updatedAt: string) {
  const result = await request<{ status: string; project_id: string }>(
    projectAction(id, "", updatedAt), { method: "DELETE" });
  if (result?.status !== "deleted" || result.project_id !== id) {
    throw new Error("无法确认项目是否已删除，请核对项目列表。");
  }
  return result;
}

export async function iterateProject(id: string, feedback: string, updatedAt: string) {
  const result = await request<{ status: string; project_id: string; iteration: number }>(projectAction(id, "/iterate", updatedAt), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ feedback }),
  });
  if (result?.status !== "started" || result.project_id !== id ||
      !Number.isSafeInteger(result.iteration) || result.iteration < 1) {
    throw new Error("无法确认迭代是否启动，需求已保留。请先核对运行记录。");
  }
  return result;
}

export function githubRepository(value: unknown, name?: string, account?: string): value is string {
  if (typeof value !== "string") return false;
  const match = /^https:\/\/github\.com\/(\w[\w-]{0,99})\/(\w[\w.-]{0,99})\/?$/i.exec(value);
  return !!match && (!name || match[2].toLowerCase() === name.toLowerCase())
    && (!account || match[1].toLowerCase() === account.toLowerCase());
}

export async function publishToGitHub(
  id: string, updatedAt: string,
  data: { repo_name: string; private: boolean; description?: string; expected_account: string },
): Promise<{ repo_url: string; repo_name: string; private: boolean }> {
  const result = await request<{ repo_url: string; repo_name: string; private: boolean }>(
    projectAction(id, "/publish-github", updatedAt), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
  if (!githubRepository(result?.repo_url, data.repo_name, data.expected_account) || result.repo_name !== data.repo_name ||
      result.private !== data.private) throw new Error("推送回执与仓库设置不一致。");
  return result;
}

export async function updateProject(
  id: string, updatedAt: string,
  data: ProjectChanges,
): Promise<Project> {
  return savedProject(id, data, await request(projectAction(id, "", updatedAt), {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  }));
}

export function saveArtifactFile(id: string, path: string, content: string, revision: string): Promise<ArtifactPreview> {
  return request("/projects/" + encodeURIComponent(id) + "/artifacts/file", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, content, expected_revision: revision }),
  });
}

export async function restoreDeliveryFile(
  id: string,
  seq: number,
  path: string,
  revision: string,
): Promise<{ status: string; path: string; size: number; seq: number }> {
  const result = await request<{ status: string; path: string; size: number; seq: number }>(`/projects/${encodeURIComponent(id)}/deliveries/${seq}/restore-file`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, expected_revision: revision }),
  });
  if (result?.path !== path || result.seq !== seq || !["restored", "ok"].includes(result.status)) {
    throw new Error("无法确认恢复结果，请刷新差异并核对工作区文件。");
  }
  return result;
}

export function getEvents(id: string, afterSeq = 0, lifetime?: AbortSignal): Promise<Event[]> {
  return projectRead("/projects/" + encodeURIComponent(id) + "/events?after_seq=" + afterSeq, lifetime);
}

export async function fetchProjectReport(id: string): Promise<string> {
  const response = await checkedFetch(`/projects/${encodeURIComponent(id)}/report?format=markdown`, "text/markdown",
    { cache: "no-store", signal: AbortSignal.timeout(60000) });
  const content = await response.text();
  if (!content.trim()) throw new Error("报告内容为空，请稍后重试。");
  return content;
}

export function downloadProjectReport(id: string, content: string): void {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `report-${id.slice(0, 8)}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export type Connection = "connecting" | "live" | "polling" | "offline";

export interface Artifact { path: string; size: number }
export interface ArtifactPreview extends Artifact { content: string; revision?: string }
export interface DeliveryVersion { seq: number; run: number; commit: string }

function artifactRoot(id: string, version?: DeliveryVersion) {
  return "/projects/" + encodeURIComponent(id) + (version ? "/deliveries/" + version.seq : "");
}

export const listArtifacts = (id: string, version?: DeliveryVersion) =>
  request<{ files: Artifact[] }>(artifactRoot(id, version) + "/artifacts", { cache: "no-store" });
export const previewArtifact = (id: string, path: string, version?: DeliveryVersion) =>
  request<ArtifactPreview>(artifactRoot(id, version) + "/artifacts/file?path=" + encodeURIComponent(path),
    { cache: "no-store", signal: AbortSignal.timeout(35000) });

export type ZipCheck = { bytes: number } & (
  { sha256: string; unchecked?: never } | { sha256?: never; unchecked: string }
);

async function checkZip(blob: Blob, headers: Headers, version?: DeliveryVersion): Promise<ZipCheck> {
  const commit = headers.get("X-Delivery-Commit");
  const digest = headers.get("Content-Digest");
  const bytes = blob.size;
  if (version && commit !== null && commit !== version.commit.toLowerCase()) {
    throw new Error("交付版本不一致，已停止下载。请刷新交付记录后重试。");
  }
  // Old installations can still serve archives. Never label those as verified.
  if (digest === null) return { bytes, unchecked: "服务端未提供校验值" };
  const match = /^sha-256=:([A-Za-z0-9+/]{43}=):$/i.exec(digest);
  if (!match || (version && !commit)) throw new Error("ZIP 校验信息不完整，已停止下载。");
  if (!globalThis.crypto?.subtle) return { bytes, unchecked: "请通过 HTTPS 或本机地址启用校验" };
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()));
  if (btoa(String.fromCharCode(...hash)) !== match[1]) {
    throw new Error("ZIP 内容与校验值不一致，已停止下载。请重新下载。");
  }
  return { bytes, sha256: Array.from(hash, b => b.toString(16).padStart(2, "0")).join("") };
}

export async function downloadArtifacts(id: string, version?: DeliveryVersion, path?: string, lifetime?: AbortSignal) {
  const root = artifactRoot(id, version) + (version ? "" : "/artifacts");
  const query = path === undefined ? "" : "?path=" + encodeURIComponent(path);
  const type = path === undefined ? "application/zip" : "application/octet-stream";
  const timeout = AbortSignal.timeout(60000);
  const signal = lifetime ? AbortSignal.any([lifetime, timeout]) : timeout;
  const r = await checkedFetch(root + "/download" + query, type, { cache: "no-store", signal });
  const blob = await r.blob();
  const check = path === undefined ? await checkZip(blob, r.headers, version) : undefined;
  // A workspace write can invalidate the archive while Web Crypto is still hashing it.
  signal.throwIfAborted();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  const suffix = version ? `-run-${version.run}-${version.commit.slice(0, 10)}` : "";
  a.download = path === undefined ? `project-${id}${suffix}.zip`
    : (version ? `run-${version.run}-` : "") + path.split("/").pop();
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return check;
}

export async function listRuns(id: string, filters: {
  taskId: string; offset: number; limit: number; status: string; startSeq?: number; sort?: "latest" | "duration";
}, lifetime?: AbortSignal) {
  const { taskId, offset, limit, status, startSeq } = filters;
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  if (startSeq) params.set("start_seq", String(startSeq));
  if (taskId) params.set("task_id", taskId);
  if (status) params.set("status", status);
  if (filters.sort === "duration") params.set("sort", filters.sort);
  return runPage(await projectRead(`/projects/${encodeURIComponent(id)}/runs?${params}`, lifetime));
}
