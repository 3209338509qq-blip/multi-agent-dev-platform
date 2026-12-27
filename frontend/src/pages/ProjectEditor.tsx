import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { listSkills, type AgentSkill, type Project } from "../api";
import "./ProjectEditor.css";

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
    ...(name !== base.name && name.trim() !== base.name && { name: name.trim() }),
    ...(requirement !== base.requirement && requirement.trim() !== base.requirement && { requirement: requirement.trim() }),
    ...(skills.length !== original.length || skills.some(id => !original.includes(id)) ? { skill_ids: skills } : {}),
  };
}

const fields = ["name", "requirement"] as const;
type Field = typeof fields[number];
const labels = { name: "项目名称", requirement: "软件需求" };
type Choice = "draft" | "latest";
type Choices = Partial<Record<Field, Choice>>;

// Reapply only local changes to the freshly read configuration. In particular,
// another window's skill additions must survive a local name or checkbox edit.
function mergeDraft(project: Project, draft: ProjectDraft, choices: Choices): ProjectDraft {
  const original = skillIds(draft.base);
  const selected = new Set(skillIds(project));
  for (const id of original) if (!draft.skills.includes(id)) selected.delete(id);
  for (const id of draft.skills) if (!original.includes(id)) selected.add(id);
  const changes = changedFields(draft);
  const merged = startDraft(project);
  for (const field of fields) {
    if (field === "requirement" && project.status !== "planning") continue;
    if (changes[field] !== undefined && choices[field] !== "latest") merged[field] = draft[field];
  }
  return { ...merged, skills: Array.from(selected) };
}

// Find the differing middle without splitting surrogate pairs or allocating
// a line-by-line diff for a long requirement.
function differingRange(a: string, b: string) {
  const size = Math.min(a.length, b.length);
  let start = 0, tail = 0;
  while (start < size && a.charCodeAt(start) === b.charCodeAt(start)) start++;
  if (start && /[\uD800-\uDBFF]/.test(a[start - 1])) start--;
  while (tail < size - start && a.charCodeAt(a.length - 1 - tail) === b.charCodeAt(b.length - 1 - tail)) tail++;
  if (tail && /[\uDC00-\uDFFF]/.test(a[a.length - tail])) tail--;
  return { start, tail };
}

function CompareField({ field, draft, latest, choice, choose }: {
  field: Field; draft: ProjectDraft; latest: string; choice?: Choice; choose: (value: Choice) => void;
}) {
  const group = useRef<HTMLFieldSetElement>(null);
  const local = draft[field].trim();
  const { start, tail } = differingRange(local, latest);
  useLayoutEffect(() => {
    for (const mark of group.current?.querySelectorAll("mark") ?? []) {
      const pane = mark.parentElement!;
      const offset = mark.getBoundingClientRect().top - pane.getBoundingClientRect().top;
      pane.scrollTop += offset - pane.clientHeight / 3;
    }
  }, [local, latest]);
  return <fieldset ref={group} className="edit-compare">
    <legend>{labels[field]} · 两边都已修改</legend>
    <div className="edit-options">
      {(["draft", "latest"] as const).map(key => {
        const title = key === "draft" ? "保留我的草稿" : "采用最新内容";
        const text = key === "draft" ? local : latest;
        const end = text.length - tail;
        return <div key={key} data-selected={choice === key}>
          <label>
            <input type="radio" name={"resolve-" + field} checked={choice === key}
              onChange={() => choose(key)} />
            {title}
          </label>
          <pre tabIndex={0} role="region" aria-label={labels[field] + " · " + title}>
            {text.slice(0, start)}<mark>{text ? text.slice(start, end) : "（空白）"}</mark>{text.slice(end)}
          </pre>
        </div>;
      })}
    </div>
    <details>
      <summary>查看编辑前的{labels[field]}</summary>
      <pre tabIndex={0}>{draft.base[field]}</pre>
    </details>
  </fieldset>;
}

