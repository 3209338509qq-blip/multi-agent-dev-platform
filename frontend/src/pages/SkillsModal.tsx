import { useCallback, useEffect, useRef, useState } from "react";
import {
  listSkills, getSkillDetail, createSkill, updateSkill, deleteSkill,
  type AgentSkill, type AgentSkillDetail,
} from "../api";

const ROLE_OPTIONS = [
  { id: "pm", label: "PM 需求" },
  { id: "architect", label: "Architect 架构" },
  { id: "backend", label: "Backend 后端" },
  { id: "frontend", label: "Frontend 前端" },
  { id: "review", label: "Review 审查" },
];

type Draft = Pick<AgentSkillDetail, "name" | "title" | "description" | "roles" | "instructions"> & {
  base?: AgentSkillDetail;
};

const blank: Draft = { name: "", title: "", description: "", roles: ["backend", "frontend"], instructions: "" };

function isDirty(draft: Draft) {
  const base = draft.base ?? blank;
  return draft.name !== base.name || draft.title !== base.title || draft.description !== base.description
    || draft.instructions !== base.instructions || draft.roles.length !== base.roles.length
    || draft.roles.some(role => !base.roles.includes(role));
}

function mergeDraft(draft: Draft, latest: AgentSkillDetail): Draft {
  const base = draft.base!;
  const roles = new Set(latest.roles);
  for (const role of base.roles) if (!draft.roles.includes(role)) roles.delete(role);
  for (const role of draft.roles) if (!base.roles.includes(role)) roles.add(role);
  return {
    base: latest, name: latest.name, roles: Array.from(roles),
    title: draft.title === base.title ? latest.title : draft.title,
    description: draft.description === base.description ? latest.description : draft.description,
    instructions: draft.instructions === base.instructions ? latest.instructions : draft.instructions,
  };
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export default function SkillsModal({ onClose }: { onClose: () => void }) {
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selected, setSelected] = useState<AgentSkillDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const detailRequest = useRef(0);
  const listRequest = useRef(0);
  const [inspecting, setInspecting] = useState(false);

  const [draft, setDraft] = useState<Draft | null>(null);
  const [latest, setLatest] = useState<AgentSkillDetail | null>(null);
  const dirty = !!draft && isDirty(draft);
  const instructionBytes = new TextEncoder().encode(draft?.instructions.trim() ?? "").length;
  const canSave = draft && !busy && !latest && draft.title.trim() && draft.description.trim()
    && draft.roles.length > 0 && instructionBytes > 0 && instructionBytes <= 16384;

  const load = useCallback(async () => {
    const request = ++listRequest.current;
    setLoading(true);
    try {
      const data = await listSkills();
      if (request === listRequest.current) {
        setSkills(data);
        setSelected(current => current && data.some(s => s.name === current.name && s.revision === current.revision)
          ? current : null);
      }
    } catch (err) {
      if (request === listRequest.current) setError(message(err));
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => { ++listRequest.current; ++detailRequest.current; };
  }, [load]);

  const canLeave = useCallback(() => !busy && (!dirty || window.confirm("放弃尚未保存的技能修改？")), [busy, dirty]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.isComposing && canLeave()) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [canLeave, onClose]);

  function changeDraft(next: Draft | null) {
    ++detailRequest.current;
    setInspecting(false);
    setError("");
    setNotice("");
    setLatest(null);
    setDraft(next);
  }

  function remember(detail: AgentSkillDetail) {
    setSelected(detail);
    setSkills(items => items.map(item => item.name === detail.name ? detail : item));
  }

  async function inspect(skillName: string) {
    const request = ++detailRequest.current;
    setError("");
    setNotice("");
    setSelected(null);
    setInspecting(true);
    try {
      const data = await getSkillDetail(skillName);
      if (request === detailRequest.current) remember(data);
    } catch (err) {
      if (request === detailRequest.current) setError(message(err));
    } finally {
      if (request === detailRequest.current) setInspecting(false);
    }
  }

  async function compare() {
    if (!draft?.base || busy) return;
    setBusy(true);
    setLatest(null);
    setNotice("");
    setError("");
    try {
      const current = await getSkillDetail(draft.name);
      remember(current);
      if (current.revision === draft.base.revision) {
        setLatest(null);
        setNotice("已核对，编辑时的版本仍是最新版本。");
      } else {
        setLatest(current);
      }
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    if (!draft || !canSave) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload = {
        title: draft.title.trim(), description: draft.description.trim(),
        roles: draft.roles, instructions: draft.instructions.trim(),
      };
      const saved = draft.base
        ? await updateSkill(draft.name, { ...payload, expected_revision: draft.base.revision })
        : await createSkill({ ...payload, name: draft.name.trim().toLowerCase() });
      changeDraft(null);
      setSelected(saved);
      window.dispatchEvent(new Event("madp:skills-changed"));
      setNotice(draft.base ? `自定义技能「${saved.title}」已更新` : `自定义技能「${saved.title}」已创建，新建项目时可直接勾选使用`);
      await load();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(skill: AgentSkill) {
    if (!window.confirm(`确定删除技能「${skill.name}」？后续运行将跳过这项技能。`)) return;
    ++detailRequest.current;
    setInspecting(false);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await deleteSkill(skill.name, skill.revision);
      window.dispatchEvent(new Event("madp:skills-changed"));
      setNotice(`已删除自定义技能 ${skill.name}`);
    } catch (err) {
      setError(message(err));
    } finally {
      if (selected?.name === skill.name) setSelected(null);
      await load();
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget && canLeave()) onClose(); }}>
      <div className="panel modal-card modal-wide" role="dialog" aria-modal="true" aria-label="Agent 技能管理">
        <div className="section-head">
          <h2>Agent 技能管理 ({skills.length})</h2>
          <div className="actions">
            <button type="button" disabled={busy || loading} onClick={() => {
              if (canLeave()) changeDraft(draft ? null : blank);
            }} className="button compact primary">
              {draft ? "返回列表" : "＋ 新建技能"}
            </button>
            <button type="button" disabled={busy} onClick={() => { if (canLeave()) onClose(); }} className="button compact ghost" aria-label="关闭技能管理">✕</button>
          </div>
        </div>

        <div className="form-panel">
          {error && <p role="alert" className="error-note">{error}</p>}
          {notice && <p role="status" className="success-note">{notice}</p>}

          {draft ? (
            <form className="page-stack" onSubmit={handleSave}>
              {draft.base && <div className="actions">
                <button type="button" className="button compact" onClick={compare} disabled={busy}>核对最新版本</button>
                <button type="button" className="button compact" disabled={busy}
                  onClick={() => changeDraft({ ...draft, name: "", base: undefined })}>另存为新技能</button>
              </div>}
              {latest && <div className="project-conflict" role="alert">
                <strong>技能已更新，当前草稿仍保留。</strong>
                <p>最新名称 · {latest.title}</p>
                <p>最新说明 · {latest.description}</p>
                <p>最新角色 · {latest.roles.join("、")}</p>
                <div>最新提示词</div>
                <pre tabIndex={0}>{latest.instructions}</pre>
                <p>合并会保留你修改的字段及角色勾选，其他字段使用最新值。两边都改了提示词时会保留你的整段提示词，请核对后再保存。</p>
                <button type="button" className="button compact" disabled={busy} onClick={() => {
                  changeDraft(mergeDraft(draft, latest));
                  setNotice("已合并到草稿，请核对后保存。");
                }}>合并到草稿</button>
              </div>}
              <div className="modal-grid-2">
                <div>
                  <label htmlFor="sk-name">技能标识（Slug，如 api-envelope）</label>
                  <input id="sk-name" disabled={busy || !!draft.base} maxLength={49} value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value.toLowerCase() })} pattern="[a-z0-9][a-z0-9\-]{1,48}" placeholder="api-envelope" required />
                </div>
                <div>
                  <label htmlFor="sk-title">显示名称</label>
                  <input id="sk-title" disabled={busy} maxLength={80} value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} placeholder="统一 API 响应规范" required />
                </div>
              </div>
              <label htmlFor="sk-desc">简短说明</label>
              <input id="sk-desc" disabled={busy} maxLength={1024} value={draft.description} onChange={e => setDraft({ ...draft, description: e.target.value })} placeholder="要求后端接口返回统一信封结构并附带错误码说明" required />

              <fieldset className="skill-picker" disabled={busy}>
                <legend>注入到哪些 Agent 角色</legend>
                <div className="preset-row">
                  {ROLE_OPTIONS.map(r => (
                    <label key={r.id} className="checkbox-inline">
                      <input type="checkbox" checked={draft.roles.includes(r.id)}
                        onChange={e => setDraft({ ...draft, roles: e.target.checked
                          ? [...draft.roles, r.id] : draft.roles.filter(id => id !== r.id) })} />
                      <span>{r.label}</span>
                    </label>
                  ))}
                </div>
              </fieldset>

              <label htmlFor="sk-body">技能提示词指令（Markdown）</label>
              <textarea
                id="sk-body"
                disabled={busy}
                aria-describedby="sk-size"
                rows={5}
                value={draft.instructions}
                onChange={e => setDraft({ ...draft, instructions: e.target.value })}
                placeholder="1. 所有接口返回 { code, message, data } 结构&#10;2. 异常统一通过全局异常处理器返回可读中文错误..."
                required
              />
              <small id="sk-size" className={instructionBytes > 16384 ? "error-note" : "subtle"}>
                {instructionBytes} / 16384 字节（UTF-8）{instructionBytes > 16384 && "，请缩短指令"}
              </small>
              <div className="actions">
                <button type="submit" disabled={!canSave} className="button primary">
                  {!!draft.base
                    ? (busy ? "保存中..." : "保存技能修改")
                    : (busy ? "创建中..." : "保存自定义技能")}
                </button>
                <button type="button" disabled={busy} onClick={() => { if (canLeave()) changeDraft(null); }} className="button">取消</button>
              </div>
            </form>
          ) : loading ? (
            <p className="empty">正在加载技能目录…</p>
          ) : (
            <div className="skills-split">
              <div className="skills-list">
                {skills.map(s => (
                  <div key={s.name} className="skill-item" data-selected={selected?.name === s.name}>
                    <button type="button" disabled={busy} className="skill-item-btn" onClick={() => inspect(s.name)}>
                      <strong>{s.title}</strong>
                      <small>{s.name} · {s.roles.join(", ")}</small>
                      <span className="subtle">{s.description}</span>
                    </button>
                    <div className="skill-item-meta">
                      <span className="run-chip">{s.builtin === false ? "自定义" : "内置"}</span>
                      {s.builtin === false && (
                        <button type="button" disabled={busy} onClick={() => handleDelete(s)} className="button compact ghost">
                          删除
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
              <div className="skill-preview">
                {selected ? (
                  <>
                    <div className="preview-bar">
                      <strong>{selected.title}</strong>
                      <div className="actions">
                        <span className="subtle mono">{selected.roles.join(" · ")}</span>
                        {selected.builtin === false && (
                          <button type="button" disabled={busy} onClick={() => changeDraft({ ...selected, base: selected })} className="button compact ghost">
                            编辑技能
                          </button>
                        )}
                      </div>
                    </div>
                    <p className="subtle">{selected.description}</p>
                    <pre>{selected.instructions}</pre>
                  </>
                ) : (
                  <p className="empty">{inspecting ? "正在加载技能详情…" : "选择技能查看详细提示词指令"}</p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
