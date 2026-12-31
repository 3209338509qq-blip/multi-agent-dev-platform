import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createProject, errorMessage, listSkills, newSubmissionKey, type AgentSkill } from "../api";
import Icon from "../components/Icon";
import { PRESETS, type Preset } from "../templates/presets";
import type { ReusableBrief } from "../useHashRoute";
import BriefImport, { type BriefSource } from "./BriefImport";
import { EndpointIndex, useEndpoints } from "./EndpointIndex";
import ScenarioPreview from "./ScenarioPreview";
import TemplateGallery, { matchingTemplates, TemplateSearch } from "./TemplateGallery";
import "./ProjectCreator.css";

type Submission = { key: string; skills: string[] };
type Draft = { name: string; requirement: string; skillIds: string[] | null; submission?: Submission };
const DRAFT_KEY = "madp:project-draft:v1";

// The textarea selection API counts every line break as one LF, including
// in Windows briefs loaded from a project or an older saved draft.
function editorText(text: string) {
  return text.replace(/\r\n?/g, "\n");
}

function readDraft(): Draft | null {
  try {
    const data = JSON.parse(sessionStorage.getItem(DRAFT_KEY) ?? "null");
    if (!data || typeof data.name !== "string" || data.name.length > 255 ||
        typeof data.requirement !== "string" || (data.skillIds !== null &&
          (!Array.isArray(data.skillIds) || data.skillIds.some((id: unknown) => typeof id !== "string")))) {
      return null;
    }
    const { submission } = data;
    const valid = typeof submission?.key === "string" && /^[0-9a-f]{32}$/.test(submission.key) &&
      Array.isArray(submission.skills) && submission.skills.every((id: unknown) => typeof id === "string");
    return { name: data.name, requirement: editorText(data.requirement), skillIds: data.skillIds,
      submission: valid ? submission : undefined };
  } catch {
    return null;
  }
}

function discardDraft() {
  try { sessionStorage.removeItem(DRAFT_KEY); } catch { /* Browser storage may be disabled. */ }
}

