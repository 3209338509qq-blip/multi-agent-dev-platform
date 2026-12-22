import { useEffect, useState, useCallback } from "react";
import { listProjects, createProject, listSkills, type AgentSkill, type Project } from "../api";
import { projectStatus } from "../status";

import "./ProjectList.css";

type FilterKind = "all" | "planning" | "active" | "completed" | "failed" | "cancelled";
type Draft = { name: string; requirement: string; skillIds: string[] | null };
const DRAFT_KEY = "madp:project-draft:v1";

function readDraft(): Draft | null {
  try {
    const data = JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? "null");
    if (!data || typeof data.name !== "string" || data.name.length > 255 ||
        typeof data.requirement !== "string" || (data.skillIds !== null &&
          (!Array.isArray(data.skillIds) || data.skillIds.some((id: unknown) => typeof id !== "string")))) {
      return null;
    }
    return data;
  } catch {
    return null;
  }
}

function discardDraft() {
  try { sessionStorage.removeItem(DRAFT_KEY); } catch { /* Browser storage may be disabled. */ }
}

function saveDraft(draft: Draft): string {
  const text = draft.name + "\n" + draft.requirement;
  if (/(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{12,}|bearer\s+\S+|(?:password|token|api[_-]?key|密码|密钥)["']?\s*[:=：]\s*\S|-----BEGIN .*PRIVATE KEY-----/i.test(text)) {
    discardDraft();
    return "疑似包含凭据，未保存草稿。请勿在需求中填写密钥。";
  }
  try {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    return "草稿已暂存于本标签页";
  } catch {
    discardDraft();
    return "浏览器无法暂存草稿，仍可创建项目";
  }
}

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
  {
    label: "库存台账",
    name: "小仓库 · 库存台账",
    requirement: "开发一个中文库存台账。按唯一 SKU 登记商品、名称和库存下限，初始库存为零。支持入库、领用、按时间倒序查看每件商品的流水和结余，库存小于或等于下限时显示补货提醒。并发领用不能超卖，失败时库存和流水都保持不变。使用 SQLite 保存数据，重启后可继续使用。提供手机可用的网页和覆盖库存边界、事务回滚的自动化测试。",
  },
];

export default function ProjectList({ onOpen, supportsSkills }: {
  onOpen: (id: string) => void; supportsSkills: boolean;
}) {
  const [listError, setListError] = useState("");
  const [ready, setReady] = useState(false);
  const [projects, setProjects] = useState<Project[]>([]);
  const [initialDraft] = useState(readDraft);
  const [showCreate, setShowCreate] = useState(!!initialDraft);
  const [name, setName] = useState(initialDraft?.name ?? "");
  const [req, setReq] = useState(initialDraft?.requirement ?? "");
  const [draftMessage, setDraftMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selectedSkillIds, setSelectedSkillIds] = useState<string[] | null>(supportsSkills ? initialDraft?.skillIds ?? null : null);
  const [skillsLoading, setSkillsLoading] = useState(supportsSkills);
  const [skillError, setSkillError] = useState(false);
  const [filter, setFilter] = useState<FilterKind>("all");
  const [query, setQuery] = useState("");
  const skillIds = skills.filter(s => selectedSkillIds === null || selectedSkillIds.includes(s.name)).map(s => s.name);
  const hasDraft = !!(name || req || selectedSkillIds !== null);

  useEffect(() => {
    if (hasDraft) {
      setDraftMessage(saveDraft({ name, requirement: req, skillIds: selectedSkillIds }));
    } else {
      discardDraft();
      setDraftMessage("");
    }
  }, [hasDraft, name, req, selectedSkillIds]);

  function clearDraft() {
    discardDraft();
    setName("");
    setReq("");
    setSelectedSkillIds(null);
    setError("");
  }

  const currentPreset = PRESETS.find(item => item.name === name && item.requirement === req);

  function applyPreset(preset: typeof PRESETS[number]) {
    if (!currentPreset && (name || req) &&
        !window.confirm("使用模板会替换当前项目名称和需求，保留已选技能。继续吗？")) return;
    setName(preset.name);
    setReq(preset.requirement);
    setError("");
  }

  useEffect(() => {
    if (!supportsSkills) return;
    let request = 0;
    const refreshSkills = async () => {
      const id = ++request;
      setSkillsLoading(true);
      try {
        const available = await listSkills();
        if (id !== request) return;
        setSkills(available);
        setSelectedSkillIds(prev => prev?.filter(name => available.some(s => s.name === name)) ?? null);
        setSkillError(false);
      } catch {
        if (id === request) {
          setSkillError(true);
          setSkills([]);
        }
      } finally {
        if (id === request) setSkillsLoading(false);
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
    if (loading || skillsLoading || !name.trim() || !req.trim()) return;
    setLoading(true);
    setError("");
    try {
      const p = await createProject({
        name, requirement: req,
        ...(skillIds.length ? { config: { skill_ids: skillIds } } : {}),
      });
      clearDraft();
      setShowCreate(false);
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
    if (filter !== "all" && filter !== "active" && filter !== project.status) return false;
    if (keyword && !`${project.name} ${project.requirement}`.toLowerCase().includes(keyword)) return false;
    return true;
  });

  return (
    <div className="page-stack project-overview">
      <section className="workspace-heading">
        <div>
          <p className="eyebrow">Multi-Agent Workspace</p>
          <h1>项目列表</h1>
          <p className="requirement">输入软件需求，自动编排需求拆解、架构设计、前后端编码、测试验证与代码审查。</p>
        </div>
        <button type="button" aria-expanded={showCreate} onClick={() => setShowCreate(open => !open)} className="button primary">
          {showCreate ? "收起表单" : hasDraft ? "继续编辑草稿" : "＋ 新建项目"}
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
                  aria-current={preset === currentPreset ? "true" : undefined}
                  disabled={loading} className="preset-chip"
                  onClick={() => applyPreset(preset)}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          </div>
          <label htmlFor="project-name">项目名称</label>
          <input disabled={loading} id="project-name" maxLength={255} value={name} onChange={e => setName(e.target.value)} placeholder="项目名称" required autoFocus />
          <label htmlFor="project-requirement">软件需求</label>
          <textarea disabled={loading} id="project-requirement" value={req} onChange={e => setReq(e.target.value)} placeholder="描述你的软件需求..." rows={3} required />
          {hasDraft && <div className="project-draft">
            <span role="status">{draftMessage}</span>
            <button className="button compact ghost" type="button" disabled={loading}
              onClick={() => { if (window.confirm("清除当前项目草稿与技能选择？")) clearDraft(); }}>清除草稿</button>
          </div>}
          {supportsSkills && (skills.length > 0 || skillError || skillsLoading) && (
            <fieldset className="skill-picker" disabled={loading || skillsLoading}>
              <legend>Agent 技能</legend>
              {skillsLoading ? <p className="subtle" role="status">正在读取技能…</p> : skillError && (
                <div className="actions">
                  <p className="subtle" role="status">技能目录不可用，直接创建将不启用技能。</p>
                  <button type="button" className="button compact" onClick={() => window.dispatchEvent(new Event("madp:skills-changed"))}>重试加载技能</button>
                </div>
              )}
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
            <button type="submit" disabled={loading || skillsLoading || !name.trim() || !req.trim()} className="button primary">{loading ? "创建中..." : "创建项目"}</button>
            <button type="button" disabled={loading} onClick={() => setShowCreate(false)} className="button">收起</button>
          </div>
        </form>
      )}

      {projects.length > 0 && (
        <div className="list-toolbar">
          <div className="filter-tabs" role="group" aria-label="按状态筛选">
            {([
              ["all", "全部"],
              ["planning", "待启动"],
              ["active", "运行中"],
              ["completed", "已交付"],
              ["failed", "失败"],
              ["cancelled", "已取消"],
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

      {projects.length > 0 && (keyword || filter !== "all") && <div className="project-matches">
        <span role="status">匹配 {visibleProjects.length} / {projects.length} 个项目</span>
        <button type="button" className="button compact" onClick={() => { setFilter("all"); setQuery(""); }}>清空筛选</button>
      </div>}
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
