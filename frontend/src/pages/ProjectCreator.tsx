import { useEffect, useRef, useState } from "react";
import { createProject, listSkills, type AgentSkill } from "../api";
import Icon from "../components/Icon";
import fulfillment from "../templates/fulfillment.json";
import "./ProjectCreator.css";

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
  if (end === field.value.length) field.scrollTop = field.scrollHeight;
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

const PRESETS = [
  { ...fulfillment, icon: "box", requirement: fulfillment.requirement.join("\n") },
  {
    label: "多仓调拨", icon: "refresh", summary: "跨仓预留、收货与撤销，防止重复记账",
    name: "多仓调拨",
    requirement: [
      "为仓管员开发适配手机的中文多仓调拨应用。按仓库和 SKU 入库，显示现存量、预留量和可用量（现存减预留），按时间倒序查询业务流水。",
      "发起调拨只预留来源仓的可用库存，不足时拒绝调拨。收货时扣减来源仓现存和预留，增加目标仓现存。撤销只释放预留。收货与撤销互斥，重复执行同一操作不重复记账。",
      "入库和调拨分别使用唯一业务单号，允许跨业务重号。同单同内容重试幂等，返回当前状态；同单不同内容报冲突。仓库、SKU、单号由 1 至 16 位大写字母或数字组成，来源仓与目标仓不能相同。数量为 1 至 1000 的正整数，拒绝布尔值、字符串和小数。",
      "使用 SQLite 事务保证持久化并防止并发超卖。失败时库存、单据和流水都保持不变。自动化验收时，甲仓入库 10 件，同时向乙仓调拨两笔各 7 件，只能成功一笔，甲仓可用 3 件。收货后甲仓剩 3 件，乙仓有 7 件。另测撤销、重复提交、非法输入与重启恢复。",
    ].join("\n"),
  },
  {
    label: "活动预约与候补", icon: "layers", summary: "限额报名、排队递补与并发抢位",
    name: "活动预约与候补",
    requirement: [
      "为活动组织者开发一个适配手机的中文预约单页，按场次设置名额，展示已确认、候补中和已取消的名单。",
      "同一人不能在同一场次重复报名。满员后按报名顺序候补，已确认的人取消时自动递补最早仍在候补的人。允许取消后重新报名。",
      "使用 SQLite 保存数据，在事务中处理并发报名和取消，防止超订或重复递补。",
      "验收时开设限额 1 人的场次。甲、乙、丙依次报名，甲取消后乙转为已确认，丙仍在候补。用自动化测试覆盖这一流程、并发抢位和重启恢复。",
    ].join("\n"),
  },
  {
    label: "个人词汇练习", icon: "book", summary: "词库管理、复习计划与学习统计",
    name: "每日词汇复习助手",
    requirement: "构建一个个人英语词汇每日复习 Web 应用，支持词库管理、按遗忘曲线推送今日单词、掌握度标记与学习进度统计。",
  },
  {
    label: "班费收支管理", icon: "wallet", summary: "成员管理、收支记录与月度报表",
    name: "班级财务记账系统",
    requirement: "开发一个班费收支管理系统，支持成员列表、收入/支出流水录入、分类筛选、余额汇总与月度报表。",
  },
  {
    label: "极简待办看板", icon: "board", summary: "任务分栏、优先级与到期提醒",
    name: "轻量任务看板",
    requirement: "实现一个个人任务看板应用，支持待办/进行中/已完成三列状态切换、优先级标签、截止日期提醒与关键词搜索。",
  },
  {
    label: "库存台账", icon: "box", summary: "出入库、低库存提醒与防超卖",
    name: "小仓库 · 库存台账",
    requirement: "开发一个中文库存台账。按唯一 SKU 登记商品、名称和库存下限，初始库存为零。支持入库、领用、按时间倒序查看每件商品的流水和结余，库存小于或等于下限时显示补货提醒。并发领用不能超卖，失败时库存和流水都保持不变。使用 SQLite 保存数据，重启后可继续使用。提供手机可用的网页和覆盖库存边界、事务回滚的自动化测试。",
  },
] as const;

