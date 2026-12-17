import { useEffect, useState, useCallback } from "react";
import { listProjects, createProject, listSkills, type AgentSkill, type Project } from "../api";
import { projectStatus } from "../status";

type FilterKind = "all" | "active" | "completed" | "failed";

const ACTIVE_STATUSES = new Set(["architecting", "coding", "testing", "reviewing"]);

const PRESETS = [
  {
    label: "个人词汇练习",
    name: "每日词汇复习助手",
    requirement: "构建一个个人英语词汇每日复习 Web 应用，支持词库管理、按遗忘曲线推送今日单词、掌握度标记与学习进度统计。",
  },
  {
    label: "班费收支管理",
    name: "班级财务记账系统",
    requirement: "开发一个班费收支管理系统，支持成员列表、收入/支出流水录入、分类筛选、余额汇总与月度报表。",
  },
  {
    label: "极简待办看板",
    name: "轻量任务看板",
    requirement: "实现一个个人任务看板应用，支持待办/进行中/已完成三列状态切换、优先级标签、截止日期提醒与关键词搜索。",
  },
];

export default function ProjectList({ onOpen, supportsSkills }: {
  onOpen: (id: string) => void; supportsSkills: boolean;
}) {
  const [listError, setListError] = useState("");
  const [ready, setReady] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [req, setReq] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selectedSkillIds, setSelectedSkillIds] = useState<string[] | null>(null);
  const [skillError, setSkillError] = useState(false);
  const [filter, setFilter] = useState<FilterKind>("all");
  const [query, setQuery] = useState("");
  const skillIds = selectedSkillIds ?? skills.map(skill => skill.name);

  useEffect(() => {
    if (!supportsSkills) return;
    let request = 0;
    const refreshSkills = async () => {
      const id = ++request;
      try {
        const available = await listSkills();
        if (id !== request) return;
        setSkills(available);
        setSelectedSkillIds(prev => prev?.filter(name => available.some(s => s.name === name)) ?? null);
        setSkillError(false);
      } catch {
        if (id === request) setSkillError(true);
      }
    };
    void refreshSkills();
    window.addEventListener("madp:skills-changed", refreshSkills);
    return () => {
      request++;
      window.removeEventListener("madp:skills-changed", refreshSkills);
    };
  }, [supportsSkills]);

  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(n => n + 1), []);
  useEffect(() => {
    let current = true;
    let timer: number;
    async function load() {
      let delay = 15000;
      try {
        const data = await listProjects();
        if (!current) return;
        setProjects(data);
        setReady(true);
        setListError("");
        if (data.some(p => ACTIVE_STATUSES.has(p.status))) delay = 3000;
      } catch (err) {
        if (current) setListError(String(err));
      } finally {
        if (current) timer = window.setTimeout(load, delay);
      }
    }
    void load();
    window.addEventListener("focus", refresh);
    return () => { current = false; window.clearTimeout(timer); window.removeEventListener("focus", refresh); };
  }, [revision, refresh]);

  const handleCreate = async () => {
    if (!name.trim() || !req.trim()) return;
    setLoading(true);
    setError("");
    try {
      const p = await createProject({
        name, requirement: req,
        ...(skillIds.length ? { config: { skill_ids: skillIds } } : {}),
      });
      setName(""); setReq(""); setShowCreate(false);
      onOpen(p.id);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  };

  const completed = projects.filter(project => project.status === "completed").length;
  const active = projects.filter(project => ACTIVE_STATUSES.has(project.status)).length;
  const keyword = query.trim().toLowerCase();
  const visibleProjects = projects.filter(project => {
    if (filter === "active" && !ACTIVE_STATUSES.has(project.status)) return false;
    if (filter === "completed" && project.status !== "completed") return false;
    if (filter === "failed" && project.status !== "failed" && project.status !== "cancelled") return false;
    if (keyword && !`${project.name} ${project.requirement}`.toLowerCase().includes(keyword)) return false;
    return true;
  });

  return (
    <div className="page-stack">
      <section className="workspace-heading">
        <div>
          <p className="eyebrow">Multi-Agent Workspace</p>
          <h1>项目列表</h1>
          <p className="requirement">输入软件需求，自动编排需求拆解、架构设计、前后端编码、测试验证与代码审查。</p>
        </div>
        <button type="button" onClick={() => setShowCreate(open => !open)} className="button primary">
          {showCreate ? "收起表单" : "＋ 新建项目"}
        </button>
      </section>

      <div className="metrics" aria-label="项目统计">
        <div><span>全部项目</span><strong>{projects.length}</strong></div>
        <div data-tone="active"><span>运行中</span><strong>{active}</strong></div>
        <div data-tone="good"><span>已交付</span><strong>{completed}</strong></div>
      </div>

      {listError && <div role="alert" className="error-note">
        项目列表读取失败，{listError} <button className="button compact" onClick={refresh}>重试</button>
      </div>}
      {error && <p role="alert" className="error-note">{error}</p>}

      {showCreate && (
        <form className="panel form-panel" onSubmit={event => { event.preventDefault(); void handleCreate(); }}>
          <div className="form-head">
            <h2>新建项目</h2>
            <div className="preset-row" aria-label="快速模板">
              {PRESETS.map(preset => (
                <button
                  key={preset.label}
                  type="button"
                  className="preset-chip"
                  onClick={() => { setName(preset.name); setReq(preset.requirement); }}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>
          <label htmlFor="project-name">项目名称</label>
          <input id="project-name" maxLength={255} value={name} onChange={e => setName(e.target.value)} placeholder="项目名称" required autoFocus />
          <label htmlFor="project-requirement">软件需求</label>
          <textarea id="project-requirement" value={req} onChange={e => setReq(e.target.value)} placeholder="描述你的软件需求..." rows={3} required />
          {supportsSkills && (skills.length > 0 || skillError) && (
            <fieldset className="skill-picker">
              <legend>Agent 技能</legend>
              {skillError && <p className="subtle" role="status">当前无法加载技能目录</p>}
              {skills.map(skill => (
                <label key={skill.name} htmlFor={"skill-" + skill.name}>
                  <input
                    type="checkbox" id={"skill-" + skill.name}
                    checked={skillIds.includes(skill.name)}
                    onChange={event => setSelectedSkillIds(
                      event.target.checked ? [...skillIds, skill.name] : skillIds.filter(id => id !== skill.name),
                    )}
                  />
                  <span><strong>{skill.title}</strong><small>{skill.description}</small></span>
                </label>
              ))}
            </fieldset>
          )}
          <div className="actions">
            <button type="submit" disabled={loading} className="button primary">{loading ? "创建中..." : "创建项目"}</button>
            <button type="button" onClick={() => setShowCreate(false)} className="button">取消</button>
          </div>
        </form>
      )}

      {projects.length > 0 && (
        <div className="list-toolbar">
          <div className="filter-tabs" role="group" aria-label="按状态筛选">
            {([
              ["all", "全部"],
              ["active", "运行中"],
              ["completed", "已交付"],
              ["failed", "失败/取消"],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className="filter-tab"
                aria-pressed={filter === key}
                onClick={() => setFilter(key)}
              >
                {label}
              </button>
            ))}
          </div>
          <input
            type="search"
            className="search-input"
            aria-label="搜索项目"
            placeholder="搜索项目名称或需求…"
            value={query}
            onChange={event => setQuery(event.target.value)}
          />
        </div>
      )}

      <section className="project-list" aria-label="项目">
        {!ready && !listError && <p className="empty" role="status">正在读取项目…</p>}
        {ready && projects.length === 0 && <p className="panel empty">暂无项目，点击右上角「新建项目」开始一次多 Agent 研发交付。</p>}
        {projects.length > 0 && visibleProjects.length === 0 && <p className="panel empty">没有匹配当前筛选条件的项目</p>}
        {visibleProjects.map(p => (
          <button key={p.id} onClick={() => onOpen(p.id)} className="project-row">
            <span className="project-glyph" aria-hidden="true">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M4 7V5a2 2 0 0 1 2-2h4l2 2h6a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7Z" />
              </svg>
            </span>
            <span className="status-pill" data-status={p.status}>{projectStatus(p.status)}</span>
            <span className="project-copy"><strong>{p.name}</strong><span>{p.requirement}</span></span>
            <time dateTime={p.created_at}>{new Date(p.created_at).toLocaleDateString("zh-CN")}</time>
            <span className="chevron" aria-hidden="true">›</span>
          </button>
        ))}
      </section>
    </div>
  );
}