function saveDraft(draft: Draft) {
  const text = draft.name + "\n" + draft.requirement;
  if (/(?:sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{12,}|bearer\s+\S+|(?:password|token|api[_-]?key|密码|密钥)["']?\s*[:=：]\s*\S|-----BEGIN .*PRIVATE KEY-----/i.test(text)) {
    discardDraft();
    return { saved: false, message: "疑似包含凭据，未保存草稿。请勿在需求中填写密钥。" };
  }
  try {
    sessionStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    return { saved: true, message: "草稿已暂存于本标签页" };
  } catch {
    discardDraft();
    return { saved: false, message: "浏览器无法暂存草稿，仍可创建项目" };
  }
}

function revealSelection(field: HTMLTextAreaElement, start: number, end: number) {
  field.focus({ preventScroll: true });
  field.setSelectionRange(start, end);
  // WebKit can leave a selected range outside the textarea's own scrollport.
  // Measure the wrapped prefix with the same font, padding and available width.
  if (end === 0) field.scrollTop = 0;
  else if (end === field.value.length) field.scrollTop = field.scrollHeight;
  else if (field.scrollHeight > field.clientHeight && field.parentElement) {
    const measure = field.cloneNode(false) as HTMLTextAreaElement;
    measure.removeAttribute("id");
    measure.removeAttribute("required");
    measure.style.cssText = "position:fixed;visibility:hidden;inset:0 auto auto 0;height:0;min-height:0;border:0;overflow:hidden";
    measure.style.width = field.clientWidth + "px";
    measure.value = field.value.slice(0, end);
    field.parentElement.append(measure);
    const position = measure.scrollHeight;
    measure.remove();
    field.scrollTop = position - field.clientHeight / 2;
  }
  field.scrollIntoView({ block: "nearest" });
}

function TemplatePicker({ current, preferred, initial, initialQuery, onReturn, disabled, onApply }: {
  initial?: Preset;
  initialQuery: string; onReturn?: (query: string) => void;
  current?: Preset; preferred?: Preset; disabled: boolean; onApply: (preset: Preset) => boolean;
}) {
  const [selected, setSelected] = useState<Preset | null>(initial ?? null);
  const [query, setQuery] = useState(initial ? initialQuery : "");
  const matches = matchingTemplates(query);
  const preview = selected && (matches.includes(selected) ? selected : matches[0]);
  function closePreview() {
    setSelected(null);
    setQuery("");
  }
  const heading = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => {
    if (initial) heading.current?.focus();
  }, [initial]);
  const toggle = useRef<HTMLButtonElement>(null);

  return (
    <div className="template-picker" onKeyDown={event => {
      if (selected && event.key === "Escape" && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
        closePreview();
        toggle.current?.focus();
      }
    }}>
      <h2>新建项目</h2>
      <button ref={toggle} type="button" disabled={disabled} className="button compact ghost"
        aria-expanded={!!selected} aria-controls="template-preview"
        onClick={() => selected ? closePreview() : setSelected(current ?? preferred ?? PRESETS[0])}>
        <Icon name={selected ? "close" : "book"} size={15} />{selected ? "退出预览" : "预览模板"}
      </button>
      {selected && <div className="picker-search">
        <TemplateSearch query={query} onChange={setQuery} disabled={disabled} onEnter={() => {
          if (!matches.length) return;
          setSelected(matches[0]);
          heading.current?.focus();
        }} />
        <span role="status">{query.trim() && matches.length > 0 && `匹配 ${matches.length} 个，按回车预览第一个。`}</span>
      </div>}
      <div className="preset-row" role="group" aria-label={selected ? "选择预览模板" : "快速模板"}>
        {matches.map(preset => (
          <button key={preset.label} type="button" title={preset.summary}
            aria-current={!preview && preset === current ? "true" : undefined}
            aria-pressed={preview ? preview === preset : undefined}
            disabled={disabled} className="preset-chip"
            onClick={() => selected ? setSelected(preset) : onApply(preset)}>
            <Icon name={preset.icon} size={15} />{preset.label}
          </button>
        ))}
      </div>
      <section id="template-preview" aria-label="模板预览" hidden={!selected}>
        {initial && selected && onReturn &&
          <button type="button" disabled={disabled} className="button compact ghost back-gallery"
            onClick={() => onReturn(query)}>← 返回模板库</button>}
        {selected && !preview && <span role="status">没有匹配的模板。试试删除一个关键词，或清空搜索。</span>}
        {preview && <>
          <h3 ref={heading} tabIndex={-1} aria-live="polite">{preview.name}</h3>
          <div key={preview.label} className={"flow" in preview ? "scenario-columns" : undefined}>
            {"flow" in preview && <ScenarioPreview preset={preview} />}
            <div className="template-body" tabIndex={0} aria-label="需求全文" role="region">
              {preview.requirement.split("\n").map(line => <p key={line}>{line}</p>)}
            </div>
          </div>
          <div className="actions">
            <button type="button" className="button compact" disabled={disabled}
              onClick={() => { if (onApply(preview)) closePreview(); }}>使用此模板</button>
            <small>使用后才会填入项目名称和需求。</small>
          </div>
        </>}
      </section>
    </div>
  );
}

const REQUIREMENT_CHECKS = [
  { label: "手机适配", pattern: /手机|移动端|窄屏|响应式|mobile|responsive/i, text: "支持手机操作，窄屏下页面不横向滚动。" },
  { label: "数据保存", pattern: /保存数据|存储|持久化|数据库|SQLite|重启/i, text: "保存数据，重启后可以继续使用。" },
  { label: "验收测试", pattern: /验收|测试|pytest|playwright/i, text: "提供覆盖核心流程和异常情况的自动化测试。" },
];

export default function ProjectCreator({ onOpen, supportsSkills, empty, onDirtyChange, brief, collapsed, onCollapse, returning }: {
  brief?: ReusableBrief;
  collapsed: boolean; onCollapse: (collapsed: boolean) => void; returning: boolean;
  onOpen: (id: string) => void; supportsSkills: boolean; empty: boolean; onDirtyChange: (dirty: boolean) => void;
}) {
  const [initialDraft] = useState(readDraft);
  const [previewEntry, setPreviewEntry] = useState<Preset>();
  const [lastApplied, setLastApplied] = useState<Preset>();
  const [showCreate, setShowCreate] = useState((!!initialDraft && !collapsed) || !!brief);
  const [galleryQuery, setGalleryQuery] = useState("");
  const [backToGallery, setBackToGallery] = useState(false);
  const [source, setSource] = useState<BriefSource | undefined>(brief);
  // A pending import can contain private text. Keep it in this one-step
  // undo state only, separate from the serialised project draft.
  const [previous, setPrevious] = useState<{
    name: string; requirement: string; template?: boolean; source?: BriefSource;
  }>();
  const [name, setName] = useState(initialDraft?.name ?? "");
  const [req, setReq] = useState(initialDraft?.requirement ?? "");
  // Keep one unconfirmed request in memory across reversible edits. Only
  // attach its key and frozen skills to the matching draft in sessionStorage.
  const [sent, setSent] = useState(initialDraft?.submission ? initialDraft : undefined);
  const retry = sent?.name === name && sent.requirement === req ? sent.submission : undefined;
  const [draftMessage, setDraftMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [skills, setSkills] = useState<AgentSkill[]>([]);
  const [selectedSkillIds, setSelectedSkillIds] = useState<string[] | null>(supportsSkills ? initialDraft?.skillIds ?? null : null);
  const [skillsLoading, setSkillsLoading] = useState(supportsSkills);
  const [skillError, setSkillError] = useState(false);
  const skillIds = skills.filter(s => selectedSkillIds === null || selectedSkillIds.includes(s.name)).map(s => s.name);
  const hasDraft = !!(name || req || selectedSkillIds !== null);
  const hasRequirement = !!req.trim();
  const endpoints = useEndpoints(req);
  const missing = !name.trim() ? "请填写项目名称" : !hasRequirement ? "请填写软件需求" : "";
  const mounted = useRef(false);
  const submitting = useRef(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const pick = useRef<HTMLButtonElement>(null);
  const requirement = useRef<HTMLTextAreaElement>(null);
  const [selection, setSelection] = useState<{ start: number; end: number }>();

  useLayoutEffect(() => {
    onCollapse(hasDraft && !showCreate);
  }, [hasDraft, showCreate, onCollapse]);

  // Apply the selection in the same commit as the text. A queued animation
  // frame can otherwise overwrite a later click or keyboard selection.
  useLayoutEffect(() => {
    if (selection && requirement.current) revealSelection(requirement.current, selection.start, selection.end);
  }, [selection]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!retry) setError("");
    if (hasDraft) {
      const { saved, message } = saveDraft({ name, requirement: req, skillIds: selectedSkillIds, submission: retry });
      setDraftMessage(message);
      onDirtyChange(!saved);
    } else {
      discardDraft();
      setDraftMessage("");
      onDirtyChange(false);
    }
  }, [hasDraft, name, req, selectedSkillIds, retry, onDirtyChange]);

  function clearDraft() {
    discardDraft();
    setSent(undefined);
    setSource(undefined);
    setPrevious(undefined);
    setLastApplied(undefined);
    onDirtyChange(false);
    setName("");
    setReq("");
    setSelectedSkillIds(null);
    setError("");
  }

  const currentPreset = PRESETS.find(item => item.name === name && item.requirement === req);

  function applyPreset(preset: Preset) {
    if (!currentPreset && (name || req) &&
        !window.confirm("使用模板会替换当前项目名称和需求，保留已选技能。继续吗？")) return false;
    setShowCreate(true);
    setSource(undefined);
    if (source || currentPreset !== preset) {
      setPrevious({ name, requirement: req, template: true, source });
    }
    setLastApplied(preset);
    setName(preset.name);
    setReq(preset.requirement);
    setError("");
    if (showCreate) setSelection({ start: 0, end: 0 });
    return true;
  }

  function applyImport(title: string, text: string, append: boolean) {
    setPrevious({ name, requirement: req });
    setLastApplied(undefined);
    if (!name.trim()) setName(title);
    const before = append ? req + (req.endsWith("\n") ? "" : "\n") : "";
    setReq(before + editorText(text));
    setSource(undefined);
    setError("");
    setSelection({ start: before.length, end: before.length });
  }

  function checkRequirement(match: RegExpExecArray | null, suggestion: string) {
    const prefix = req.endsWith("\n") ? req : req + "\n";
    const start = match ? match.index : prefix.length;
    const length = match ? match[0].length : suggestion.length;
    if (!match) {
      setPrevious(undefined);
      setReq(prefix + suggestion);
    }
    setSelection({ start, end: start + length });
  }

  useEffect(() => {
    if (!supportsSkills || !showCreate) return;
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
  }, [supportsSkills, showCreate]);

  const handleCreate = async () => {
    if (submitting.current || loading || skillsLoading || missing || source) return;
    submitting.current = true;
    setLoading(true);
    setError("");
    try {
      // Bind the key to the exact skills sent, even if the catalog changes on reload.
      const submission = retry ?? { key: newSubmissionKey(), skills: skillIds };
      const draft = { name, requirement: req, skillIds: selectedSkillIds, submission };
      setSent(draft);
      // Persist before sending so an immediate reload can recover the same request.
      saveDraft(draft);
      const p = await createProject({
        name, requirement: req,
        ...(submission.skills.length ? { config: { skill_ids: submission.skills } } : {}),
      }, submission.key);
      // A late response must not redirect a different project or erase a newer draft.
      if (!mounted.current) return;
      clearDraft();
      setShowCreate(false);
      onOpen(p.id);
    } catch (err) {
      if (mounted.current) setError(errorMessage(err));
    } finally {
      submitting.current = false;
      if (mounted.current) setLoading(false);
    }
  };

  return (
    <>
      <div className={empty && !showCreate ? "directory-heading first-intro" : "directory-heading"}>
        {empty && !showCreate ? <div>
          <span className="intro-label"><Icon name="layers" size={15} />研发工作台</span>
          <h1 aria-label="项目列表">{hasDraft ? "继续你的项目草稿" : "从一份需求开始"}</h1>
          <p>写下需求或导入文档，核对后启动 Agent，跟踪开发、测试与交付。</p>
        </div> : <h1>项目列表</h1>}
        <button ref={toggle} type="button" aria-expanded={showCreate} disabled={loading}
          onClick={() => { setBackToGallery(false); setPreviewEntry(undefined); setShowCreate(open => !open); }} className="button primary">
          <Icon name={showCreate ? "close" : "plus"} />
          {showCreate ? "收起表单" : hasDraft ? "继续编辑草稿" : "新建项目"}
        </button>
      </div>
      {empty && !showCreate && <TemplateGallery hasDraft={hasDraft} query={galleryQuery}
        setQuery={setGalleryQuery} returning={backToGallery}
        onApply={preset => { setPreviewEntry(undefined); applyPreset(preset); }}
        onPreview={preset => { setPreviewEntry(preset); setShowCreate(true); }} />}
      {showCreate && (
        <form className="panel form-panel create-form" aria-label="新建项目" onSubmit={event => { event.preventDefault(); void handleCreate(); }}>
          <TemplatePicker initial={previewEntry} initialQuery={galleryQuery} current={currentPreset}
            preferred={lastApplied} disabled={loading} onApply={applyPreset}
            onReturn={!empty ? undefined : query => {
              setGalleryQuery(query);
              setBackToGallery(true);
              setPreviewEntry(undefined);
              setShowCreate(false);
            }} />
          <div className="creator-editor">
            <div className="creator-fields">
              <div>
                <label htmlFor="project-name">项目名称</label>
                <small>{name.length} / 255</small>
              </div>
              <input disabled={loading} id="project-name" maxLength={255} value={name}
                onChange={e => { setPrevious(undefined); setName(e.target.value); }}
                placeholder="项目名称" required autoFocus={!source && !previewEntry && !returning} />
              <div className="requirement-label">
                <label htmlFor="project-requirement">软件需求</label>
                <input hidden type="file" ref={file} aria-label="选择需求文件" accept=".md,.markdown,.txt" disabled={loading}
                  onChange={e => {
                    const item = e.target.files?.[0];
                    e.target.value = "";
                    if (item) setSource(item);
                  }} />
                <button ref={pick} type="button" className="button compact ghost" disabled={loading}
                  onClick={() => file.current?.click()} title="在本机预览 Markdown 或 TXT 文档">导入文档</button>
                {hasRequirement && <small>{Array.from(req).length.toLocaleString("zh-CN")} 字符</small>}
              </div>
              {source && <BriefImport source={source} hasName={!!name.trim()} hasText={hasRequirement}
                onApply={applyImport} onDismiss={() => { setSource(undefined); pick.current?.focus(); }} />}
              <textarea ref={requirement} disabled={loading} id="project-requirement" value={req}
                onChange={e => { setPrevious(undefined); setReq(e.target.value); }} placeholder="描述你的软件需求..." rows={4} required />
              {hasDraft && <div className="project-draft">
                <span role="status">{draftMessage}</span>
                {previous && !source && <button className="button compact" type="button" disabled={loading} onClick={() => {
                  setLastApplied(undefined);
                  setName(previous.name);
                  setReq(previous.requirement);
                  setSource(previous.source);
                  setPrevious(undefined);
                  if (!previous.source) requirement.current?.focus();
                }}>{previous.template ? "撤销套用" : "撤销导入"}</button>}
                <button className="button compact ghost" type="button" disabled={loading}
                  onClick={() => { if (window.confirm("清除当前项目草稿与技能选择？")) clearDraft(); }}>清除草稿</button>
              </div>}
            </div>
            <section className="requirement-guide" aria-label="需求检查">
              <h3>需求检查</h3>
              <p>{hasRequirement ? "按关键词定位原文，也可按需追加建议。" : "先写明谁会使用、要完成什么，再检查细节。"}</p>
              {REQUIREMENT_CHECKS.map(({ label, pattern, text }) => {
                const match = pattern.exec(req);
                const action = match ? "定位" : "补充";
                return (
                  <button key={label} type="button" disabled={loading || !hasRequirement} aria-label={action + label}
                    aria-describedby={"guide-" + label} onClick={() => checkRequirement(match, text)}>
                    <strong>{label}</strong>
                    <span><Icon name={match ? "search" : "plus"} size={14} />{action}</span>
                    <small id={"guide-" + label}>{match ? "已提到「" + match[0] + "」" : text}</small>
                  </button>
                );
              })}
              {endpoints.length > 0 && <details className="guide-index" open={!!currentPreset}>
                <summary>接口定位 · {endpoints.length}</summary>
                <EndpointIndex endpoints={endpoints} disabled={loading} onLocate={({ start, source }) =>
                  setSelection({ start, end: start + source.length })} />
              </details>}
            </section>
          </div>
          {supportsSkills && (skills.length > 0 || skillError || skillsLoading) && (
            <fieldset className="skill-picker" disabled={loading || skillsLoading}>
              <legend>Agent 技能</legend>
              {skillsLoading ? <p className="subtle" role="status">正在读取技能…</p> : skillError && (
                <div className="actions">
                  <p className="subtle" role="status">
                    {retry ? "技能目录不可用，可按上次提交重试。" : "技能目录不可用，直接创建将不启用技能。"}
                  </p>
                  <button type="button" className="button compact" onClick={() => window.dispatchEvent(new Event("madp:skills-changed"))}>重试加载技能</button>
                </div>
              )}
              {skills.map(skill => (
                <label key={skill.name} htmlFor={"skill-" + skill.name}>
                  <input
                    type="checkbox" id={"skill-" + skill.name}
                    checked={skillIds.includes(skill.name)}
                    onChange={event => {
                      setSent(undefined);
                      setSelectedSkillIds(event.target.checked ? [...skillIds, skill.name] : skillIds.filter(id => id !== skill.name));
                    }}
                  />
                  <span><strong>{skill.title}</strong><small>{skill.description}</small></span>
                </label>
              ))}
            </fieldset>
          )}
          {error && <p role="alert" className="error-note">{error}</p>}
          {retry && !loading && <div className="actions">
            <p className="subtle" role="status">
              上次创建尚未确认。重试将沿用上次提交的 {retry.skills.length} 项技能，已创建的项目会直接打开。提交不同的名称或需求、重新选择技能会新建项目。
            </p>
            <button type="button" className="button compact" onClick={() => {
              if (window.confirm("上次提交可能已创建项目，请先核对项目列表。保留草稿并按当前技能重新提交，可能产生重复项目。继续吗？")) {
                setError("");
                setSent(undefined);
              }
            }}>改为新提交</button>
          </div>}
          <div className="actions creator-actions">
            <button type="submit" disabled={loading || skillsLoading || !!missing || !!source} className="button primary">{loading ? "创建中..." : "创建项目"}</button>
            <button type="button" disabled={loading} onClick={() => { setShowCreate(false); toggle.current?.focus(); }} className="button">收起</button>
            <small>{source ? "请先填入需求或取消导入。" : missing || "创建后可继续编辑，手动启动 Agent。"}</small>
          </div>
        </form>
      )}
    </>
  );
}
