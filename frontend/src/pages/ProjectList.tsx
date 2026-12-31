import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import Icon from "../components/Icon";
import { ROLES, TASK_STATUS } from "../components/taskGraph";
import type { ProjectCategory, ProjectPage, ProjectSummary, ProjectSort } from "../api";
import { projectStatus } from "../status";
import { projectViews, type ReusableBrief } from "../useHashRoute";
import ProjectCreator from "./ProjectCreator";
import { PAGE_SIZE, useProjectDirectory, type Filters } from "./useProjectDirectory";
import { escapeSearch } from "./textSearch";
import "./ProjectList.css";

const categories = [
  ["all", "全部"], ["planning", "待启动"], ["active", "运行中"],
  ["completed", "已交付"], ["failed", "失败"], ["cancelled", "已取消"],
] as const;

const counters = [
  ["all", "total", "全部项目", "layers"], ["active", "active", "运行中", "running"],
  ["completed", "completed", "已交付", "delivered"], ["failed", "failed", "失败", "warning"],
] as const;

function Overview({ stats, selected, select }: {
  stats?: ProjectPage; selected?: ProjectCategory; select: (key: ProjectCategory) => void;
}) {
  return (
    <section className="overview" aria-label="项目统计">
      <h2>研发工作台</h2>
      <div className="counters">
        {counters.map(([category, field, label, icon]) => (
          <button type="button" key={field} onClick={() => select(category)} disabled={!stats?.total}
            aria-pressed={!!stats?.total && category === selected}
            aria-label={`查看${label} · ${stats?.[field] ?? "加载中"}`}>
            <span><Icon name={icon} size={16} />{label}</span>
            <strong>{stats?.[field] ?? "–"}</strong>
          </button>
        ))}
      </div>
    </section>
  );
}

const dateFormat = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "2-digit", day: "2-digit" });

function highlight(text: string, pattern?: RegExp, excerpt = false) {
  if (!pattern) return text;
  const parts = text.split(pattern);
  if (excerpt && parts.length > 1) {
    const prefix = Array.from(parts[0]);
    if (prefix.length > 8) parts[0] = "…" + prefix.slice(-8).join("");
  }
  return parts.map((part, i) => i % 2 ? <mark key={i}>{part}</mark> : part);
}

function ProjectCard({ project: p, onOpen, pattern, nameOnly, term, directoryTarget }: {
  project: ProjectSummary; onOpen: Props["onOpen"]; pattern?: RegExp; nameOnly: boolean; term: string;
  directoryTarget: Props["directoryTarget"];
}) {
  const updated = new Date(p.updated_at);
  const percent = p.task_count ? Math.round(100 * p.completed_tasks / p.task_count) : 0;
  const matchedRequirement = pattern && !nameOnly && !pattern.test(p.name);
  const snippet = matchedRequirement && p.match_excerpt || p.requirement;
  const stages = (p.stages ?? []).map(({ role, status, count }) =>
    (ROLES[role]?.name ?? role) + " " + TASK_STATUS[status] + (count > 1 ? " × " + count : ""));
  if (p.status === "failed" && p.blocked_tasks) stages.push(p.blocked_tasks + " 项受阻");
  const hasQualityFailure = p.stages?.some(s => s.status === "failed" && ["review", "test"].includes(s.role));
  const links = projectViews.filter(view => view.id === "files" ||
    (view.id === "quality" && hasQualityFailure) ||
    (view.id === "runs" && p.status !== "planning") ||
    (view.id === "deliveries" && p.status === "completed"));
  return (
    <article className="project-card" data-project={p.id} data-state={p.status} aria-label={p.name}>
      <button type="button" className="project-row" data-state={p.status}
        onClick={() => {
          directoryTarget.current = { id: p.id };
          onOpen(p.id, matchedRequirement ? term : undefined);
        }}
        data-matched-requirement={matchedRequirement} data-stages={!!stages.length} aria-describedby={`summary-${p.id}`}
        aria-label={`打开项目 ${p.name} · ${projectStatus(p.status)} · ${p.completed_tasks}/${p.task_count} 任务`}>
        <span className="project-glyph"><Icon name="folder" size={20} /></span>
        <strong title={p.name}>{highlight(p.name, pattern)}</strong>
        <span className="status-pill" data-status={p.status}>{projectStatus(p.status)}</span>
        <span id={`summary-${p.id}`} className="project-description">
          {!!stages.length && <span className="project-stages">{stages.join(" · ")}</span>}
          <span className="project-summary">{matchedRequirement && !pattern.test(snippet)
            ? "匹配内容在需求后文，打开项目查看" : highlight(snippet, nameOnly ? undefined : pattern, true)}</span>
        </span>
        <span className="project-completion">
          <span className="progress-track" aria-hidden="true"><span style={{ width: percent + "%" }} /></span>
          <span>{p.completed_tasks}/{p.task_count} 任务</span>
        </span>
      </button>
      <div className="project-links">
        {Number.isFinite(updated.getTime()) ?
          <time dateTime={p.updated_at} title={`更新于 ${updated.toLocaleString("zh-CN")}`}>{dateFormat.format(updated)}</time>
          : <span>时间未知</span>}
        {links.map(view => <a key={view.id} data-view={view.id} href={`#/projects/${p.id}/${view.id}`}
          onClick={e => {
            if (!e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey) directoryTarget.current = { id: p.id, view: view.id };
          }}
          aria-label={`${view.label} · ${p.name}`} title={view.label}>
          <Icon name={view.icon} size={15} />{view.id === "runs" ? "历史" : view.short}
        </a>)}
      </div>
    </article>
  );
}

