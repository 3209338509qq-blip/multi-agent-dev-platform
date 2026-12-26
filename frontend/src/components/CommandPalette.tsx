import { useEffect, useId, useLayoutEffect, useMemo, useState } from "react";
import { searchProjects, type ProjectSummary } from "../api";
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
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: typeof projectViews[number]["icon"];
  run: () => void;
}

export default function CommandPalette({
  demo,
  onClose,
  onNavigateHome,
  onOpenProject,
  onSelectView,
  onOpenSettings,
  onOpenSkills,
  onSetTheme,
}: {
  demo: boolean;
  onClose: () => void;
  onNavigateHome: () => void;
  onOpenProject: (id: string) => void;
  onSelectView?: (view: ProjectView) => void;
  onOpenSettings: () => void;
  onOpenSkills: () => void;
  onSetTheme: (theme: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [composing, setComposing] = useState(false);
  const [result, setResult] = useState<{ query: string; items: ProjectSummary[]; failed?: boolean } | null>(null);
  const [activeId, setActiveId] = useState<string>();
  const dialog = useModalDialog(onClose);
  const listId = useId();
  const term = query.trim();
  // Never let Enter jump to a project from the previous search during debounce.
  const current = result?.query === term ? result : null;

  useEffect(() => {
    if (composing) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      searchProjects({ query: term, scope: "name" }, controller.signal).then(
        ({ items }) => { if (!controller.signal.aborted) setResult({ query: term, items }); },
        () => { if (!controller.signal.aborted) setResult({ query: term, items: [], failed: true }); },
      );
    }, term ? 180 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [term, composing]);

  const items = useMemo<CommandItem[]>(() => {
    const views = onSelectView ? projectViews.map(({ id, label, short, icon }) => ({
      id: "view-" + id,
      group: "当前项目",
      label,
      icon,
      keywords: `${short} ${id} ${viewKeywords[id]}`,
      run: () => { onClose(); onSelectView(id); },
    })) : [];
    const actions: CommandItem[] = [
      ...views,
      { id: "nav-home", group: "快捷操作", label: "返回项目列表", hint: "首页", run: () => { onNavigateHome(); onClose(); } },
      ...(!demo ? [
        { id: "open-settings", group: "快捷操作", label: "打开模型与运行设置", hint: "配置 / 连通性", run: () => { onClose(); onOpenSettings(); } },
        { id: "open-skills", group: "快捷操作", label: "打开 Agent 技能管理", hint: "Skills", run: () => { onClose(); onOpenSkills(); } },
      ] : []),
      { id: "theme-system", group: "外观主题", label: "外观：跟随系统", run: () => { onSetTheme("system"); onClose(); } },
      { id: "theme-light", group: "外观主题", label: "外观：浅色模式", run: () => { onSetTheme("light"); onClose(); } },
      { id: "theme-dark", group: "外观主题", label: "外观：深色模式", run: () => { onSetTheme("dark"); onClose(); } },
    ];
    const words = term.toLowerCase().split(/\s+/);
    return [
      ...actions.filter(item => {
        const text = [item.label, item.hint, item.group, item.keywords].join(" ").toLowerCase();
        return words.every(word => text.includes(word));
      }),
      ...(current?.items ?? []).map(p => ({
        id: `proj-${p.id}`,
        group: "跳转项目",
        label: p.name,
        hint: projectStatus(p.status),
        run: () => { onOpenProject(p.id); onClose(); },
      })),
    ];
  }, [demo, current, term, onClose, onNavigateHome, onOpenProject, onSelectView, onOpenSettings, onOpenSkills, onSetTheme]);

  const activeIndex = Math.max(0, items.findIndex(item => item.id === activeId));
  const active = items[activeIndex];
  useLayoutEffect(() => {
    dialog.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [dialog, active?.id]);

  function onKeyDown(e: React.KeyboardEvent) {
    if (composing || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) {
      e.stopPropagation();
      return;
    }
    if (!items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const step = e.key === "ArrowDown" ? 1 : -1;
      setActiveId(items[(activeIndex + step + items.length) % items.length].id);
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
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div ref={dialog} tabIndex={-1} className="panel modal-card cmd-palette" role="dialog" aria-modal="true" aria-label="快捷命令面板">
        <div className="cmd-input-row">
          <input
            type="search"
            enterKeyHint="go"
            role="combobox"
            aria-autocomplete="list"
            aria-expanded="true"
            aria-controls={listId}
            aria-describedby={listId + "-keys"}
            aria-activedescendant={active ? listId + "-" + activeIndex : undefined}
            maxLength={255}
            value={query}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
            onChange={e => { setQuery(e.target.value); setActiveId(undefined); }}
            onKeyDown={onKeyDown}
            placeholder={onSelectView ? "搜索视图、操作或项目" : "搜索命令或项目"}
            aria-label="搜索命令或项目"
          />
          <span className="cmd-keys" id={listId + "-keys"}>↑↓ 选择 · Enter 执行</span>
          <button type="button" onClick={onClose} className="button compact ghost" aria-label="关闭命令面板">Esc</button>
        </div>
        <div className="cmd-list" id={listId} role="listbox" aria-label="命令和项目" aria-busy={!current && !items.length}>
          {items.map((item, idx) => (
            <button
              key={item.id}
              id={listId + "-" + idx}
              type="button"
              tabIndex={-1}
              role="option"
              aria-selected={idx === activeIndex}
              className={item.icon ? "cmd-item cmd-view" : "cmd-item"}
              data-active={idx === activeIndex}
              onMouseMove={() => setActiveId(item.id)}
              onMouseDown={e => e.preventDefault()}
              onClick={item.run}
            >
              {item.icon && <Icon name={item.icon} />}
              <span className="cmd-item-main">
                <strong>{item.label}</strong>
                <small>{item.group}</small>
              </span>
              {item.hint && <span className="run-chip">{item.hint}</span>}
            </button>
          ))}
        </div>
        {(current?.failed || !items.length) && <p className="empty" role="status">
          {current?.failed ? "项目搜索暂不可用，仍可使用快捷命令" : current ? "没有匹配的命令或项目" : "正在搜索项目…"}
        </p>}
      </div>
    </div>
  );
}
