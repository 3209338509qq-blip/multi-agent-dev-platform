import { useEffect, useState } from "react";
import { listSkills, type AgentSkill, type Project } from "../api";

export type ProjectDraft = {
  base: Project;
  name: string;
  requirement: string;
  skills: string[];
};

function skillIds(project: Project): string[] {
  const value = project.config.skill_ids;
  return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
}

export function startDraft(project: Project): ProjectDraft {
  return { base: project, name: project.name, requirement: project.requirement, skills: skillIds(project) };
}

export function changedFields({ base, name, requirement, skills }: ProjectDraft) {
  const original = skillIds(base);
  return {
    ...(name !== base.name && { name: name.trim() }),
    ...(requirement !== base.requirement && { requirement: requirement.trim() }),
    ...(skills.length !== original.length || skills.some(id => !original.includes(id)) ? { skill_ids: skills } : {}),
  };
}

// Reapply only local changes to the freshly read configuration. In particular,
// another window's skill additions must survive a local name or checkbox edit.
function mergeDraft(project: Project, draft: ProjectDraft): ProjectDraft {
  const original = skillIds(draft.base);
  const selected = new Set(skillIds(project));
  for (const id of original) if (!draft.skills.includes(id)) selected.delete(id);
  for (const id of draft.skills) if (!original.includes(id)) selected.add(id);
  return {
    base: project,
    name: draft.name === draft.base.name ? project.name : draft.name,
    requirement: project.status !== "planning" || draft.requirement === draft.base.requirement
      ? project.requirement : draft.requirement,
    skills: Array.from(selected),
  };
}

export default function ProjectEditor({ project, draft, onChange, onSave, onCancel, busy, active }: {
  project: Project; draft: ProjectDraft; onChange: (draft: ProjectDraft) => void;
  onSave: () => void; onCancel: () => void; busy: boolean; active: boolean;
}) {
  const [skills, setSkills] = useState<AgentSkill[]>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let current = true;
    setError(false);
    setSkills(undefined);
    listSkills().then(
      result => { if (current) setSkills(result); },
      () => { if (current) setError(true); },
    );
    return () => { current = false; };
  }, [attempt, project.updated_at]);

  const stale = project.updated_at !== draft.base.updated_at;
  const changes = changedFields(draft);
  const locked = project.status !== "planning";
  const linked = new Set([...skillIds(draft.base), ...draft.skills]);
  const missing = skills ? Array.from(linked).filter(id => !skills.some(skill => skill.name === id)) : [];
  const ready = !busy && !active && !stale && !!draft.name.trim() && (locked || !!draft.requirement.trim())
    && (!changes.skill_ids || (!!skills && !missing.some(id => draft.skills.includes(id))));

  function sync() {
    if (locked && changes.requirement !== undefined &&
        !window.confirm("项目已经启动，原需求无法再修改。放弃草稿中的需求并保留其他修改？")) return;
    onChange(mergeDraft(project, draft));
  }

  return <form className="panel form-panel" aria-label="编辑项目信息"
    onSubmit={e => { e.preventDefault(); if (ready) onSave(); }}>
    <div className="form-head">
      <h2>编辑项目信息</h2>
      <span className="subtle">{locked ? "已运行过的项目请使用「继续迭代」追加需求" : "项目尚未启动，可修改名称、需求与技能配置"}</span>
    </div>
    {stale && <div className="project-conflict" role="alert">
      <strong>项目已更新，你的草稿仍保留。</strong>
      <p>最新名称 · {project.name}</p>
      <p>最新技能 · {skillIds(project).join("、") || "无"}</p>
      <div>最新需求</div>
      <pre tabIndex={0}>{project.requirement}</pre>
      <p>合并会保留你改过的字段和技能勾选，其他内容使用最新值。请核对后再保存。</p>
      <button type="button" className="button compact" onClick={sync} disabled={busy || active}>合并到草稿</button>
    </div>}
    <label htmlFor="edit-project-name">项目名称</label>
    <input id="edit-project-name" maxLength={255} value={draft.name} required disabled={busy}
      onChange={e => onChange({ ...draft, name: e.target.value })} />
    <label htmlFor="edit-project-req">软件需求</label>
    <textarea id="edit-project-req" rows={3} value={draft.requirement} readOnly={locked} disabled={busy}
      onChange={e => onChange({ ...draft, requirement: e.target.value })} required={!locked} />
    <div className="actions">
      <span className="subtle" role="status">{error ? "技能目录加载失败，已有选择保留。" :
        !skills ? "正在读取技能目录…" : "已选 " + draft.skills.length + " 项技能"}</span>
      <button className="button compact" type="button" disabled={busy || (!skills && !error)}
        onClick={() => setAttempt(n => n + 1)}>刷新技能</button>
    </div>
    {skills && <fieldset className="skill-picker" disabled={busy}>
      <legend>Agent 技能</legend>
      {missing.map(id => <label key={id}>
        <input type="checkbox" checked={draft.skills.includes(id)}
          onChange={e => onChange({ ...draft, skills: e.target.checked
            ? [...draft.skills, id] : draft.skills.filter(s => s !== id) })} />
        <span><strong>{id} · 不可用</strong>
          <small>{draft.skills.includes(id) ? "运行时将跳过。修改技能选择前请取消勾选，或重新安装后刷新技能。"
            : "保存后将解除关联。重新勾选可撤销。"}</small>
        </span>
      </label>)}
      {skills.map(skill => <label key={skill.name} htmlFor={"edit-skill-" + skill.name}>
        <input type="checkbox" id={"edit-skill-" + skill.name} checked={draft.skills.includes(skill.name)}
          onChange={e => onChange({ ...draft, skills: e.target.checked
            ? [...draft.skills, skill.name] : draft.skills.filter(id => id !== skill.name) })} />
        <span><strong>{skill.title}</strong><small>{skill.description}</small></span>
      </label>)}
    </fieldset>}
    {active && <p className="subtle">项目正在运行，结束后可保存修改。</p>}
    <div className="actions">
      <button type="submit" disabled={!ready} className="button primary">{busy ? "处理中…" : "保存修改"}</button>
      <button type="button" disabled={busy} onClick={onCancel} className="button">取消</button>
    </div>
  </form>;
}
