import { useEffect, useState, useCallback } from "react";
import { listProjects, createProject, type Project } from "../api";

import { projectStatus } from "../status";

export default function ProjectList({ onOpen }: { onOpen: (id: string) => void }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [req, setReq] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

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
      const p = await createProject({ name, requirement: req });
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
