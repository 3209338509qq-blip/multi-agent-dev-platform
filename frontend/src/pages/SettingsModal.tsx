import { useEffect, useState } from "react";
import { useModalDialog } from "../components/useModalDialog";
import { ApiError, clearModelKey, getSystemConfig, updateSystemConfig, testLLMConnection, type SystemConfig } from "../api";
import "./SettingsModal.css";

const PROVIDER_PRESETS = [
  { label: "DeepSeek", url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  { label: "OpenAI", url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  { label: "通义千问", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
  { label: "Moonshot Kimi", url: "https://api.moonshot.cn/v1", model: "moonshot-v1-32k" },
  { label: "本地 Ollama", url: "http://127.0.0.1:11434/v1", model: "qwen2.5-coder:14b" },
];

function draftOf(config: SystemConfig) {
  return {
    baseUrl: config.llm_base_url, model: config.llm_model, sandbox: config.sandbox_backend || "local",
    debug: String(config.debug_max_rounds), parallel: String(config.max_parallel_tasks),
    budget: String(config.project_token_budget), splitTests: config.backend_split_tests ?? false,
  };
}
type Draft = ReturnType<typeof draftOf>;

const limits = [
  { field: "debug", label: "自动 Debug 最大轮次", min: 0, max: 10 },
  { field: "parallel", label: "并行 Worker 数", min: 1, max: 8 },
  { field: "budget", label: "单次 Token 预算（0 不限）", min: 0, max: 50000000 },
] as const;

// Match the server's rule for reusing an existing credential.
const endpoint = (value: string) => value.trim().replace(/\/+$/, "");

function validAddress(value: string) {
  if (!/^https?:\/\/[^/]/i.test(value) || /[?#\s\\]|\$\{/.test(value)) return false;
  try {
    const url = new URL(value);
    return !!url.hostname && !url.username && !url.password;
  } catch {
    return false;
  }
}

function messageOf(error: unknown) {
  if (error instanceof DOMException && error.name === "TimeoutError") return "请求超时，请稍后重试。";
  if (error instanceof TypeError) return "无法连接后端，请检查网络后重试。";
  return error instanceof Error ? error.message : "请求失败，请重试。";
}

export default function SettingsModal({ onClose, onSaved }: {
  onClose: () => void;
  onSaved: () => void;
}) {
  const [saved, setSaved] = useState<SystemConfig | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  // Keep the entered secret out of both the saved snapshot and any persistent storage.
  const [apiKey, setApiKey] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [writing, setWriting] = useState<"save" | "clear" | "refresh">();
  const [conflict, setConflict] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const [issue, setIssue] = useState<{ field: string; text: string } | null>(null);
  const [testResult, setTestResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [savedMsg, setSavedMsg] = useState("");
  const saving = !!writing;
  const busy = saving || testing;
  const compose = saved?.compose_mode;
  const baseline = saved && draftOf(saved);
  const dirty = !!apiKey || !!(draft && baseline &&
    (Object.keys(draft) as (keyof Draft)[]).some(field => draft[field] !== baseline[field]));
  const endpointChanged = saved && draft && endpoint(saved.llm_base_url) !== endpoint(draft.baseUrl);
  const reuseKey = !!saved?.has_api_key && !endpointChanged;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    getSystemConfig().then(
      cfg => {
        if (!active) return;
        setSaved(cfg);
        setDraft(draftOf(cfg));
        setLoading(false);
      },
      err => {
        if (!active) return;
        setError(messageOf(err));
        setLoading(false);
      },
    );
    return () => { active = false; };
  }, [attempt]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function close() {
    if (!saving && (!dirty || window.confirm("设置尚未保存，放弃本次修改并关闭？"))) onClose();
  }
  const dialog = useModalDialog(close);

  useEffect(() => {
    if (!issue) return;
    const input = dialog.current?.querySelector<HTMLInputElement>("#cfg-" + issue.field);
    input?.focus({ preventScroll: true });
    input?.scrollIntoView({ block: "center" });
  }, [dialog, issue]);

  useEffect(() => {
    if (testResult) dialog.current?.querySelector("#cfg-result")?.scrollIntoView({ block: "nearest" });
  }, [dialog, testResult]);

  function clearFeedback() {
    setSavedMsg("");
    setError("");
    setIssue(null);
  }

  function changeEndpoint(next: string, model?: string) {
    if (!draft) return;
    clearFeedback();
    if (endpoint(next) !== endpoint(draft.baseUrl)) setApiKey("");
    if (next !== draft.baseUrl || (model && model !== draft.model)) setTestResult(null);
    setDraft({ ...draft, baseUrl: next, model: model ?? draft.model });
  }

  function restore() {
    if (!baseline || !window.confirm("还原为上次保存的设置？本次输入的修改会被清除。")) return;
    setDraft(baseline);
    setApiKey("");
    setTestResult(null);
    clearFeedback();
    dialog.current?.querySelector<HTMLInputElement>("#cfg-base-url")?.focus();
  }

  function invalid(field: string, text: string) {
    setIssue({ field, text });
    return null;
  }

  function feedback(field: string) {
    return issue?.field === field
      ? <small id="cfg-issue" role="alert" className="cfg-issue">{issue.text}</small>
      : null;
  }

  function hints(field: string, description?: string) {
    const invalid = issue?.field === field;
    return { "aria-invalid": invalid, "aria-describedby": invalid ? "cfg-issue" : description };
  }

  function connection() {
    if (!draft) return null;
    const url = draft.baseUrl.trim();
    const model = draft.model.trim();
    const key = apiKey.trim();
    if (!validAddress(url)) return invalid("base-url", "请填写完整的 HTTP 或 HTTPS 地址，不含账号、密码、查询参数或片段。");
    if (!model || /\$\{/.test(model)) return invalid("model", "请填写有效的模型名称。");
    if (!reuseKey && !key) return invalid("api-key", "请填写当前接口地址对应的 API Key。");
    if (/[^\x20-\x7e]|\$\{/.test(key)) return invalid("api-key", "API Key 格式无效，请检查是否包含非法字符。");
    return { llm_base_url: url, llm_model: model, expected_revision: saved?.revision,
      ...(key ? { llm_api_key: key } : {}) };
  }

  function redact(message: string) {
    const key = apiKey.trim();
    return key ? message.split(key).join("***") : message;
  }

  function handleConflict(err: unknown) {
    if (!(err instanceof ApiError) || err.status !== 409) return false;
    setConflict(true);
    setTestResult(null);
    setSavedMsg("");
    setError("");
    return true;
  }

  function acceptConfig(updated: SystemConfig, message: string) {
    setSaved(updated);
    setDraft(draftOf(updated));
    setApiKey("");
    setSavedMsg(message);
    setConflict(false);
    onSaved();
  }

  async function refreshConfig() {
    if (busy || (dirty && !window.confirm("重新读取会丢弃本窗口未保存的设置和输入的密钥。继续吗？"))) return;
    setWriting("refresh");
    clearFeedback();
    try {
      acceptConfig(await getSystemConfig(), "已读取最新设置。请核对后再操作。");
      // The saved key is never returned, even when the endpoint and model match.
      setTestResult(null);
    } catch (err) {
      setError("读取失败，当前输入仍保留。" + redact(messageOf(err)));
    } finally {
      setWriting(undefined);
    }
  }

  async function forgetKey() {
    if (busy || dirty || conflict || !saved?.revision || !saved.has_api_key) return;
    if (!window.confirm("清除工作台保存的 API Key？新运行需重新填写密钥。已启动的任务可能继续使用原密钥，服务商处的密钥仍有效。")) return;
    setWriting("clear");
    setTestResult(null);
    clearFeedback();
    try {
      const updated = await clearModelKey(saved.revision);
      if (updated.has_api_key) throw new Error("工作台仍显示已配置密钥，请重新读取。");
      acceptConfig(updated, "已清除工作台密钥。外部环境变量和服务商设置不受影响。");
    } catch (err) {
      if (!handleConflict(err)) setError("未能确认清除结果，请重新读取设置。" + messageOf(err));
    } finally {
      setWriting(undefined);
    }
  }

  async function handleTest() {
    if (busy || conflict) return;
    const params = connection();
    if (!params) return;
    setTesting(true);
    setTestResult(null);
    try {
      const res = await testLLMConnection(params);
      setTestResult({ ok: res.ok, text: res.ok
        ? `连通成功 · ${redact(res.model)} · 延迟 ${res.latency_ms}ms`
        : `连通失败（${res.latency_ms}ms） · ${redact(res.error || "请检查地址与密钥")}` });
    } catch (err) {
      if (!handleConflict(err)) setTestResult({ ok: false, text: "连通失败 · " + redact(messageOf(err)) });
    } finally {
      setTesting(false);
    }
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !draft || conflict) return;
    const params = connection();
    if (!params) return;
    for (const { field, label, min, max } of limits) {
      const value = Number(draft[field]);
      if (!draft[field] || !Number.isInteger(value) || value < min || value > max) {
        return invalid(field, `${label}须为 ${min} 至 ${max} 的整数。`);
      }
    }
    setWriting("save");
    clearFeedback();
    try {
      const updated = await updateSystemConfig({
        ...params, sandbox_backend: draft.sandbox, debug_max_rounds: Number(draft.debug),
        ...(saved?.backend_split_tests !== undefined && { backend_split_tests: draft.splitTests }),
        project_token_budget: Number(draft.budget), max_parallel_tasks: Number(draft.parallel),
      });
      if (!updated.has_api_key || updated.llm_model !== params.llm_model ||
          endpoint(updated.llm_base_url) !== endpoint(params.llm_base_url)) setTestResult(null);
      acceptConfig(updated, `已保存到 ${updated.compose_mode ? "Compose 数据卷" : ".env"}，下次运行将使用新设置。`);
    } catch (err) {
      if (!handleConflict(err)) setError("保存失败 · " + redact(messageOf(err)));
    } finally {
      setWriting(undefined);
    }
  }

  return (
    <div className="modal-backdrop settings-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <div ref={dialog} tabIndex={-1} className="panel modal-card settings-dialog" role="dialog" aria-modal="true" aria-label="模型与运行设置">
        <div className="section-head">
          <h2>模型与运行设置</h2>
          {dirty && <small>未保存</small>}
          <button type="button" disabled={saving} onClick={close} className="button compact ghost" aria-label="关闭设置">✕</button>
        </div>

        {loading ? (
          <p className="empty" role="status">正在读取配置…</p>
        ) : !saved || !draft ? (
          <div className="form-panel">
            <p role="alert" className="error-note">无法读取配置 · {error}</p>
            <button type="button" className="button" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
          </div>
        ) : (
          <form className="form-panel" noValidate onChange={clearFeedback} onSubmit={handleSave}>
            <div className="preset-row" role="group" aria-label="模型服务预设">
              {PROVIDER_PRESETS.map(p => (
                <button key={p.label} type="button" className="preset-chip" disabled={busy}
                  aria-pressed={endpoint(draft.baseUrl) === p.url && draft.model === p.model}
                  onClick={() => changeEndpoint(p.url, p.model)}>{p.label}</button>
              ))}
            </div>

            <label htmlFor="cfg-base-url">模型接口地址（OpenAI 兼容 Base URL）</label>
            <input id="cfg-base-url" disabled={busy} maxLength={500} type="url" value={draft.baseUrl}
              spellCheck={false} autoCapitalize="none" autoComplete="off" {...hints("base-url", compose ? "cfg-compose" : undefined)}
              onChange={e => changeEndpoint(e.target.value)} required />
            {feedback("base-url")}
            {compose && <small id="cfg-compose" className="subtle">请填写后端容器可访问的地址。localhost 和 127.0.0.1 指向容器自身。</small>}

            <label htmlFor="cfg-model">模型名称（Model ID）</label>
            <input id="cfg-model" disabled={busy} maxLength={200} value={draft.model} spellCheck={false} autoCapitalize="none"
              {...hints("model")}
              onChange={e => { setDraft({ ...draft, model: e.target.value }); setTestResult(null); }} required />
            {feedback("model")}

            <label htmlFor="cfg-api-key">API Key {reuseKey ? "（已配置，留空保持不变）" : "（必填）"}</label>
            <input id="cfg-api-key" type="password" disabled={busy} maxLength={500} required={!reuseKey}
              autoComplete="off" value={apiKey} {...hints("api-key", saved.has_api_key && endpointChanged ? "cfg-new-key" : undefined)}
              onChange={e => { setApiKey(e.target.value); setTestResult(null); }}
              placeholder={reuseKey ? "••••••••••••••••（已配置）" : "sk-..."} />
            {feedback("api-key")}
            {saved.has_api_key && endpointChanged && <small id="cfg-new-key" className="subtle">地址已更改，请填写新地址的密钥。原密钥不会发送至新地址。</small>}

            <div className="cfg-test">
              <button type="button" onClick={handleTest} disabled={busy || conflict} className="button" aria-describedby="cfg-billing">
                {testing ? "测试中..." : "测试连通性"}
              </button>
              <small id="cfg-billing" className="subtle">测试会向当前模型发送简短请求，可能产生费用。不会保存配置或重跑项目。</small>
            </div>
            {testResult && <p id="cfg-result" role="status" className={testResult.ok ? "success-note" : "error-note"}>{testResult.text}</p>}
            {saved.has_api_key && saved.revision && !dirty && !conflict &&
              <div className="cfg-test">
                <button type="button" className="button compact ghost" disabled={busy} onClick={forgetKey}>
                  {writing === "clear" ? "清除中..." : "清除已保存的密钥"}
                </button>
                <small className="subtle">只影响工作台。外部注入的密钥请同时从启动环境移除。</small>
              </div>}

            <label className="cfg-run" htmlFor="cfg-sandbox">测试执行沙箱</label>
            <div className="cfg-select">
              <select id="cfg-sandbox" disabled={busy} value={draft.sandbox} aria-describedby="cfg-sandbox-note"
                onChange={e => setDraft({ ...draft, sandbox: e.target.value })}>
                <option value="local">{compose ? "后端容器内的 Python 虚拟环境" : "本地 Python 虚拟环境"}</option>
                <option value="docker" disabled={compose}>Docker 容器沙箱（无外网、只读源码）</option>
              </select>
            </div>
            <small id="cfg-sandbox-note" className="subtle">{compose
              ? "Compose 未连接宿主 Docker。虚拟环境内的代码可访问容器文件、工作区和网络，请仅运行可信代码。"
              : draft.sandbox === "docker"
              ? "需要运行中的 Docker 和已预装测试依赖的 madp-test:local 镜像。条件不满足时测试会停止，不会切换到本地执行。"
              : "虚拟环境仅隔离 Python 依赖。生成的代码仍可访问本机文件和网络，请仅运行可信代码。"}</small>

            {saved?.backend_split_tests !== undefined && <>
              <label htmlFor="cfg-generation">后端生成方式</label>
              <div className="cfg-select">
                <select id="cfg-generation" disabled={busy} value={draft.splitTests ? "split" : "single"}
                  aria-describedby="cfg-generation-note" onChange={event => {
                    clearFeedback();
                    setDraft({ ...draft, splitTests: event.target.value === "split" });
                  }}>
                  <option value="single">一次生成实现和测试</option>
                  <option value="split">分两次生成，先实现再写测试</option>
                </select>
              </div>
              <small id="cfg-generation-note" className="subtle">{draft.splitTests
                ? "首次生成后端时多一次模型请求，可能增加费用。两次都成功才写入文件，继续迭代仍按一次生成。"
                : "适合常规项目。若模型多次截断较长的后端回复，可尝试分两次生成。"}</small>
            </>}
            <div className="modal-grid">
              {limits.map(({ field, label, min, max }) => (
                <div key={field}>
                  <label htmlFor={"cfg-" + field}>{label}</label>
                  <input id={"cfg-" + field} disabled={busy} required type="number" min={min} max={max} inputMode="numeric"
                    value={draft[field]} onChange={e => setDraft({ ...draft, [field]: e.target.value })}
                    {...hints(field, field === "budget" ? "cfg-budget-note" : undefined)} />
                  {feedback(field)}
                </div>
              ))}
            </div>

            <small className="subtle" id="cfg-budget-note">{draft.budget.trim() !== "" && Number(draft.budget) === 0
              ? "当前不限制单次运行用量。并行请求和自动重试都可能增加费用。"
              : "Token 预算是单次运行的软上限。达到后停止新请求，已发出的请求仍可能让总量超出预算。服务商未上报时使用估算值。"}</small>
            <div className="cfg-footer">
              {conflict && <p role="alert" className="error-note">模型设置已变化或服务已重启。当前输入已保留，请重新读取后再操作。</p>}
              {error && <p role="alert" className="error-note">{error}</p>}
              {savedMsg && <p role="status" className="success-note">{savedMsg}</p>}
              <div className="actions">
                <button type="submit" disabled={busy || conflict} className="button primary">
                  {writing === "save" ? "保存中..." : "保存并热生效"}
                </button>
                {(conflict || error) && <button type="button" onClick={refreshConfig} disabled={busy} className="button">
                  {writing === "refresh" ? "读取中..." : "重新读取设置"}
                </button>}
                {dirty && !conflict && <button type="button" onClick={restore} disabled={busy} className="button">还原设置</button>}
                <button type="button" disabled={saving} onClick={close} className="button ghost">关闭</button>
              </div>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
