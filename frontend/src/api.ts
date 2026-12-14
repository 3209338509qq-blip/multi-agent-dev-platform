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
  seq: number; type: string; task_id: string | null; payload: Record<string, unknown> | null; ts: string;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(BASE + path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `请求失败 (${response.status})`);
  }
  return response.json();
}

export interface AgentSkill {
  name: string; title: string; description: string; roles: string[]; source: string; builtin?: boolean;
}

export interface AgentSkillDetail extends AgentSkill {
  instructions: string;
}

export function listSkills(): Promise<AgentSkill[]> {
  return request("/skills");
}

export function getSkillDetail(name: string): Promise<AgentSkillDetail> {
  return request("/skills/" + encodeURIComponent(name));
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

export function deleteSkill(name: string): Promise<{ status: string; name: string }> {
  return request("/skills/" + encodeURIComponent(name), { method: "DELETE" });
}

export function listProjects(): Promise<Project[]> {
  return request("/projects");
}

export function getProject(id: string): Promise<Project & { tasks: Task[] }> {
  return request("/projects/" + encodeURIComponent(id));
}

export function createProject(data: { name: string; requirement: string; description?: string; config?: { skill_ids: string[] } }): Promise<Project> {
  return request("/projects", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
}

export function runProject(id: string): Promise<{ status: string }> {
  return request("/projects/" + encodeURIComponent(id) + "/run", { method: "POST" });
}

export function cancelProject(id: string): Promise<{ status: string }> {
  return request("/projects/" + encodeURIComponent(id) + "/cancel", { method: "POST" });
}

export interface SystemStatus {
  version: string;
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
  total_duration_ms: number;
  runs: AgentRun[];
}

export function getSystemStatus(): Promise<SystemStatus> {
  return request("/system/status");
}

export interface SystemConfig {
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

export function getSystemConfig(): Promise<SystemConfig> {
  return request("/system/config");
}

export function updateSystemConfig(data: {
  llm_base_url: string;
  llm_model: string;
  llm_api_key?: string;
  sandbox_backend?: string;
  debug_max_rounds: number;
  project_token_budget: number;
  max_parallel_tasks: number;
}): Promise<SystemConfig> {
  return request("/system/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function testLLMConnection(data?: {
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
}

export function getPreviewStatus(id: string): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/status");
}

export function startPreview(id: string, mode: "auto" | "frontend" | "backend" = "auto"): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/start?mode=" + encodeURIComponent(mode), {
    method: "POST",
  });
}

export function stopPreview(id: string): Promise<PreviewStatus> {
  return request("/projects/" + encodeURIComponent(id) + "/preview/stop", {
    method: "POST",
  });
}

export function getProjectMetrics(id: string): Promise<ProjectMetrics> {
  return request("/projects/" + encodeURIComponent(id) + "/metrics");
}

export function deleteProject(id: string): Promise<{ status: string; project_id: string }> {
  return request("/projects/" + encodeURIComponent(id), { method: "DELETE" });
}

export function iterateProject(id: string, feedback: string): Promise<{ status: string; project_id: string; iteration: number }> {
  return request("/projects/" + encodeURIComponent(id) + "/iterate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ feedback }),
  });
}

export function publishToGitHub(
  id: string,
  data: { repo_name: string; private: boolean; description?: string },
): Promise<{ repo_url: string; repo_name: string; private: boolean }> {
  return request("/projects/" + encodeURIComponent(id) + "/publish-github", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}

export function getEvents(id: string, afterSeq = 0): Promise<Event[]> {
  return request("/projects/" + encodeURIComponent(id) + "/events?after_seq=" + afterSeq);
}

export function connectWS(projectId: string, onEvent: (event: Event) => void, onReconnect?: () => void): () => void {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const url = protocol + "//" + window.location.host + "/ws/projects/" + encodeURIComponent(projectId);
  let socket: WebSocket;
  let timer: number | undefined;
  let nextSeq = 0;
  let retryDelay = 500;
  let closed = false;

  function connect(reconnecting = false) {
    socket = new WebSocket(url + "?after_seq=" + nextSeq);
    socket.onopen = () => {
      retryDelay = 500;
      if (reconnecting && !closed) onReconnect?.();
    };
    socket.onmessage = (message) => {
      let event: Event;
      try {
        event = JSON.parse(message.data);
      } catch {
        return;
      }
      if (!event || !Number.isInteger(event.seq) || event.seq < nextSeq) return;
      nextSeq = event.seq + 1;
      onEvent(event);
    };
    socket.onclose = () => {
      if (closed) return;
      timer = window.setTimeout(() => connect(true), retryDelay);
      retryDelay = Math.min(retryDelay * 2, 5000);
    };
  }

  connect();
  return () => {
    closed = true;
    window.clearTimeout(timer);
    socket.onmessage = null;
    socket.close();
  };
}

export interface Artifact { path: string; size: number }
export interface ArtifactPreview extends Artifact { content: string }

async function artifactRequest<T>(id: string, suffix = ""): Promise<T> {
  const r = await fetch(`${BASE}/projects/${encodeURIComponent(id)}/artifacts${suffix}`);
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || `请求失败 (${r.status})`);
  }
  return r.json();
}
export const listArtifacts = (id: string) => artifactRequest<{ files: Artifact[] }>(id);
export const previewArtifact = (id: string, path: string) =>
  artifactRequest<ArtifactPreview>(id, `/file?path=${encodeURIComponent(path)}`);
export async function downloadArtifacts(id: string): Promise<void> {
  const r = await fetch(`${BASE}/projects/${encodeURIComponent(id)}/artifacts/download`);
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(body.detail || `下载失败 (${r.status})`);
  }
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `project-${id}.zip`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export interface AgentRun {
  id: string; task_id: string; agent_role: string; status: string;
  model: string | null; prompt_tokens: number; completion_tokens: number;
  duration_ms: number; error: string | null; started_at: string; finished_at: string | null;
}

export function listRuns(id: string, taskId: string, offset: number, limit: number) {
  const params = new URLSearchParams({ offset: String(offset), limit: String(limit) });
  if (taskId) params.set("task_id", taskId);
  return request<{ total: number; items: AgentRun[] }>(`/projects/${encodeURIComponent(id)}/runs?${params}`);
}
