import { lazy, Suspense, useState, useEffect, useCallback, useRef } from "react";
import { getSystemStatus, type SystemStatus } from "./api";
import ProjectList, { type DirectoryTarget } from "./pages/ProjectList";
import { defaultFilters } from "./pages/useProjectDirectory";
import SettingsModal from "./pages/SettingsModal";
import SkillsModal from "./pages/SkillsModal";
import CommandPalette from "./components/CommandPalette";
import { modalTrigger } from "./components/useModalDialog";
import useHashRoute from "./useHashRoute";
import Icon from "./components/Icon";
import { offlineDemo as demo, demoWordsUrl } from "./workbenchMode";

const ProjectDetail = lazy(() => import("./pages/ProjectDetail").catch(() => ({
  default: () => <div role="alert" className="error-note">无法载入项目详情，请检查网络后
    <button className="button compact" onClick={() => location.reload()}>重新加载页面</button>
  </div>,
})));

export default function App() {
  const { page, navigate, selectView, dirty, setDirty } = useHashRoute();
  const [filters, setFilters] = useState(defaultFilters);
  const [collapsedDraft, setCollapsedDraft] = useState(false);
  const directoryTarget = useRef<DirectoryTarget | null>(null);
  useEffect(() => {
    if (page.type === "project" && page.id !== directoryTarget.current?.id) directoryTarget.current = null;
  }, [page]);
  const [sysStatus, setSysStatus] = useState<SystemStatus | null>(null);
  const [checkingStatus, setCheckingStatus] = useState(false);
  const statusRequest = useRef(0);
  const [showSettings, setShowSettings] = useState(false);
  const [showSkills, setShowSkills] = useState(false);
  const [showPalette, setShowPalette] = useState(false);
  const [viewRequest, setViewRequest] = useState(0);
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
    const id = ++statusRequest.current;
    setCheckingStatus(true);
    getSystemStatus().then(
      status => { if (id === statusRequest.current) setSysStatus(status?.llm ? status : null); },
      () => { if (id === statusRequest.current) setSysStatus(null); },
    ).finally(() => { if (id === statusRequest.current) setCheckingStatus(false); });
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
              onClick={modalTrigger(() => setShowPalette(true))} aria-haspopup="dialog"
              className="button compact ghost kbd-btn" aria-label="快捷命令"
              title="打开快捷命令面板 (⌘K / Ctrl+K)"
            >
              <Icon name="search" /><span>快捷命令</span>
              <kbd>⌘K</kbd>
            </button>
            {!demo && (
              <button type="button" onClick={modalTrigger(() => setShowSkills(true))} aria-haspopup="dialog"
                className="button compact ghost skills-btn" aria-label="技能管理" title="技能管理">
                <Icon name="layers" /><span>技能管理</span>
              </button>
            )}
            {!demo && (
              <button
                type="button"
                className="status-pill status-pill-btn"
                data-status={sysStatus?.llm.configured ? "success" : sysStatus ? "blocked" : undefined}
                onClick={modalTrigger(() => setShowSettings(true))} aria-haspopup="dialog"
                title={sysStatus?.llm.configured ? `点击修改模型设置 · ${sysStatus.llm.model} (${sysStatus.llm.base_url_host || ""})` : (sysStatus?.llm.error || "点击配置模型参数")}
              >
                {!sysStatus ? "模型设置" : sysStatus.llm.configured ? <>模型就绪<span> · {sysStatus.llm.model}</span></> : "配置模型密钥"}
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
        {demo && <aside className="panel demo-guide" aria-label="离线演示说明">
          <div>
            <strong>{page.type === "home" ? "六级单词学习助手" : "体验独立运行的词汇应用"}</strong>
            <p className="subtle">演示使用固定代码，不调用在线模型。工作区的编辑不会同步到词汇应用。</p>
          </div>
          {demoWordsUrl &&
            <a className="button" href={demoWordsUrl} target="_blank" rel="noopener noreferrer">
              打开词汇应用 ↗
            </a>}
        </aside>}
        {page.type === "home" && <ProjectList supportsSkills={!demo} filters={filters} setFilters={setFilters} onDirtyChange={setDirty} brief={page.brief}
          directoryTarget={directoryTarget} collapsed={collapsedDraft} onCollapse={setCollapsedDraft}
          onOpen={(id, find) => navigate({ type: "project", id, find })} />}
        {page.type === "project" && <Suspense fallback={<p className="empty" role="status">正在载入项目…</p>}>
          <ProjectDetail key={page.id} projectId={page.id} view={page.view ?? "tasks"} onView={selectView} find={page.find}
            system={sysStatus} checkingStatus={checkingStatus} onCheckStatus={refreshSystemStatus}
            onReuse={brief => navigate({ type: "home", brief })}
            startSeq={page.startSeq} viewRequest={viewRequest} onSettings={demo ? undefined : () => setShowSettings(true)}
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
          currentView={page.type === "project" ? page.view ?? "tasks" : undefined}
          theme={theme}
          onClose={() => setShowPalette(false)}
          onNavigateHome={() => navigate({ type: "home" })}
          onSelectView={page.type === "project" ? view => {
            // Re-focus the current pane without discarding its run scope (even an invalid one).
            if (view !== (page.view ?? "tasks")) selectView(view);
            setViewRequest(n => n + 1);
          } : undefined}
          onOpenProject={(id) => navigate({ type: "project", id })}
          onOpenSettings={() => setShowSettings(true)}
          onOpenSkills={() => setShowSkills(true)}
          onSetTheme={setTheme}
        />
      )}
    </div>
  );
}