type Preset = typeof PRESETS[number];

function TemplatePicker({ current, preferred, disabled, onApply }: {
  current?: Preset; preferred?: Preset; disabled: boolean; onApply: (preset: Preset) => boolean;
}) {
  const [preview, setPreview] = useState<Preset | null>(null);
  const toggle = useRef<HTMLButtonElement>(null);

  return (
    <div className="template-picker" onKeyDown={event => {
      if (preview && event.key === "Escape") {
        setPreview(null);
        toggle.current?.focus();
      }
    }}>
      <h2>新建项目</h2>
      <button ref={toggle} type="button" disabled={disabled} className="button compact ghost"
        aria-expanded={!!preview} aria-controls="template-preview"
        onClick={() => setPreview(preview ? null : current ?? preferred ?? PRESETS[0])}>
        <Icon name={preview ? "close" : "book"} size={15} />{preview ? "退出预览" : "预览模板"}
      </button>
      <div className="preset-row" role="group" aria-label={preview ? "选择预览模板" : "快速模板"}>
        {PRESETS.map(preset => (
          <button key={preset.label} type="button" title={preset.summary}
            aria-current={!preview && preset === current ? "true" : undefined}
            aria-pressed={preview ? preview === preset : undefined}
            disabled={disabled} className="preset-chip"
            onClick={() => preview ? setPreview(preset) : onApply(preset)}>
            <Icon name={preset.icon} size={15} />{preset.label}
          </button>
        ))}
      </div>
      <section id="template-preview" aria-label="模板预览" hidden={!preview}>
        {preview && <>
          <h3 aria-live="polite">{preview.name}</h3>
          <div key={preview.label} className="template-body" tabIndex={0} aria-label="需求全文" role="region">
            {preview.requirement.split("\n").map(line => <p key={line}>{line}</p>)}
          </div>
          <div className="actions">
            <button type="button" className="button compact" disabled={disabled}
              onClick={() => { if (onApply(preview)) setPreview(null); }}>使用此模板</button>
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

export default function ProjectCreator({ onOpen, supportsSkills, empty, onDirtyChange }: {
  onOpen: (id: string) => void; supportsSkills: boolean; empty: boolean; onDirtyChange: (dirty: boolean) => void;
}) {
  const [initialDraft] = useState(readDraft);
  const [lastApplied, setLastApplied] = useState<Preset>();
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
  const skillIds = skills.filter(s => selectedSkillIds === null || selectedSkillIds.includes(s.name)).map(s => s.name);
  const hasDraft = !!(name || req || selectedSkillIds !== null);
  const hasRequirement = !!req.trim();
  const missing = !name.trim() ? "请填写项目名称" : !hasRequirement ? "请填写软件需求" : "";
  const mounted = useRef(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const requirement = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (hasDraft) {
      const { saved, message } = saveDraft({ name, requirement: req, skillIds: selectedSkillIds });
      setDraftMessage(message);
      onDirtyChange(!saved);
    } else {
      discardDraft();
      setDraftMessage("");
      onDirtyChange(false);
    }
  }, [hasDraft, name, req, selectedSkillIds, onDirtyChange]);

  function clearDraft() {
    discardDraft();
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
    setLastApplied(preset);
    setName(preset.name);
    setReq(preset.requirement);
    setError("");
    if (showCreate) requestAnimationFrame(() => {
      const field = requirement.current;
      if (!field) return;
      field.setSelectionRange(0, 0);
      field.scrollTop = 0;
      field.focus();
    });
    return true;
  }

  function checkRequirement(match: RegExpExecArray | null, suggestion: string) {
    const prefix = req.endsWith("\n") ? req : req + "\n";
    const start = match ? match.index : prefix.length;
    const length = match ? match[0].length : suggestion.length;
    if (!match) setReq(prefix + suggestion);
    // Select only after React has committed the appended text.
    requestAnimationFrame(() => {
      const field = requirement.current;
      if (field) revealSelection(field, start, start + length);
    });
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
    if (loading || skillsLoading || missing) return;
    setLoading(true);
    setError("");
    try {
      const p = await createProject({
        name, requirement: req,
        ...(skillIds.length ? { config: { skill_ids: skillIds } } : {}),
      });
      // A late response must not redirect a different project or erase a newer draft.
      if (!mounted.current) return;
      clearDraft();
      setShowCreate(false);
      onOpen(p.id);
    } catch (err) {
      if (mounted.current) setError(String(err));
    } finally {
      if (mounted.current) setLoading(false);
    }
  };

  return (
    <>
      <div className="directory-heading">
        <h1>项目列表</h1>
        <button ref={toggle} type="button" aria-expanded={showCreate} disabled={loading}
          onClick={() => setShowCreate(open => !open)} className="button primary">
          <Icon name={showCreate ? "close" : "plus"} />
          {showCreate ? "收起表单" : hasDraft ? "继续编辑草稿" : "新建项目"}
        </button>
      </div>
      {empty && !showCreate && <section className="first-project" aria-label="从模板开始">
        <h2>{hasDraft ? "继续编辑草稿，或选择模板" : "从模板开始"}</h2>
        <p>选择模板后可以修改需求。创建项目后，由你决定何时启动 Agent。</p>
        <div className="template-grid">
          {PRESETS.map(preset => <button type="button" key={preset.label} onClick={() => applyPreset(preset)}
            className={preset.label === fulfillment.label ? "featured-preset" : undefined}>
            <Icon name={preset.icon} size={24} />
            <strong>{preset.label}</strong>
            <span>{preset.summary}</span>
            {preset.label === fulfillment.label && <span aria-hidden="true" className="preset-flow">
              {["入库", "预留", "发货", "退货"].map((label, i) =>
                <span key={label}><b>0{i + 1}</b>{label}</span>)}
            </span>}
            <Icon name="arrow" />
          </button>)}
        </div>
      </section>}
      {showCreate && (
        <form className="panel form-panel create-form" aria-label="新建项目" onSubmit={event => { event.preventDefault(); void handleCreate(); }}>
          <TemplatePicker current={currentPreset} preferred={lastApplied} disabled={loading} onApply={applyPreset} />
          <div className="creator-editor">
            <div className="creator-fields">
              <div>
                <label htmlFor="project-name">项目名称</label>
                <small>{name.length} / 255</small>
              </div>
              <input disabled={loading} id="project-name" maxLength={255} value={name} onChange={e => setName(e.target.value)}
                placeholder="项目名称" required autoFocus />
              <div className="requirement-label">
                <label htmlFor="project-requirement">软件需求</label>
                {hasRequirement && <small>{Array.from(req).length.toLocaleString("zh-CN")} 字符</small>}
              </div>
              <textarea ref={requirement} disabled={loading} id="project-requirement" value={req}
                onChange={e => setReq(e.target.value)} placeholder="描述你的软件需求..." rows={4} required />
              {hasDraft && <div className="project-draft">
                <span role="status">{draftMessage}</span>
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
            </section>
          </div>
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
          {error && <p role="alert" className="error-note">{error}</p>}
          <div className="actions creator-actions">
            <button type="submit" disabled={loading || skillsLoading || !!missing} className="button primary">{loading ? "创建中..." : "创建项目"}</button>
            <button type="button" disabled={loading} onClick={() => { setShowCreate(false); toggle.current?.focus(); }} className="button">收起</button>
            <small>{missing || "创建后可继续编辑，手动启动 Agent。"}</small>
          </div>
        </form>
      )}
    </>
  );
}
