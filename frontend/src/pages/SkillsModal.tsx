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

export default function SkillsModal({ onClose }: { onClose: () => void }) {
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selected, setSelected] = useState<AgentSkillDetail | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const detailRequest = useRef(0);
  const listRequest = useRef(0);
  const [inspecting, setInspecting] = useState(false);

  // 新建/编辑表单状态
  const [editingName, setEditingName] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [roles, setRoles] = useState<string[]>(["backend", "frontend"]);
  const [instructions, setInstructions] = useState("");
  const instructionBytes = new TextEncoder().encode(instructions.trim()).length;

  const load = useCallback(async () => {
    const request = ++listRequest.current;
    setLoading(true);
    try {
      const data = await listSkills();
      if (request === listRequest.current) setSkills(data);
    } catch (err) {
      if (request === listRequest.current) setError(String(err));
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => { ++listRequest.current; ++detailRequest.current; };
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  async function inspect(skillName: string) {
    const request = ++detailRequest.current;
    setError("");
    setSelected(null);
    setInspecting(true);
    try {
      const data = await getSkillDetail(skillName);
      if (request === detailRequest.current) setSelected(data);
    } catch (err) {
      if (request === detailRequest.current) setError(String(err));
    } finally {
      if (request === detailRequest.current) setInspecting(false);
    }
  }

  function startEdit(skill: AgentSkillDetail) {
    setEditingName(skill.name);
    setName(skill.name);
    setTitle(skill.title);
    setDescription(skill.description);
    setRoles([...skill.roles]);
    setInstructions(skill.instructions);
    setError("");
    setNotice("");
    setShowCreate(true);
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload = {
        title: title.trim(),
        description: description.trim(),
        roles,
        instructions: instructions.trim(),
      };
      if (editingName !== null) {
        const updated = await updateSkill(editingName, payload);
        setEditingName(null);
        setName(""); setTitle(""); setDescription(""); setInstructions("");
        setShowCreate(false);
        setSelected(updated);
        window.dispatchEvent(new Event("madp:skills-changed"));
        setNotice(`自定义技能「${updated.title}」已更新`);
        await load();
      } else {
        const created = await createSkill({
          name: name.trim().toLowerCase(),
          ...payload,
        });
        setName(""); setTitle(""); setDescription(""); setInstructions("");
        setShowCreate(false);
        setSelected(created);
        window.dispatchEvent(new Event("madp:skills-changed"));
        setNotice(`自定义技能「${created.title}」已创建，新建项目时可直接勾选使用`);
        await load();
      }
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(skillName: string) {
    if (!window.confirm(`确定删除技能「${skillName}」？后续运行将跳过这项技能。`)) return;
    ++detailRequest.current;
    setInspecting(false);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await deleteSkill(skillName);
      window.dispatchEvent(new Event("madp:skills-changed"));
      if (selected?.name === skillName) setSelected(null);
      setNotice(`已删除自定义技能 ${skillName}`);
      await load();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  function toggleRole(roleId: string) {
    setRoles(prev => prev.includes(roleId) ? prev.filter(r => r !== roleId) : [...prev, roleId]);
  }

  return (
    <div className="modal-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}>
      <div className="panel modal-card modal-wide" role="dialog" aria-modal="true" aria-label="Agent 技能管理">
        <div className="section-head">
          <h2>Agent 技能管理 ({skills.length})</h2>
          <div className="actions">
            <button type="button" disabled={busy || loading} onClick={() => {
              ++detailRequest.current;
              setInspecting(false);
              if (showCreate) {
                setShowCreate(false);
                setEditingName(null);
              } else {
                setEditingName(null);
                setName(""); setTitle(""); setDescription("");
                setRoles(["backend", "frontend"]); setInstructions("");
                setShowCreate(true);
              }
              setError("");
              setNotice("");
            }} className="button compact primary">
              {showCreate ? "返回列表" : "＋ 新建技能"}
            </button>
            <button type="button" disabled={busy} onClick={onClose} className="button compact ghost" aria-label="关闭技能管理">✕</button>
          </div>
        </div>

        <div className="form-panel">
          {error && <p role="alert" className="error-note">{error}</p>}
          {notice && <p role="status" className="success-note">{notice}</p>}

          {showCreate ? (
            <form className="page-stack" onSubmit={handleSave}>
              <div className="modal-grid-2">
                <div>
                  <label htmlFor="sk-name">技能标识（Slug，如 api-envelope）</label>
                  <input id="sk-name" disabled={busy || editingName !== null} maxLength={49} value={name} onChange={e => setName(e.target.value.toLowerCase())} pattern="[a-z0-9][a-z0-9\-]{1,48}" placeholder="api-envelope" required />
                </div>
                <div>
                  <label htmlFor="sk-title">显示名称</label>
                  <input id="sk-title" disabled={busy} maxLength={80} value={title} onChange={e => setTitle(e.target.value)} placeholder="统一 API 响应规范" required />
                </div>
              </div>
              <label htmlFor="sk-desc">简短说明</label>
              <input id="sk-desc" disabled={busy} maxLength={1024} value={description} onChange={e => setDescription(e.target.value)} placeholder="要求后端接口返回统一信封结构并附带错误码说明" required />

              <fieldset className="skill-picker" disabled={busy}>
                <legend>注入到哪些 Agent 角色</legend>
                <div className="preset-row">
                  {ROLE_OPTIONS.map(r => (
                    <label key={r.id} className="checkbox-inline">
                      <input type="checkbox" checked={roles.includes(r.id)} onChange={() => toggleRole(r.id)} />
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
                value={instructions}
                onChange={e => setInstructions(e.target.value)}
                placeholder="1. 所有接口返回 { code, message, data } 结构&#10;2. 异常统一通过全局异常处理器返回可读中文错误..."
                required
              />
              <small id="sk-size" className={instructionBytes > 16384 ? "error-note" : "subtle"}>
                {instructionBytes} / 16384 字节（UTF-8）{instructionBytes > 16384 && "，请缩短指令"}
              </small>
              <div className="actions">
                <button type="submit" disabled={busy || roles.length === 0 || !instructionBytes || instructionBytes > 16384} className="button primary">
                  {editingName !== null
                    ? (busy ? "保存中..." : "保存技能修改")
                    : (busy ? "创建中..." : "保存自定义技能")}
                </button>
                <button type="button" disabled={busy} onClick={() => { setShowCreate(false); setEditingName(null); }} className="button">取消</button>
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
                        <button type="button" disabled={busy} onClick={() => handleDelete(s.name)} className="button compact ghost">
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
                          <button type="button" disabled={busy} onClick={() => startEdit(selected)} className="button compact ghost">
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
