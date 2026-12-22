import { useEffect, useState } from "react";
import {
  getSystemConfig, updateSystemConfig, testLLMConnection,
  type LLMTestResult,
} from "../api";

const PROVIDER_PRESETS = [
  { label: "DeepSeek", url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  { label: "OpenAI", url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  { label: "通义千问", url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
  { label: "Moonshot Kimi", url: "https://api.moonshot.cn/v1", model: "moonshot-v1-32k" },
  { label: "本地 Ollama", url: "http://127.0.0.1:11434/v1", model: "qwen2.5-coder:14b" },
];

export default function SettingsModal({ onClose, onSaved }: {
  onClose: () => void;
  onSaved: () => void;
}) {
  const [baseUrl, setBaseUrl] = useState("");
  const [savedUrl, setSavedUrl] = useState<string | null>(null);
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [hasKey, setHasKey] = useState(false);
  const [sandbox, setSandbox] = useState("local");
  const [compose, setCompose] = useState(false);
  const [debugRounds, setDebugRounds] = useState("");
  const [tokenBudget, setTokenBudget] = useState("");
  const [maxParallel, setMaxParallel] = useState("");

  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const [testResult, setTestResult] = useState<LLMTestResult | null>(null);
  const [savedMsg, setSavedMsg] = useState("");
  const busy = saving || testing;
  const endpointChanged = savedUrl !== null && savedUrl.replace(/\/+$/, "") !== baseUrl.trim().replace(/\/+$/, "");
  const reuseKey = hasKey && !endpointChanged;

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    getSystemConfig().then(
      cfg => {
        if (!active) return;
        setBaseUrl(cfg.llm_base_url);
        setSavedUrl(cfg.llm_base_url);
        setModel(cfg.llm_model);
        setHasKey(cfg.has_api_key);
        setSandbox(cfg.sandbox_backend || "local");
        setCompose(!!cfg.compose_mode);
        setDebugRounds(String(cfg.debug_max_rounds));
        setTokenBudget(String(cfg.project_token_budget));
        setMaxParallel(String(cfg.max_parallel_tasks));
        setLoading(false);
      },
      err => {
        if (!active) return;
        setError(String(err));
        setLoading(false);
      },
    );
    return () => { active = false; };
  }, [attempt]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !saving) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, saving]);

  function clearFeedback() {
    setSavedMsg("");
    setError("");
    setTestResult(null);
  }

  function changeEndpoint(next: string) {
    clearFeedback();
    if (next !== baseUrl) setApiKey("");
    setBaseUrl(next);
  }

  function validModel() {
    if (!baseUrl.trim() || !model.trim() || (!reuseKey && !apiKey.trim())) {
      setError("请填写接口地址、模型名称和对应的 API Key");
      return false;
    }
    return true;
  }

  async function handleTest() {
    if (busy || !validModel()) return;
    setTesting(true);
    setError("");
    setTestResult(null);
    try {
      const res = await testLLMConnection({
        llm_base_url: baseUrl.trim(),
        llm_model: model.trim(),
        ...(apiKey.trim() ? { llm_api_key: apiKey.trim() } : {}),
      });
      setTestResult(res);
    } catch (err) {
      setError(String(err));
    } finally {
      setTesting(false);
    }
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !validModel()) return;
    setSaving(true);
    setError("");
    setSavedMsg("");
    try {
      const updated = await updateSystemConfig({
        llm_base_url: baseUrl.trim(),
        llm_model: model.trim(),
        ...(apiKey.trim() ? { llm_api_key: apiKey.trim() } : {}),
        sandbox_backend: sandbox,
        debug_max_rounds: Number(debugRounds),
        project_token_budget: Number(tokenBudget),
        max_parallel_tasks: Number(maxParallel),
      });
      setHasKey(updated.has_api_key);
      setSavedUrl(updated.llm_base_url);
      setApiKey("");
      setSavedMsg(`已保存到 ${compose ? "Compose 数据卷" : ".env"}，下次运行将使用新设置。`);
      onSaved();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget && !saving) onClose(); }}>
      <div className="panel modal-card" role="dialog" aria-modal="true" aria-label="模型与运行设置">
        <div className="section-head">
          <h2>模型与运行设置</h2>
          <button type="button" disabled={saving} onClick={onClose} className="button compact ghost" aria-label="关闭设置">✕</button>
        </div>

        {loading ? (
          <p className="empty">正在读取配置…</p>
        ) : savedUrl === null ? (
          <div className="form-panel">
            <p role="alert" className="error-note">无法读取配置 · {error}</p>
            <button type="button" className="button" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
          </div>
        ) : (
          <form className="form-panel" onChange={clearFeedback} onSubmit={handleSave}>
            <div className="preset-row" aria-label="模型服务预设">
              {PROVIDER_PRESETS.map(p => (
                <button
                  key={p.label}
                  type="button"
                  className="preset-chip"
                  disabled={busy}
                  onClick={() => { changeEndpoint(p.url); setModel(p.model); }}
                >
                  {p.label}
                </button>
              ))}
            </div>

            <label htmlFor="cfg-base-url">模型接口地址（OpenAI 兼容 Base URL）</label>
            <input id="cfg-base-url" disabled={busy} maxLength={500} type="url" value={baseUrl} onChange={e => changeEndpoint(e.target.value)} required />
            {compose && <small className="subtle">请填写后端容器可访问的地址。localhost 和 127.0.0.1 指向容器自身。</small>}

            <label htmlFor="cfg-model">模型名称（Model ID）</label>
            <input id="cfg-model" disabled={busy} maxLength={200} value={model} onChange={e => setModel(e.target.value)} required />

            <label htmlFor="cfg-api-key">API Key {reuseKey ? "（已配置，留空保持不变）" : "（必填）"}</label>
            <input
              id="cfg-api-key"
              type="password"
              disabled={busy}
              maxLength={500}
              required={!reuseKey}
              autoComplete="off"
              value={apiKey}
              onChange={e => setApiKey(e.target.value)}
              placeholder={reuseKey ? "••••••••••••••••（已配置）" : "sk-..."}
            />
            {hasKey && endpointChanged && <small className="subtle">地址已更改，请填写新地址的密钥。原密钥不会发送至新地址。</small>}

            <label htmlFor="cfg-sandbox">测试执行沙箱</label>
            <select id="cfg-sandbox" disabled={busy} value={sandbox} onChange={e => setSandbox(e.target.value)}>
              <option value="local">{compose ? "后端容器内的 Python 虚拟环境" : "本地 Python 虚拟环境"}</option>
              <option value="docker" disabled={compose}>Docker 容器沙箱（无外网、只读源码）</option>
            </select>
            <small className="subtle">{compose
              ? "Compose 未连接宿主 Docker。虚拟环境内的代码可访问容器文件、工作区和网络，请仅运行可信代码。"
              : sandbox === "docker"
              ? "需要运行中的 Docker 和已预装测试依赖的 madp-test:local 镜像。条件不满足时测试会停止，不会切换到本地执行。"
              : "虚拟环境仅隔离 Python 依赖。生成的代码仍可访问本机文件和网络，请仅运行可信代码。"}</small>

            <div className="modal-grid">
              <div>
                <label htmlFor="cfg-debug">自动 Debug 最大轮次</label>
                <input id="cfg-debug" disabled={busy} required type="number" min={0} max={10} value={debugRounds} onChange={e => setDebugRounds(e.target.value)} />
              </div>
              <div>
                <label htmlFor="cfg-parallel">并行 Worker 数</label>
                <input id="cfg-parallel" disabled={busy} required type="number" min={1} max={8} value={maxParallel} onChange={e => setMaxParallel(e.target.value)} />
              </div>
              <div>
                <label htmlFor="cfg-budget">单次 Token 预算（0 不限）</label>
                <input id="cfg-budget" disabled={busy} required type="number" min={0} max={50000000} value={tokenBudget} onChange={e => setTokenBudget(e.target.value)} />
              </div>
            </div>

            {error && <p role="alert" className="error-note">{error}</p>}
            {savedMsg && <p role="status" className="success-note">{savedMsg}</p>}
            {testResult && (
              <p role="status" className={testResult.ok ? "success-note" : "error-note"}>
                {testResult.ok
                  ? `连通成功 · ${testResult.model} · 延迟 ${testResult.latency_ms}ms`
                  : `连通失败（${testResult.latency_ms}ms）：${testResult.error || "请检查地址与密钥"}`}
              </p>
            )}

            <div className="actions">
              <button type="submit" disabled={saving || testing} className="button primary">
                {saving ? "保存中..." : "保存并热生效"}
              </button>
              <button type="button" onClick={handleTest} disabled={saving || testing} className="button">
                {testing ? "测试中..." : "测试连通性"}
              </button>
              <button type="button" disabled={saving} onClick={onClose} className="button ghost">关闭</button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
