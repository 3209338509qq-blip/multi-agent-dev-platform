import { useEffect, useRef, useState } from "react";
import { createProject, listSkills, type AgentSkill } from "../api";
import Icon from "../components/Icon";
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

const PRESETS = [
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

const REQUIREMENT_CHECKS = [
  { label: "手机适配", pattern: /手机|移动端|窄屏|响应式|mobile|responsive/i, text: "支持手机操作，窄屏下页面不横向滚动。" },
  { label: "数据保存", pattern: /保存数据|存储|持久化|数据库|SQLite|重启/i, text: "保存数据，重启后可以继续使用。" },
  { label: "验收测试", pattern: /验收|测试|pytest|playwright/i, text: "提供覆盖核心流程和异常情况的自动化测试。" },
];

export default function ProjectCreator({ onOpen, supportsSkills, empty, onDirtyChange }: {
  onOpen: (id: string) => void; supportsSkills: boolean; empty: boolean; onDirtyChange: (dirty: boolean) => void;
}) {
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
    onDirtyChange(false);
    setName("");
    setReq("");
    setSelectedSkillIds(null);
    setError("");
  }

  const currentPreset = PRESETS.find(item => item.name === name && item.requirement === req);

  function applyPreset(preset: typeof PRESETS[number]) {
    if (!currentPreset && (name || req) &&
        !window.confirm("使用模板会替换当前项目名称和需求，保留已选技能。继续吗？")) return;
    setShowCreate(true);
    setName(preset.name);
    setReq(preset.requirement);
    setError("");
  }

  function checkRequirement(match: RegExpExecArray | null, suggestion: string) {
    const prefix = req.endsWith("\n") ? req : req + "\n";
    const start = match ? match.index : prefix.length;
    const length = match ? match[0].length : suggestion.length;
    if (!match) setReq(prefix + suggestion);
    // Select only after React has committed the appended text.
    requestAnimationFrame(() => {
      const field = requirement.current;
      if (!field) return;
      // Focusing a caret scrolls it into view. A selection alone can stay offscreen.
      field.setSelectionRange(start + length, start + length);
      field.focus();
      field.setSelectionRange(start, start + length);
      field.scrollIntoView({ block: "nearest" });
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
          {PRESETS.map(preset => <button type="button" key={preset.label} onClick={() => applyPreset(preset)}>
            <Icon name={preset.icon} size={24} />
            <strong>{preset.label}</strong>
            <span>{preset.summary}</span>
            <Icon name="arrow" />
          </button>)}
        </div>
      </section>}
      {showCreate && (
        <form className="panel form-panel create-form" aria-label="新建项目" onSubmit={event => { event.preventDefault(); void handleCreate(); }}>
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
                  <Icon name={preset.icon} size={15} />{preset.label}
                </button>
              ))}
            </div>
          </div>
          <div className="creator-editor">
            <div className="creator-fields">
              <div>
                <label htmlFor="project-name">项目名称</label>
                <small>{name.length} / 255</small>
              </div>
              <input disabled={loading} id="project-name" maxLength={255} value={name} onChange={e => setName(e.target.value)}
                placeholder="项目名称" required autoFocus />
              <label htmlFor="project-requirement">软件需求</label>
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
