import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useModalDialog } from "../components/useModalDialog";
import {
  listSkills, getSkillDetail, createSkill, updateSkill, deleteSkill,
  type AgentSkill, type AgentSkillDetail,
} from "../api";
import "./SkillsModal.css";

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

function matches(skill: AgentSkill, query: string, role: string) {
  if (role && !skill.roles.includes(role)) return false;
  const text = query.trim().toLowerCase();
  return !text || [skill.title, skill.name, skill.description].some(value => value.toLowerCase().includes(text));
}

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
  const [listError, setListError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const detailRequest = useRef(0);
  const listRequest = useRef(0);
  const [inspecting, setInspecting] = useState<AgentSkill | null>(null);
  const [query, setQuery] = useState("");
  const [role, setRole] = useState("");
  const [composition, setComposition] = useState<string | null>(null);
  const refreshButton = useRef<HTMLButtonElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const details = useRef<HTMLDivElement>(null);
  const returnPosition = useRef<number | null>(null);
  const filtered = useMemo(() => skills.filter(skill => matches(skill, query, role)), [skills, query, role]);
  const preview = selected && filtered.some(skill => skill.name === selected.name) ? selected : null;

  const [draft, setDraft] = useState<Draft | null>(null);
  const [latest, setLatest] = useState<AgentSkillDetail | null>(null);
  const dirty = !!draft && isDirty(draft);
  const instructionBytes = new TextEncoder().encode(draft?.instructions.trim() ?? "").length;
  const canSave = draft && !busy && !latest && draft.title.trim() && draft.description.trim()
    && draft.roles.length > 0 && instructionBytes > 0 && instructionBytes <= 16384;

  const load = useCallback(async () => {
    const request = ++listRequest.current;
    // A detail fetched before this refresh may refer to a deleted or changed revision.
    ++detailRequest.current;
    setInspecting(null);
    setComposition(null);
    setListError("");
    setLoading(true);
    try {
      const data = await listSkills();
      if (request === listRequest.current) {
        setSkills(data);
        setSelected(current => current && data.some(s => s.name === current.name && s.revision === current.revision)
          ? current : null);
      }
    } catch (err) {
      if (request === listRequest.current) setListError(message(err));
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => { ++listRequest.current; ++detailRequest.current; };
  }, [load]);

  const canLeave = useCallback(() => !busy && (!dirty || window.confirm("放弃尚未保存的技能修改？")), [busy, dirty]);

  const dialog = useModalDialog(() => { if (canLeave()) onClose(); });

  function focusRow() {
    const row = list.current?.querySelector<HTMLButtonElement>('[aria-current="true"]')
      ?? search.current ?? refreshButton.current;
    row?.focus({ preventScroll: true });
    row?.scrollIntoView({ block: "nearest" });
  }

  useLayoutEffect(() => {
    // Skip the remaining rows for keyboard users, unless they have already moved on.
    if (preview && list.current?.querySelector('[aria-current="true"]') === document.activeElement) {
      details.current?.focus({ preventScroll: true });
      details.current?.scrollIntoView({ block: "nearest" });
    }
  }, [preview]);

  useLayoutEffect(() => {
    if (draft || busy || loading || returnPosition.current === null) return;
    if (list.current) list.current.scrollTop = returnPosition.current;
    returnPosition.current = null;
    focusRow();
  }, [draft, busy, loading]);

  function filter(nextQuery: string, nextRole: string) {
    // A late detail response must not bring back a row excluded by a new filter.
    if (inspecting && !matches(inspecting, nextQuery, nextRole)) {
      ++detailRequest.current;
      setInspecting(null);
    }
    setQuery(nextQuery);
    setRole(nextRole);
    if (list.current) list.current.scrollTop = 0;
  }

  function clearFilters() {
    setComposition(null);
    filter("", "");
    search.current?.focus();
  }

  function refresh() {
    returnPosition.current = list.current?.scrollTop ?? 0;
    setError("");
    setNotice("");
    void load();
  }

  function changeDraft(next: Draft | null) {
    if (!draft && next) returnPosition.current = list.current?.scrollTop ?? 0;
    ++detailRequest.current;
    setInspecting(null);
    setComposition(null);
    setError("");
    setNotice("");
    setLatest(null);
    setDraft(next);
  }

  function cancelDraft() {
    if (!canLeave()) return;
    changeDraft(null);
    // A second session may have removed or retargeted the skill during editing.
    if (draft?.base || selected) void load();
  }

  function remember(detail: AgentSkillDetail) {
    setSelected(detail);
    setSkills(items => items.some(item => item.name === detail.name)
      ? items.map(item => item.name === detail.name ? detail : item) : [...items, detail]);
  }

  async function inspect(skill: AgentSkill) {
    const request = ++detailRequest.current;
    setError("");
    setNotice("");
    setSelected(null);
    setInspecting(skill);
    try {
      const data = await getSkillDetail(skill.name);
      if (request === detailRequest.current) remember(data);
    } catch (err) {
      if (request === detailRequest.current) setError(message(err));
    } finally {
      if (request === detailRequest.current) setInspecting(null);
    }
  }

  async function compare() {
    if (!draft?.base || busy) return;
    setBusy(true);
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
      // Reflect a confirmed mutation even if the subsequent list request fails.
      remember(saved);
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
    returnPosition.current = list.current?.scrollTop ?? 0;
    ++detailRequest.current;
    setInspecting(null);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await deleteSkill(skill.name, skill.revision);
      setSkills(items => items.filter(item => item.name !== skill.name));
      setSelected(current => current?.name === skill.name ? null : current);
      window.dispatchEvent(new Event("madp:skills-changed"));
      setNotice(`已删除自定义技能 ${skill.name}`);
    } catch (err) {
      setError(message(err));
    } finally {
      await load();
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop skills-backdrop" role="presentation" onClick={e => { if (e.target === e.currentTarget && canLeave()) onClose(); }}>
      <div ref={dialog} tabIndex={-1} className="panel modal-card modal-wide skills-dialog" role="dialog" aria-modal="true" aria-label="Agent 技能管理">
        <div className="section-head">
          <h2>Agent 技能管理 ({skills.length})</h2>
          <div className="actions">
            {!draft && <button ref={refreshButton} type="button" disabled={busy || loading} onClick={refresh} className="button compact">
              {listError ? "重试加载目录" : "刷新目录"}
            </button>}
            <button type="button" disabled={busy || loading} onClick={() => {
              if (draft) cancelDraft();
              else changeDraft(blank);
            }} className="button compact primary">
              {draft ? "返回列表" : "＋ 新建技能"}
            </button>
            <button type="button" disabled={busy} onClick={() => { if (canLeave()) onClose(); }} className="button compact ghost" aria-label="关闭技能管理">✕</button>
          </div>
        </div>

        <div className="form-panel">
          {error && <p role="alert" className="error-note">{error}</p>}
          {!draft && listError && <p role="alert" className="error-note">
            技能目录加载失败。{listError}{skills.length > 0 && " 当前仅显示上次读取和已确认的修改。"}
          </p>}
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
                <button type="button" disabled={busy} onClick={cancelDraft} className="button">取消</button>
              </div>
            </form>
          ) : loading ? (
            <p className="empty" role="status">正在加载技能目录…</p>
          ) : listError && !skills.length ? null : (
            <>
              <div className="skill-filters" role="search" aria-label="筛选技能">
                <input ref={search} type="search" aria-label="搜索技能" aria-controls="skill-list"
                  placeholder="搜索名称、标识或说明" autoComplete="off" spellCheck={false}
                  value={composition ?? query} onCompositionStart={e => setComposition(e.currentTarget.value)}
                  onCompositionEnd={e => { setComposition(null); filter(e.currentTarget.value, role); }}
                  onChange={e => composition !== null ? setComposition(e.target.value) : filter(e.target.value, role)}
                  onKeyDown={e => {
                    if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229 || composition !== null) {
                      e.stopPropagation();
                    } else if (e.key === "Escape" && (query || role)) {
                      e.preventDefault();
                      clearFilters();
                    } else if (e.key === "Enter" || e.key === "ArrowDown") {
                      e.preventDefault();
                      list.current?.querySelector<HTMLButtonElement>(".skill-item-btn")?.focus();
                    }
                  }} />
                <select aria-label="按适用角色筛选" aria-controls="skill-list" value={role}
                  onChange={e => filter(query, e.target.value)}>
                  <option value="">全部角色</option>
                  {ROLE_OPTIONS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
                </select>
                <span aria-live="polite" aria-atomic="true">
                  <span className="skill-scope">{ROLE_OPTIONS.find(option => option.id === role)?.label ?? "全部角色"}，</span>
                  匹配 {filtered.length} / {skills.length} 项
                </span>
                <button type="button" className="button compact" disabled={!query && !role}
                  onClick={clearFilters}>清空筛选</button>
              </div>
              <div className="skills-split">
                <div ref={list} className="skills-list" id="skill-list" aria-label="技能列表" role="region">
                  {!filtered.length && <p className="empty">{skills.length
                    ? "没有匹配的技能。请修改关键词或清空筛选。" : "暂无可用技能"}</p>}
                  {filtered.map(s => (
                    <div key={s.name} className="skill-item" data-selected={preview?.name === s.name}>
                      <button type="button" disabled={busy} className="skill-item-btn"
                        onClick={e => { e.currentTarget.focus({ preventScroll: true }); void inspect(s); }}
                        aria-current={preview?.name === s.name} aria-controls="skill-preview">
                        <strong>{s.title}</strong>
                        <small>{s.name} · {s.roles.join(", ")}</small>
                        <span className="subtle">{s.description}</span>
                      </button>
                      <div className="skill-item-meta">
                        <span className="run-chip">{s.builtin === false ? "自定义" : "内置"}</span>
                        {s.builtin === false && (
                          <button type="button" disabled={busy} aria-label={"删除技能 " + s.name}
                            onClick={() => handleDelete(s)} className="button compact ghost">
                            删除
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
                <div ref={details} tabIndex={preview ? 0 : -1} className="skill-preview" id="skill-preview"
                  role="region" aria-label="技能详情" aria-busy={!!inspecting}>
                  {preview ? (
                    <>
                      <div className="preview-bar">
                        <strong>{preview.title}</strong>
                        <div className="actions">
                          <span className="subtle mono">{preview.roles.join(" · ")}</span>
                          {preview.builtin === false && (
                            <button type="button" disabled={busy} onClick={() => changeDraft({ ...preview, base: preview })} className="button compact ghost">
                              编辑技能
                            </button>
                          )}
                          <button type="button" className="button compact ghost" onClick={focusRow}>返回技能列表</button>
                        </div>
                      </div>
                      <p className="subtle">{preview.description}</p>
                      <pre tabIndex={0}>{preview.instructions}</pre>
                    </>
                  ) : (
                    <p className="empty">{inspecting ? "正在加载技能详情…" : selected
                      ? "当前技能不在筛选结果中。清空筛选可重新查看。" : "选择技能查看详细提示词指令"}</p>
                  )}
                </div>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
