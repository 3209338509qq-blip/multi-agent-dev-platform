import { useEffect, useMemo, useRef, useState } from "react";
import { listProjects, type Project } from "../api";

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
  const [projects, setProjects] = useState<Project[]>([]);
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
    let mounted = true;
    listProjects().then(
      rows => { if (mounted) setProjects(rows); },
      () => { /* optional project jump list */ },
    );
    return () => { mounted = false; };
  }, []);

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
      ...projects.slice(0, 12).map(p => ({
        id: `proj-${p.id}`,
        group: "跳转项目",
        label: p.name,
        hint: p.status,
        run: () => { onOpenProject(p.id); onClose(); },
      })),
    ];
    const needle = query.trim().toLowerCase();
    if (!needle) return actions;
    return actions.filter(item =>
      `${item.label} ${item.hint ?? ""} ${item.group}`.toLowerCase().includes(needle),
    );
  }, [demo, projects, query, onClose, onNavigateHome, onOpenProject, onOpenSettings, onOpenSkills, onSetTheme]);

  useEffect(() => {
    setActiveIndex(0);
  }, [query]);

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIndex(i => items.length ? (i + 1) % items.length : 0);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIndex(i => items.length ? (i - 1 + items.length) % items.length : 0);
    } else if (e.key === "Enter" && items[activeIndex]) {
      e.preventDefault();
      items[activeIndex].run();
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="panel modal-card cmd-palette" role="dialog" aria-modal="true" aria-label="快捷命令面板" onKeyDown={onKeyDown}>
        <div className="cmd-input-row">
          <input
            ref={inputRef}
            type="search"
            value={query}
            onChange={e => setQuery(e.target.value)}
            placeholder="输入命令或项目名…（↑↓ 选择，Enter 执行，Esc 关闭）"
            aria-label="搜索命令或项目"
          />
          <button type="button" onClick={onClose} className="button compact ghost" aria-label="关闭命令面板">Esc</button>
        </div>
        <div className="cmd-list" role="listbox">
          {items.length === 0 && <p className="empty">没有匹配的命令或项目</p>}
          {items.map((item, idx) => (
            <button
              key={item.id}
              type="button"
              role="option"
              aria-selected={idx === activeIndex}
              className="cmd-item"
              data-active={idx === activeIndex}
              onMouseEnter={() => setActiveIndex(idx)}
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
      </div>
    </div>
  );
}
