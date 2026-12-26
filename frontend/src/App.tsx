import { lazy, Suspense, useState, useEffect, useCallback } from "react";
import { getSystemStatus, type SystemStatus } from "./api";
import ProjectList from "./pages/ProjectList";
import { defaultFilters } from "./pages/useProjectDirectory";
import SettingsModal from "./pages/SettingsModal";
import SkillsModal from "./pages/SkillsModal";
import CommandPalette from "./components/CommandPalette";
import Icon from "./components/Icon";

const ProjectDetail = lazy(() => import("./pages/ProjectDetail").catch(() => ({
  default: () => <div role="alert" className="error-note">无法载入项目详情，请检查网络后
    <button className="button compact" onClick={() => location.reload()}>重新加载页面</button>
  </div>,
})));

type Page = { type: "home" } | { type: "project"; id: string };

function useHashRoute() {
  const parse = (): Page => {
    const hash = window.location.hash.replace(/^#\/?/, "");
    const match = hash.match(/^projects\/([^/]+)$/);
    return match ? { type: "project", id: match[1] } : { type: "home" };
  };
  const [page, setPage] = useState<Page>(parse);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    if (!dirty) return;
    const unload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener("beforeunload", unload);
    return () => window.removeEventListener("beforeunload", unload);
  }, [dirty]);
  useEffect(() => {
    const handler = (event: HashChangeEvent) => {
      if (dirty && !window.confirm("离开项目将丢失未保存的文件草稿、项目信息或迭代需求，确定离开？")) {
        window.history.replaceState(null, "", event.oldURL);
        return;
      }
      setDirty(false);
      setPage(parse());
    };
    window.addEventListener("hashchange", handler);
    return () => window.removeEventListener("hashchange", handler);
  }, [dirty]);
  const navigate = useCallback((p: Page) => {
    window.location.hash = p.type === "home" ? "/" : "/projects/" + p.id;
  }, []);
  return { page, navigate, dirty, setDirty };
}

export default function App() {
  const { page, navigate, dirty, setDirty } = useHashRoute();
  const [filters, setFilters] = useState(defaultFilters);
  const demo = document.querySelector('meta[name="madp-mode"][content="offline-demo"]') !== null;
  const [sysStatus, setSysStatus] = useState<SystemStatus | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [showSkills, setShowSkills] = useState(false);
  const [showPalette, setShowPalette] = useState(false);
  const [theme, setTheme] = useState(() => {
    try { return localStorage.getItem("madp-theme") || "system"; }
    catch { return "system"; }
  });

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem("madp-theme", theme); } catch { /* storage is optional */ }
  }, [theme]);

  const refreshSystemStatus = useCallback(() => {
    if (demo) return;
    getSystemStatus().then(
      status => setSysStatus(status),
      () => { /* optional status pill */ },
    );
  }, [demo]);

  useEffect(() => {
    refreshSystemStatus();
  }, [refreshSystemStatus]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (showSettings || showSkills) return;
        setShowPalette(open => !open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [showSettings, showSkills]);

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <button onClick={() => navigate({ type: "home" })} className="brand" aria-label="MADP 多 Agent 研发平台">
            <span className="brand-mark" aria-hidden="true">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="3" y="3" width="7" height="7" rx="1.5" />
                <rect x="14" y="3" width="7" height="7" rx="1.5" />
                <rect x="14" y="14" width="7" height="7" rx="1.5" />
                <path d="M10 6.5h4M17.5 10v4M6.5 10v4.5A3 3 0 0 0 9.5 17.5H14" />
              </svg>
            </span>
            <span><strong>MADP</strong><small>多 Agent 研发平台</small></span>
          </button>
          <div className="topbar-actions">
            {demo && <span className="status-pill" data-status="running" title="使用固定示例，不调用在线模型">离线演示 · 固定示例</span>}
            <button
              type="button"
              onClick={() => setShowPalette(true)}
              className="button compact ghost kbd-btn" aria-label="快捷命令"
              title="打开快捷命令面板 (⌘K / Ctrl+K)"
            >
              <Icon name="search" /><span>快捷命令</span>
              <kbd>⌘K</kbd>
            </button>
            {!demo && (
              <button type="button" onClick={() => setShowSkills(true)} className="button compact ghost skills-btn" aria-label="技能管理" title="技能管理">
                <Icon name="layers" /><span>技能管理</span>
              </button>
            )}
            {!demo && sysStatus && (
              <button
                type="button"
                className="status-pill status-pill-btn"
                data-status={sysStatus.llm.configured ? "success" : "blocked"}
                onClick={() => setShowSettings(true)}
                title={sysStatus.llm.configured ? `点击修改模型设置 · ${sysStatus.llm.model} (${sysStatus.llm.base_url_host || ""})` : (sysStatus.llm.error || "点击配置模型参数")}
              >
                {sysStatus.llm.configured ? <>模型就绪<span> · {sysStatus.llm.model}</span></> : "配置模型密钥"}
              </button>
            )}
            <div className="theme-picker">
              <Icon name="theme" />
              <select id="theme" aria-label="外观" value={theme} onChange={event => setTheme(event.target.value)}>
                <option value="system">跟随系统</option>
                <option value="light">浅色</option>
                <option value="dark">深色</option>
              </select>
            </div>
          </div>
        </div>
      </header>
      <main className="workspace">
        {page.type === "home" && <ProjectList supportsSkills={!demo} filters={filters} setFilters={setFilters}
          onOpen={(id) => navigate({ type: "project", id })} />}
        {page.type === "project" && <Suspense fallback={<p className="empty" role="status">正在载入项目…</p>}>
          <ProjectDetail key={page.id} projectId={page.id}
            dirty={dirty} onDirtyChange={setDirty} onBack={() => navigate({ type: "home" })} />
        </Suspense>}
      </main>
      {showSettings && (
        <SettingsModal
          onClose={() => setShowSettings(false)}
          onSaved={refreshSystemStatus}
        />
      )}
      {showSkills && (
        <SkillsModal onClose={() => setShowSkills(false)} />
      )}
      {showPalette && (
        <CommandPalette
          demo={demo}
          onClose={() => setShowPalette(false)}
          onNavigateHome={() => navigate({ type: "home" })}
          onOpenProject={(id) => navigate({ type: "project", id })}
          onOpenSettings={() => setShowSettings(true)}
          onOpenSkills={() => setShowSkills(true)}
          onSetTheme={setTheme}
        />
      )}
    </div>
  );
}
