import { useRef, useState } from "react";
import Icon from "../components/Icon";
import type { ProjectCategory, ProjectPage, ProjectSummary, ProjectSort } from "../api";
import { projectStatus } from "../status";
import ProjectCreator from "./ProjectCreator";
import { PAGE_SIZE, useProjectDirectory, type Filters } from "./useProjectDirectory";
import "./ProjectList.css";

const categories = [
  ["all", "全部"], ["planning", "待启动"], ["active", "运行中"],
  ["completed", "已交付"], ["failed", "失败"], ["cancelled", "已取消"],
] as const;

const counters = [
  ["all", "total", "全部项目", "layers"], ["active", "active", "运行中", "running"],
  ["completed", "completed", "已交付", "delivered"], ["failed", "failed", "失败", "warning"],
] as const;

function Overview({ stats, select }: { stats?: ProjectPage; select: (key: ProjectCategory) => void }) {
  return (
    <section className="overview" aria-label="项目统计">
      <h2>研发工作台</h2>
      <div className="counters">
        {counters.map(([category, field, label, icon]) => (
          <button type="button" key={field} onClick={() => select(category)} disabled={!stats?.total}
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

function ProjectCard({ project: p, onOpen }: { project: ProjectSummary; onOpen: (id: string) => void }) {
  const updated = new Date(p.updated_at);
  const percent = p.task_count ? Math.round(100 * p.completed_tasks / p.task_count) : 0;
  return (
    <button className="project-row" data-state={p.status} onClick={() => onOpen(p.id)}>
      <span className="project-glyph"><Icon name="folder" size={20} /></span>
      <strong title={p.name}>{p.name}</strong>
      <span className="status-pill" data-status={p.status}>{projectStatus(p.status)}</span>
      <span className="project-summary">{p.requirement}</span>
      <span className="project-completion">
        <span className="progress-track" aria-hidden="true"><span style={{ width: percent + "%" }} /></span>
        <span>{p.completed_tasks}/{p.task_count} 任务</span>
      </span>
      <time dateTime={p.updated_at} title={updated.toLocaleString("zh-CN")}>{dateFormat.format(updated)} 更新</time>
      <Icon name="arrow" />
    </button>
  );
}

type Props = {
  onOpen: (id: string) => void;
  supportsSkills: boolean;
  filters: Filters;
  setFilters: (filters: Filters) => void;
};

export default function ProjectList({ onOpen, supportsSkills, filters, setFilters }: Props) {
  const { stats, results, error, refresh } = useProjectDirectory(filters, setFilters);
  const { query, category, sort } = filters;
  const [layout, setLayout] = useState(() => {
    try { return localStorage.getItem("madp-layout") === "list" ? "list" : "grid"; }
    catch { return "grid"; }
  });
  const toolbar = useRef<HTMLDivElement>(null);
  const pages = Math.ceil((results?.matched ?? 0) / PAGE_SIZE);
  const update = (values: Partial<Filters>) => setFilters({ ...filters, page: 1, ...values });
  const changePage = (page: number) => {
    update({ page });
    toolbar.current?.focus({ preventScroll: true });
    toolbar.current?.scrollIntoView({ block: "start" });
  };

  return (
    <div className="page-stack project-overview">
      <Overview stats={stats} select={category => update({ category, query: "" })} />
      <ProjectCreator empty={stats?.total === 0} supportsSkills={supportsSkills} onOpen={onOpen} />
      {(!!stats?.total || !!query || category !== "all") && (
        <div className="list-toolbar" ref={toolbar} tabIndex={-1}>
          <div className="categories" role="group" aria-label="按状态筛选">
            {categories.map(([key, label]) => (
              <button key={key} type="button" aria-pressed={category === key}
                onClick={() => update({ category: key })}>{label}</button>
            ))}
          </div>
          <div className="list-controls">
            <label className="search-field">
              <Icon name="search" />
              <input type="search" aria-label="搜索项目" placeholder="搜索名称或需求" maxLength={255}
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
        项目列表读取失败，{error} {results && "当前显示上次加载的结果。"}
        <button className="button compact" onClick={refresh}>重试</button>
      </div>}
      {(query.trim() || category !== "all") && <div className="project-matches">
        <span role="status">{results && `匹配 ${results.matched} / ${results.total} 个项目`}</span>
        <button type="button" className="button compact" onClick={() => update({ category: "all", query: "" })}>清空筛选</button>
      </div>}
      {!results && !error && <p className="empty" role="status">正在读取项目…</p>}
      {results && results.total > 0 && (
        <section className="project-list" data-layout={layout} aria-label="项目">
          {!results.matched && <p className="panel empty">没有匹配当前筛选条件的项目</p>}
          {results.items.map(project => <ProjectCard key={project.id} project={project} onOpen={onOpen} />)}
        </section>
      )}
      {results && pages > 1 && <nav className="pagination" aria-label="项目分页">
        <button className="button" disabled={results.page <= 1} onClick={() => changePage(results.page - 1)}>上一页</button>
        <span role="status">第 {results.page} / {pages} 页</span>
        <button className="button" disabled={results.page >= pages} onClick={() => changePage(results.page + 1)}>下一页</button>
      </nav>}
    </div>
  );
}