export type DirectoryTarget = { id: string; view?: string };
type Props = {
  brief?: ReusableBrief;
  directoryTarget: RefObject<DirectoryTarget | null>;
  collapsed: boolean;
  onCollapse: (collapsed: boolean) => void;
  onOpen: (id: string, find?: string) => void;
  onDirtyChange: (dirty: boolean) => void;
  supportsSkills: boolean;
  filters: Filters;
  setFilters: (filters: Filters) => void;
};

export default function ProjectList({ onOpen, onDirtyChange, supportsSkills, filters, setFilters, brief,
  directoryTarget, collapsed, onCollapse }: Props) {
  const [composing, setComposing] = useState(false);
  const { stats, results, error, refresh } = useProjectDirectory(filters, setFilters, composing);
  const { query, scope, category, sort, stage } = filters;
  const term = query.trim();
  const pattern = term ? new RegExp("(" + escapeSearch(term) + ")", "iu") : undefined;
  const [layout, setLayout] = useState(() => {
    try { return localStorage.getItem("madp-layout") === "list" ? "list" : "grid"; }
    catch { return "grid"; }
  });
  const toolbar = useRef<HTMLDivElement>(null);
  const cards = useRef<HTMLElement>(null);
  const [pending, setPending] = useState(() => brief || !directoryTarget.current ? null
    : { filters, ...directoryTarget.current });
  useLayoutEffect(() => {
    directoryTarget.current = null;
  }, [directoryTarget]);
  useLayoutEffect(() => {
    if (!pending || (!results && !error && pending.filters === filters)) return;
    setPending(null);
    // Do this once on return. A new search, dialog or edit always takes precedence.
    if (!results || pending.filters !== filters || document.activeElement !== document.body) return;
    const card = cards.current?.querySelector(`[data-project="${CSS.escape(pending.id)}"]`);
    const link = pending.view && card?.querySelector<HTMLAnchorElement>(`[data-view="${pending.view}"]`);
    const target = link || card?.querySelector<HTMLButtonElement>(".project-row");
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "center" });
  }, [pending, filters, results, error]);
  const pages = Math.ceil((results?.matched ?? 0) / PAGE_SIZE);
  const update = (values: Partial<Filters>) => {
    const next = { ...filters, page: 1, ...values };
    // An IME can briefly clear the input while replacing selected text.
    if (!next.query.trim() && !composing) next.scope = "all";
    if (next.category !== category) next.stage = null;
    setFilters(next);
  };
  const finishComposition = (value: string) => {
    setComposing(false);
    if (value !== query || (!value.trim() && scope === "name")) {
      update({ query: value, scope: value.trim() ? scope : "all" });
    }
  };
  const reveal = (values: Partial<Filters>) => {
    update(values);
    const target = toolbar.current?.querySelector<HTMLButtonElement>(`[data-category="${values.category ?? category}"]`);
    target?.focus({ preventScroll: true });
    toolbar.current?.scrollIntoView({ block: "start" });
  };

  return (
    <div className="page-stack project-overview">
      {stats?.total !== 0 && <Overview stats={stats} selected={term || stage ? undefined : category}
        select={category => reveal({ category, query: "", stage: null })} />}
      <ProjectCreator empty={stats?.total === 0} supportsSkills={supportsSkills} onOpen={onOpen}
        collapsed={collapsed} onCollapse={onCollapse} returning={!!pending} onDirtyChange={onDirtyChange} brief={brief} />
      {(!!stats?.total || !!query || category !== "all") && (
        <div className="list-toolbar" ref={toolbar}>
          <div className="categories" role="group" aria-label="按状态筛选">
            {categories.map(([key, label]) => (
              <button key={key} type="button" data-category={key} aria-pressed={category === key}
                onClick={() => update({ category: key })}>{label}</button>
            ))}
          </div>
          <div className="list-controls">
            <label className="search-field">
              <Icon name="search" />
              <input type="search" aria-label="搜索项目" placeholder="搜索名称或需求" maxLength={255}
                autoCapitalize="none" spellCheck={false}
                onCompositionStart={() => setComposing(true)}
                onCompositionEnd={event => finishComposition(event.currentTarget.value)}
                onBlur={event => composing && finishComposition(event.currentTarget.value)}
                value={query} onChange={event => update({ query: event.target.value })} />
            </label>
            <select aria-label="项目排序" value={sort} onChange={e => update({ sort: e.target.value as ProjectSort })}>
              <option value="updated">最近更新</option>
              <option value="created">最新创建</option>
              <option value="name">按名称</option>
            </select>
            <div className="layout-toggle" role="group" aria-label="排列方式">
              {(["grid", "list"] as const).map(mode => (
                <button key={mode} type="button" aria-pressed={layout === mode}
                  aria-label={mode === "grid" ? "卡片视图" : "列表视图"} onClick={() => {
                    setLayout(mode);
                    try { localStorage.setItem("madp-layout", mode); } catch { /* optional */ }
                  }}><Icon name={mode} /></button>
              ))}
            </div>
          </div>
        </div>
      )}
      {error && <div role="alert" className="error-note">
        项目列表读取失败，{error.message} {results && "当前显示上次加载的结果。"}
        <button className="button compact" disabled={error.retrying} onClick={refresh}>
          {error.retrying ? "正在重试…" : "重试"}
        </button>
      </div>}
      {(term || category !== "all") && <div className="project-matches">
        <span role="status">{results && `匹配 ${results.matched} / ${results.total} 个项目`}</span>
        {(category === "active" || category === "failed") && <label className="stage-filter">
          {category === "active" ? "执行环节" : "失败环节"}
          <select value={stage ?? ""} onChange={e => update({ stage: e.target.value || null })}>
            <option value="">全部环节</option>
            {/* Automatic repair runs on the test task, without creating a debug task. */}
            {Object.entries(ROLES).filter(([id]) => id !== "debug").map(([id, role]) =>
              <option key={id} value={id}>{id === "test" ? "自动测试与修复" : role.name}</option>)}
          </select>
        </label>}
        {term && <label className="project-scope">
          <input type="checkbox" checked={scope === "name"}
            onChange={event => update({ scope: event.target.checked ? "name" : "all" })} />
          仅搜名称
        </label>}
        <button type="button" className="button compact" onClick={() => reveal({ category: "all", query: "" })}>清空筛选</button>
      </div>}
      {!results && !error && !composing && <p className="empty" role="status">正在读取项目…</p>}
      {results && results.total > 0 && (
        <section ref={cards} className="project-list" data-layout={layout} aria-label="项目">
          {!results.matched && <p className="panel empty">没有匹配当前筛选条件的项目</p>}
          {results.items.map(project => <ProjectCard key={project.id} project={project} onOpen={onOpen}
            pattern={pattern} nameOnly={scope === "name"} term={term} directoryTarget={directoryTarget} />)}
        </section>
      )}
      {results && pages > 1 && <nav className="pagination" aria-label="项目分页">
        <button className="button" disabled={results.page <= 1} onClick={() => reveal({ page: results.page - 1 })}>上一页</button>
        <span role="status">第 {results.page} / {pages} 页</span>
        <button className="button" disabled={results.page >= pages} onClick={() => reveal({ page: results.page + 1 })}>下一页</button>
      </nav>}
    </div>
  );
}
