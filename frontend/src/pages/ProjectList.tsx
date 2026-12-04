import { useEffect, useState, useCallback } from "react";
import { listProjects, createProject, listSkills, type AgentSkill, type Project } from "../api";

import { projectStatus } from "../status";

export default function ProjectList({ onOpen, supportsSkills }: {
  onOpen: (id: string) => void; supportsSkills: boolean;
}) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [req, setReq] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selectedSkillIds, setSelectedSkillIds] = useState<string[] | null>(null);
  const [skillError, setSkillError] = useState(false);
  const skillIds = selectedSkillIds ?? skills.map(skill => skill.name);

  useEffect(() => {
    if (!supportsSkills) return;
    let current = true;
    listSkills().then(
      available => { if (current) setSkills(available); },
      () => { if (current) setSkillError(true); },
    );
    return () => { current = false; };
  }, [supportsSkills]);

  const load = useCallback(async () => {
    try {
      setProjects(await listProjects());
    } catch (err) {
      setError(String(err));
    }
  }, []);
  useEffect(() => { load(); }, [load]);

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
  const active = projects.filter(project => ["architecting", "coding", "testing", "reviewing"].includes(project.status)).length;

  return (
    <div className="page-stack">
      <section className="workspace-heading">
        <div>
          <p className="eyebrow">研发工作台</p>
          <h1>项目列表</h1>
        </div>
        <button type="button" onClick={() => setShowCreate(true)} className="button primary">＋ 新建项目</button>
      </section>

      <div className="metrics" aria-label="项目统计">
        <div><span>全部项目</span><strong>{projects.length}</strong></div>
        <div><span>运行中</span><strong>{active}</strong></div>
        <div><span>已交付</span><strong>{completed}</strong></div>
      </div>

      {error && <p role="alert" className="error-note">{error}</p>}

      {showCreate && (
        <form className="panel form-panel" onSubmit={event => { event.preventDefault(); void handleCreate(); }}>
          <h2>新建项目</h2>
          <label htmlFor="project-name">项目名称</label>
          <input id="project-name" value={name} onChange={e => setName(e.target.value)} placeholder="项目名称" required autoFocus />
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

      <section className="project-list" aria-label="项目">
        {projects.length === 0 && <p className="panel empty">暂无项目</p>}
        {projects.map(p => (
          <button key={p.id} onClick={() => onOpen(p.id)} className="project-row">
            <span className="project-glyph" aria-hidden="true">▤</span>
            <span className="project-copy"><strong>{p.name}</strong><span>{p.requirement}</span></span>
            <span className="status-pill" data-status={p.status}>{projectStatus(p.status)}</span>
            <time dateTime={p.created_at}>{new Date(p.created_at).toLocaleDateString("zh-CN")}</time>
            <span className="chevron" aria-hidden="true">›</span>
          </button>
        ))}
      </section>
    </div>
  );
}