export default function ProjectEditor({ project, draft, onChange, onSave, onCancel, busy, active, saveError }: {
  project: Project; draft: ProjectDraft; onChange: (draft: ProjectDraft) => void;
  onSave: () => void; onCancel: () => void; busy: boolean; active: boolean; saveError?: string;
}) {
  const [skills, setSkills] = useState<AgentSkill[]>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const feedback = useRef<HTMLParagraphElement>(null);
  const submitted = useRef(false);
  useLayoutEffect(() => { heading.current?.focus(); }, []);
  useLayoutEffect(() => {
    // A disabled submit button loses focus in Chromium. A background failure
    // must not pull focus out of a different view or a dialog opened meanwhile.
    if (busy || !submitted.current) return;
    submitted.current = false;
    const note = feedback.current;
    if (note && (document.activeElement === document.body || note.closest("form")?.contains(document.activeElement))) {
      note.focus({ preventScroll: true });
      note.scrollIntoView({ block: "nearest" });
    }
  }, [busy, saveError]);
  // A choice applies only to the exact pair of values the user inspected.
  const [review, setReview] = useState<{ revision: string; choices: Choices }>();
  const choices = review && review.revision === project.updated_at ? review.choices : {};
  const superseded = review && review.revision !== project.updated_at && Object.values(review.choices).some(Boolean);
  function choose(field: Field, choice?: Choice) {
    setReview({ revision: project.updated_at, choices: { ...choices, [field]: choice } });
  }
  function edit(field: Field, value: string) {
    if (choices[field]) choose(field);
    onChange({ ...draft, [field]: value });
  }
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
  const conflicts = fields.filter(field => stale && (field !== "requirement" || !locked) &&
    changes[field] !== undefined && project[field] !== draft.base[field] && changes[field] !== project[field]);
  const unresolved = conflicts.some(field => !choices[field]);
  const original = skillIds(draft.base);
  const linked = new Set([...original, ...draft.skills]);
  const added = draft.skills.filter(id => !original.includes(id));
  const removed = original.filter(id => !draft.skills.includes(id));
  const missing = skills ? Array.from(linked).filter(id => !skills.some(skill => skill.name === id)) : [];
  const ready = !busy && !active && !stale && !!draft.name.trim() && (locked || !!draft.requirement.trim())
    && (!changes.skill_ids || (!!skills && !missing.some(id => draft.skills.includes(id))));

  function sync() {
    if (unresolved || busy || active) return;
    if (locked && changes.requirement !== undefined && changes.requirement !== project.requirement &&
        !window.confirm("项目已经启动，原需求无法再修改。放弃草稿中的需求并保留其他修改？")) return;
    onChange(mergeDraft(project, draft, choices));
    setReview(undefined);
    heading.current?.focus();
  }

  return <form id="project-editor" className="panel form-panel project-editor" aria-label="编辑项目信息"
    onSubmit={e => {
      e.preventDefault();
      if (ready) {
        submitted.current = true;
        onSave();
      }
    }}>
    <div className="form-head">
      <h2 ref={heading} tabIndex={-1} aria-describedby={Object.keys(changes).length ? "project-draft-summary" : undefined}>
        编辑项目信息
      </h2>
      <span className="subtle">{locked ? "已运行过的项目请使用「继续迭代」追加需求" : "项目尚未启动，可修改名称、需求与技能配置"}</span>
    </div>
    {saveError && <p ref={feedback} role="alert" tabIndex={-1} className="error-note">
      保存失败，草稿仍保留。{saveError.replace(/^Error:\s*/, "")}
    </p>}
    {stale && <div className="project-conflict">
      <strong role={saveError ? "status" : "alert"}>{superseded
        ? "项目再次更新，已清除先前的选择。草稿仍保留。" : "项目已更新，你的草稿仍保留。"}</strong>
      {conflicts.map(field => <CompareField key={field} field={field} draft={draft} latest={project[field]}
        choice={choices[field]} choose={value => choose(field, value)} />)}
      {!conflicts.includes("name") && <p>最新名称 · {project.name}</p>}
      <p>最新技能 · {skillIds(project).join("、") || "无"}</p>
      {!conflicts.includes("requirement") && <details open={project.requirement !== draft.base.requirement}>
        <summary>最新需求</summary>
        <pre tabIndex={0}>{project.requirement}</pre>
      </details>}
      <p role="status">{unresolved ? "请为每个冲突字段选择要保留的内容。" :
        "未冲突的修改与技能勾选会自动合并。合并后仍需核对并保存。"}</p>
      <button type="button" className="button compact" onClick={sync} disabled={busy || active || unresolved}>合并到草稿</button>
    </div>}
    <label htmlFor="edit-project-name">项目名称</label>
    <input id="edit-project-name" maxLength={255} value={draft.name} required disabled={busy}
      onChange={e => edit("name", e.target.value)} />
    <label htmlFor="edit-project-req">软件需求</label>
    <textarea id="edit-project-req" rows={3} value={draft.requirement} readOnly={locked} disabled={busy}
      onChange={e => edit("requirement", e.target.value)} required={!locked} />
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
    {Object.keys(changes).length > 0 && <div id="project-draft-summary" className="edit-summary" role="status">
      <strong>未保存的改动</strong>
      {fields.map(field => changes[field] !== undefined && <span key={field}>{labels[field]}</span>)}
      {added.length > 0 && <span>新增技能 · {added.join("、")}</span>}
      {removed.length > 0 && <span>移除技能 · {removed.join("、")}</span>}
    </div>}
    {active && <p className="subtle">项目正在运行，结束后可保存修改。</p>}
    <div className="actions">
      <button type="submit" disabled={!ready} className="button primary">{busy ? "处理中…" : "保存修改"}</button>
      <button type="button" disabled={busy} onClick={onCancel} className="button">取消</button>
    </div>
  </form>;
}
