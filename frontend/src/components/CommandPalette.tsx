import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ProjectPage } from "../api";
import { PAGE_SIZE, readDirectoryPage } from "../pages/useProjectDirectory";
import { projectStatus } from "../status";
import { projectViews, type ProjectView } from "../useHashRoute";
import Icon from "./Icon";
import { useModalDialog } from "./useModalDialog";
import "./CommandPalette.css";

const viewKeywords: Record<ProjectView, string> = {
  tasks: "任务进度 看板 board",
  runs: "运行记录 运行日志 history logs",
  quality: "质量报告 代码审查 tests review",
  deliveries: "交付版本 delivery versions",
  files: "代码文件 源码 artifacts",
};

interface CommandItem {
  id: string;
  label: string;
  hint?: string;
  current?: boolean;
  keywords?: string;
  icon: React.ComponentProps<typeof Icon>["name"];
  run: () => void;
}

type Search = { query: string; page?: number };

export default function CommandPalette({
  demo,
  currentView,
  theme,
  onClose,
  onNavigateHome,
  onOpenProject,
  onSelectView,
  onOpenSettings,
  onOpenSkills,
  onSetTheme,
}: {
  demo: boolean;
  currentView?: ProjectView;
  theme?: string;
  onClose: () => void;
  onNavigateHome: () => void;
  onOpenProject: (id: string) => void;
  onSelectView?: (view: ProjectView) => void;
  onOpenSettings: () => void;
  onOpenSkills: () => void;
  onSetTheme: (theme: string) => void;
}) {
  const [search, setSearch] = useState<Search>({ query: "" });
  const [composing, setComposing] = useState(false);
  const [result, setResult] = useState<{ search: Search; data?: ProjectPage }>();
  const [activeId, setActiveId] = useState<string>();
  const dialog = useModalDialog(onClose);
  const input = useRef<HTMLInputElement>(null);
  const pointer = useRef<{ x: number; y: number }>(null);
  const listId = useId();
  const { query } = search;
  const term = query.trim();
  // Even A → B → A and retries are separate requests. Never let Enter jump
  // to an old project while a fresh search is waiting for its debounce.
  const current = !composing && result?.search === search ? result : undefined;
  const data = current?.data;
  const page = data?.page ?? search.page ?? 1;
  const pages = data ? Math.ceil(data.matched / PAGE_SIZE) : 0;

  useEffect(() => {
    if (composing) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      readDirectoryPage({ query: term, scope: "name", page: search.page }, controller.signal).then(
        data => { if (!controller.signal.aborted) setResult({ search, data }); },
        () => { if (!controller.signal.aborted) setResult({ search }); },
      );
    }, term && !search.page ? 180 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [search, term, composing]);

  function loadPage(page: number) {
    setSearch({ query, page });
    setActiveId(undefined);
    input.current?.focus({ preventScroll: true });
  }

  const groups: { label: string; items: CommandItem[] }[] = [];
  const words = term.toLowerCase().split(/\s+/);
  function commands(label: string, items: CommandItem[]) {
    const matches = items.filter(item => {
      const text = [item.label, item.hint, label, item.keywords].join(" ").toLowerCase();
      return words.every(word => text.includes(word));
    });
    if (matches.length) groups.push({ label, items: matches });
  }
  if (onSelectView) {
    commands("当前项目", projectViews.map(({ id, label, short, icon }) => ({
      id: "view-" + id,
      label,
      icon,
      current: currentView === id,
      keywords: `${short} ${id} ${viewKeywords[id]}`,
      run: () => { onClose(); onSelectView(id); },
    })));
  }
  const actions: CommandItem[] = [
    { id: "nav-home", icon: "grid", label: "返回项目列表", hint: "首页", run: () => { onNavigateHome(); onClose(); } },
  ];
  if (!demo) actions.push(
    { id: "open-settings", icon: "running", label: "打开模型与运行设置", hint: "配置 / 连通性", run: () => { onClose(); onOpenSettings(); } },
    { id: "open-skills", icon: "book", label: "打开 Agent 技能管理", hint: "Skills", run: () => { onClose(); onOpenSkills(); } },
  );
  commands("快捷操作", actions);
  commands("外观主题", [["system", "跟随系统"], ["light", "浅色模式"], ["dark", "深色模式"]].map(([id, label]) => ({
    id: "theme-" + id, icon: "theme", label: "外观：" + label, current: theme === id,
    run: () => { onSetTheme(id); onClose(); },
  })));
  const projects: CommandItem[] = (data?.items ?? []).map(p => ({
    id: `proj-${p.id}`, icon: "folder", label: p.name, hint: projectStatus(p.status),
    run: () => { onOpenProject(p.id); onClose(); },
  }));
  if (projects.length) groups.push({ label: "跳转项目", items: projects });

  const items = groups.flatMap(group => group.items);
  // Paging targets the first project, never the first unrelated local command.
  const selected = activeId ?? (search.page ? projects[0]?.id : items[0]?.id);
  const activeIndex = items.findIndex(item => item.id === selected);
  const active = items[activeIndex];
  useLayoutEffect(() => {
    dialog.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [dialog, active?.id]);

  function onMouseMove(event: React.MouseEvent) {
    // WebKit dispatches mousemove under a stationary cursor after keyboard scrolling.
    // Track the whole overlay, including gaps between options.
    const { clientX: x, clientY: y } = event;
    if (pointer.current?.x === x && pointer.current.y === y) return;
    pointer.current = { x, y };
    const option = (event.target as Element).closest<HTMLElement>("[data-command-id]");
    if (option) setActiveId(option.dataset.commandId);
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (composing || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) {
      e.stopPropagation();
      return;
    }
    if (current && ((e.key === "PageDown" && page < pages) || (e.key === "PageUp" && page > 1))) {
      e.preventDefault();
      loadPage(page + (e.key === "PageDown" ? 1 : -1));
      return;
    }
    if (!items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const step = e.key === "ArrowDown" ? 1 : -1;
      const start = activeIndex < 0 && step < 0 ? 0 : activeIndex;
      setActiveId(items[(start + step + items.length) % items.length].id);
    } else if (!query && (e.key === "Home" || e.key === "End")) {
      // Leave Home and End for caret movement while editing a query.
      e.preventDefault();
      setActiveId(items[e.key === "Home" ? 0 : items.length - 1].id);
    } else if (e.key === "Enter" && active) {
      e.preventDefault();
      active.run();
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onMouseMove={onMouseMove}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={dialog} tabIndex={-1} className="panel modal-card cmd-palette" role="dialog" aria-modal="true" aria-label="快捷命令面板">
        <div className="cmd-input-row">
          <input
            ref={input}
            type="search"
            enterKeyHint="go"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded="true"
            aria-controls={listId}
            aria-describedby={listId + "-keys"}
            aria-activedescendant={active ? listId + "-" + active.id : undefined}
            maxLength={255}
            value={query}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
            onChange={e => { setSearch({ query: e.target.value }); setActiveId(undefined); }}
            onKeyDown={onKeyDown}
            placeholder={onSelectView ? "搜索视图、操作或项目" : "搜索命令或项目"}
            aria-label="搜索命令或项目"
          />
          <span className="cmd-keys" id={listId + "-keys"}>↑↓ 选择 · Enter 执行</span>
          <button type="button" onClick={onClose} className="button compact ghost" aria-label="关闭命令面板">Esc</button>
        </div>
        <div className="cmd-list" id={listId} role="listbox" aria-label="命令和项目" aria-busy={!current && !active}>
          {groups.map(group => (
            <div key={group.label} role="group" aria-label={group.label} className="cmd-group">
              <div className="cmd-heading" aria-hidden="true">{group.label}</div>
              {group.items.map(item => (
                <button
                  key={item.id}
                  id={listId + "-" + item.id}
                  type="button"
                  tabIndex={-1}
                  role="option"
                  aria-selected={item === active}
                  aria-current={item.current || undefined}
                  className="cmd-item"
                  data-active={item === active}
                  data-command-id={item.id}
                  onMouseDown={e => e.preventDefault()}
                  onClick={item.run}
                >
                  <Icon name={item.icon} />
                  <span className="cmd-item-main"><strong>{item.label}</strong></span>
                  {item.current && <span className="cmd-current">当前</span>}
                  {item.hint && <span className="run-chip">{item.hint}</span>}
                </button>
              ))}
            </div>
          ))}
        </div>
        {current && (!data || pages > 1) ? <div className="cmd-footer">
          <span role="status">{data ? `项目 ${page} / ${pages} 页` : "项目搜索暂不可用"}</span>
          {(data || page > 1) && <button className="button compact" disabled={page <= 1} aria-keyshortcuts="PageUp"
            title="上一页 (PageUp)" onClick={() => loadPage(page - 1)}>上一页</button>}
          {data ? <button className="button compact" disabled={page >= pages} aria-keyshortcuts="PageDown"
            title="下一页 (PageDown)" onClick={() => loadPage(page + 1)}>下一页</button>
            : <button className="button compact" onClick={() => loadPage(page)}>重试</button>}
        </div> : !composing && (!items.length || (search.page && !current)) && <p className="empty" role="status">
          {current ? "没有匹配的命令或项目" : "正在搜索项目…"}
        </p>}
      </div>
    </div>
  );
}
