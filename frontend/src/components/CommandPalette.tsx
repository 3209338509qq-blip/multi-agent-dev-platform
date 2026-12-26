import { useEffect, useId, useLayoutEffect, useMemo, useState } from "react";
import { searchProjects, type ProjectSummary } from "../api";
import { projectStatus } from "../status";
import { useModalDialog } from "./useModalDialog";

interface CommandItem {
  id: string;
  group: string;
  label: string;
  hint?: string;
  run: () => void;
}

export default function CommandPalette({
  demo,
  onClose,
  onNavigateHome,
  onOpenProject,
  onOpenSettings,
  onOpenSkills,
  onSetTheme,
}: {
  demo: boolean;
  onClose: () => void;
  onNavigateHome: () => void;
  onOpenProject: (id: string) => void;
  onOpenSettings: () => void;
  onOpenSkills: () => void;
  onSetTheme: (theme: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [composing, setComposing] = useState(false);
  const [result, setResult] = useState<{ query: string; items: ProjectSummary[]; failed?: boolean } | null>(null);
  const [activeIndex, setActiveIndex] = useState(0);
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
    const actions: CommandItem[] = [
      { id: "nav-home", group: "快捷操作", label: "返回项目列表", hint: "首页", run: () => { onNavigateHome(); onClose(); } },
      ...(!demo ? [
        { id: "open-settings", group: "快捷操作", label: "打开模型与运行设置", hint: "配置 / 连通性", run: () => { onClose(); onOpenSettings(); } },
        { id: "open-skills", group: "快捷操作", label: "打开 Agent 技能管理", hint: "Skills", run: () => { onClose(); onOpenSkills(); } },
      ] : []),
      { id: "theme-system", group: "外观主题", label: "外观：跟随系统", run: () => { onSetTheme("system"); onClose(); } },
      { id: "theme-light", group: "外观主题", label: "外观：浅色模式", run: () => { onSetTheme("light"); onClose(); } },
      { id: "theme-dark", group: "外观主题", label: "外观：深色模式", run: () => { onSetTheme("dark"); onClose(); } },
    ];
    const needle = term.toLowerCase();
    return [
      ...actions.filter(item =>
        `${item.label} ${item.hint ?? ""} ${item.group}`.toLowerCase().includes(needle),
      ),
      ...(current?.items ?? []).map(p => ({
        id: `proj-${p.id}`,
        group: "跳转项目",
        label: p.name,
        hint: projectStatus(p.status),
        run: () => { onOpenProject(p.id); onClose(); },
      })),
    ];
  }, [demo, current, term, onClose, onNavigateHome, onOpenProject, onOpenSettings, onOpenSkills, onSetTheme]);

  const active = items[activeIndex];
  useLayoutEffect(() => {
    dialog.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  }, [dialog, active?.id]);

  function onKeyDown(e: React.KeyboardEvent) {
    if (composing || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex(i => items.length ? (i + 1) % items.length : 0);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex(i => items.length ? (i - 1 + items.length) % items.length : 0);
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
            role="combobox"
            aria-autocomplete="list"
            aria-expanded="true"
            aria-controls={listId}
            aria-activedescendant={active ? listId + "-" + activeIndex : undefined}
            maxLength={255}
            value={query}
            onCompositionStart={() => setComposing(true)}
            onCompositionEnd={() => setComposing(false)}
            onChange={e => { setQuery(e.target.value); setActiveIndex(0); }}
            onKeyDown={onKeyDown}
            placeholder="输入命令或项目名…（↑↓ 选择，Enter 执行，Esc 关闭）"
            aria-label="搜索命令或项目"
          />
          <button type="button" onClick={onClose} className="button compact ghost" aria-label="关闭命令面板">Esc</button>
        </div>
        <div className="cmd-list" id={listId} role="listbox" aria-label="命令和项目" aria-busy={!current}>
          {items.map((item, idx) => (
            <button
              key={item.id}
              id={listId + "-" + idx}
              type="button"
              tabIndex={-1}
              role="option"
              aria-selected={idx === activeIndex}
              className="cmd-item"
              data-active={idx === activeIndex}
              onMouseMove={() => setActiveIndex(idx)}
              onMouseDown={e => e.preventDefault()}
              onClick={item.run}
            >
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
