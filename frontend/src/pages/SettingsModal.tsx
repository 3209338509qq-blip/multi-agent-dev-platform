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
  const [baseUrl, setBaseUrl] = useState("https://api.deepseek.com/v1");
  const [model, setModel] = useState("deepseek-chat");
  const [apiKey, setApiKey] = useState("");
  const [hasKey, setHasKey] = useState(false);
  const [sandbox, setSandbox] = useState("local");
  const [debugRounds, setDebugRounds] = useState(3);
  const [tokenBudget, setTokenBudget] = useState(600000);
  const [maxParallel, setMaxParallel] = useState(2);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  const [testResult, setTestResult] = useState<LLMTestResult | null>(null);
  const [savedMsg, setSavedMsg] = useState("");

  useEffect(() => {
    let active = true;
    getSystemConfig().then(
      cfg => {
        if (!active) return;
        setBaseUrl(cfg.llm_base_url);
        setModel(cfg.llm_model);
        setHasKey(cfg.has_api_key);
        setSandbox(cfg.sandbox_backend || "local");
        setDebugRounds(cfg.debug_max_rounds);
        setTokenBudget(cfg.project_token_budget);
        setMaxParallel(cfg.max_parallel_tasks);
        setLoading(false);
      },
      err => {
        if (!active) return;
        setError(String(err));
        setLoading(false);
      },
    );
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => { active = false; window.removeEventListener("keydown", onKey); };
  }, [onClose]);

  async function handleTest() {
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
    setSaving(true);
    setError("");
    setSavedMsg("");
    try {
      const updated = await updateSystemConfig({
        llm_base_url: baseUrl.trim(),
        llm_model: model.trim(),
        ...(apiKey.trim() ? { llm_api_key: apiKey.trim() } : {}),
        sandbox_backend: sandbox,
        debug_max_rounds: debugRounds,
        project_token_budget: tokenBudget,
        max_parallel_tasks: maxParallel,
      });
      setHasKey(updated.has_api_key);
      setApiKey("");
      setSavedMsg("配置已写入 .env 并即时生效（无需重启后端）");
      onSaved();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="panel modal-card" role="dialog" aria-modal="true" aria-label="模型与运行设置">
        <div className="section-head">
          <h2>模型与运行设置</h2>
          <button type="button" onClick={onClose} className="button compact ghost" aria-label="关闭设置">✕</button>
        </div>

        {loading ? (
          <p className="empty">正在读取配置…</p>
        ) : (
          <form className="form-panel" onSubmit={handleSave}>
            <div className="preset-row" aria-label="模型服务预设">
              {PROVIDER_PRESETS.map(p => (
                <button
                  key={p.label}
                  type="button"
                  className="preset-chip"
                  onClick={() => { setBaseUrl(p.url); setModel(p.model); setTestResult(null); }}
                >
                  {p.label}
                </button>
              ))}
            </div>

            <label htmlFor="cfg-base-url">模型接口地址（OpenAI 兼容 Base URL）</label>
            <input id="cfg-base-url" value={baseUrl} onChange={e => setBaseUrl(e.target.value)} required />

            <label htmlFor="cfg-model">模型名称（Model ID）</label>
            <input id="cfg-model" value={model} onChange={e => setModel(e.target.value)} required />

            <label htmlFor="cfg-api-key">API Key {hasKey ? "（已配置，留空保持不变）" : "（必填）"}</label>
            <input
              id="cfg-api-key"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={e => setApiKey(e.target.value)}
              placeholder={hasKey ? "••••••••••••••••（已配置）" : "sk-..."}
            />

            <label htmlFor="cfg-sandbox">测试执行沙箱</label>
            <select id="cfg-sandbox" value={sandbox} onChange={e => setSandbox(e.target.value)}>
              <option value="local">本地隔离 venv（推荐，免装 Docker）</option>
              <option value="docker">Docker 容器沙箱（无外网、只读源码）</option>
            </select>

            <div className="modal-grid">
              <div>
                <label htmlFor="cfg-debug">自动 Debug 最大轮次</label>
                <input id="cfg-debug" type="number" min={0} max={10} value={debugRounds} onChange={e => setDebugRounds(Number(e.target.value))} />
              </div>
              <div>
                <label htmlFor="cfg-parallel">并行 Worker 数</label>
                <input id="cfg-parallel" type="number" min={1} max={8} value={maxParallel} onChange={e => setMaxParallel(Number(e.target.value))} />
              </div>
              <div>
                <label htmlFor="cfg-budget">单次 Token 预算（0 不限）</label>
                <input id="cfg-budget" type="number" min={0} step={50000} value={tokenBudget} onChange={e => setTokenBudget(Number(e.target.value))} />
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
              <button type="button" onClick={onClose} className="button ghost">关闭</button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
