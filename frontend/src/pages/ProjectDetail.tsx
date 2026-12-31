import Requirement from "./Requirement";
import ProjectEditor, { changedFields, startDraft, type ProjectDraft } from "./ProjectEditor";
import DeliveryHistory, { type ForkDraft } from "./DeliveryHistory";
import DeliveryReceipt from "./DeliveryReceipt";
import RunHistory from "./RunHistory";
import { backendStage, runUsage, type BackendProgress } from "./runTimeline";
import RunBudget from "./RunBudget";
import QualityPanel from "./QualityPanel";
import ProjectArtifacts, { type SourceLocation } from "./ProjectArtifacts";
import ProjectNavigation from "./ProjectNavigation";
import ProjectActivity from "./ProjectActivity";
import type { ProjectView, ReusableBrief } from "../useHashRoute";
import ProjectTasks, { ProjectMetricsBar } from "./ProjectTasks";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import useProjectSync from "./useProjectSync";
import {
  runProject, cancelProject, errorMessage, type Event,
  deleteProject, iterateProject, publishToGitHub, updateProject,
} from "../api";
import { projectStatus } from "../status";
import { offlineDemo } from "../workbenchMode";

const ACTIVE_STATUSES = new Set(["architecting", "coding", "testing", "reviewing"]);

type ProjectAction = "run" | "cancel" | "delete" | "iterate" | "publish" | "edit";

function summarizeRun(events: Event[]) {
  const activeSkills = new Map<string, string[]>();
  const stages = new Map<string, BackendProgress | undefined>();
  const failed = new Set<string>();
  let first = 0;
  // Only the latest run contributes to the live counters and task badges.
  for (let i = events.length - 1; i >= 0; i--) {
    const event = events[i];
    // Look through the two failure events to retain the interrupted stage.
    // A start or retry always stops the lookup before an older attempt.
    if (event.task_id && !stages.has(event.task_id) && /^(agent_|task_)/.test(event.type)) {
      if (event.type === "agent_failed" || event.type === "task_failed") {
        failed.add(event.task_id);
      } else {
        const label = backendStage(event);
        stages.set(event.task_id, label ? { label, failed: failed.has(event.task_id) } : undefined);
      }
    }
    const ids = event.payload?.skill_ids;
    if (event.type === "agent_started" && event.task_id && !activeSkills.has(event.task_id) && Array.isArray(ids)) {
      activeSkills.set(event.task_id, ids.filter((id): id is string => typeof id === "string"));
    }
    if (event.type === "project_started") { first = i; break; }
  }
  const terminal = events[events.length - 1];
  const failure = terminal?.type === "project_failed" ? terminal.payload?.reason : undefined;
  return { activeSkills, usage: runUsage(events, first), failure, stages };
}

function suggestRepoName(name: string, id: string): string {
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return slug ? `${slug}-${id.slice(0, 6)}` : `madp-project-${id.slice(0, 6)}`;
}

export default function ProjectDetail({ projectId, find, view, viewRequest, startSeq, onView, onSettings, onBack, onReuse, dirty, onDirtyChange }: {
  projectId: string; find?: string; view: ProjectView; startSeq?: number | null; onView: (view: ProjectView, startSeq?: number) => void;
  viewRequest: number;
  onSettings?: () => void;
  onReuse: (brief: ReusableBrief) => void;
  onBack: () => void; dirty: boolean; onDirtyChange: (dirty: boolean) => void;
}) {
  const { project, setProject, metrics, metricsFailed, retryMetrics, connection, events, loadError, load, isCurrent } =
    useProjectSync(projectId);
  const [pendingAction, setPendingAction] = useState<ProjectAction | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState<string | { iteration: number }>("");
  const [deleteVersion, setDeleteVersion] = useState<string>();

  // 编辑项目面板状态
  const [showEdit, setShowEdit] = useState(false);
  const [editError, setEditError] = useState("");
  const editButton = useRef<HTMLButtonElement>(null);
  const returnToEditButton = useRef(false);
  const [draft, setDraft] = useState<ProjectDraft>();
  const [filesDirty, setFilesDirty] = useState(false);
  const [forks, setForks] = useState(() => new Map<number, ForkDraft>());
  const forksDirty = Array.from(forks.values()).some(draft => !draft.copyId);
  function onForkChange(seq: number, draft?: ForkDraft) {
    setForks(prev => {
      const next = new Map(prev);
      if (draft) next.set(seq, draft);
      else next.delete(seq);
      return next;
    });
  }
  const editDirty = !!draft && Object.keys(changedFields(draft)).length > 0;

  // 多轮迭代面板状态
  const [showIterate, setShowIterate] = useState(false);
  const [iterationVersion, setIterationVersion] = useState("");
  const [feedback, setFeedback] = useState("");

  // 一键推送 GitHub 面板状态
  const [showPublish, setShowPublish] = useState(false);
  const [publishVersion, setPublishVersion] = useState("");
  const [customName, setRepoName] = useState<string>();
  const [repoPrivate, setRepoPrivate] = useState(true);
  const [customDesc, setRepoDesc] = useState<string>();
  const repoName = customName ?? (project ? suggestRepoName(project.name, project.id) : "");
  const repoDesc = customDesc ?? (project ? (project.name + " (generated by MADP)").slice(0, 350) : "");

  useLayoutEffect(() => {
    onDirtyChange(filesDirty || editDirty || forksDirty || !!feedback.trim());
  }, [onDirtyChange, filesDirty, editDirty, forksDirty, feedback]);

  const [saved, setSaved] = useState(0);
  const [restored, setRestored] = useState(0);
  const [restoring, setRestoring] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [inspection, setInspection] = useState(0);
  const [location, setLocation] = useState<SourceLocation>();
  const onShowRuns = useCallback(() => onView("runs"), [onView]);
  const { usage, activeSkills, failure, stages } = useMemo(() => summarizeRun(events), [events]);

  useLayoutEffect(() => {
    if (!returnToEditButton.current || showEdit || pendingAction) return;
    returnToEditButton.current = false;
    // Save refreshes the project before enabling actions again. The trigger
    // can disappear if a different client started the project in the meantime.
    if (document.activeElement === document.body) {
      const target = editButton.current ?? document.getElementById("project-title");
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: "center" });
    }
  }, [showEdit, pendingAction]);

  function finishEdit() {
    returnToEditButton.current = true;
    setShowEdit(false);
    setDraft(undefined);
    setEditError("");
  }

  async function runAction(action: Exclude<ProjectAction, "delete">, request: () => Promise<unknown>) {
    if (pendingAction) return;
    setPendingAction(action);
    if (action === "edit") setEditError("");
    setError("");
    setNotice("");
    try {
      await request();
    } catch (err) {
      if (action === "edit") setEditError(errorMessage(err));
      else setError(errorMessage(err));
    } finally {
      await load();
      setPendingAction(null);
    }
  }

  function confirmSavedState(action: "运行" | "迭代") {
    if (!editDirty && !filesDirty) return true;
    const pending = filesDirty ? "未保存的文件" + (editDirty ? "和项目信息" : "") : "未保存的项目信息";
    return window.confirm(`有${pending}。仍按上次保存的内容${action}？`);
  }

  const handleAction = (action: "run" | "cancel") => {
    if (!project) return;
    if (action === "run" && !confirmSavedState("运行")) return;
    return runAction(action, () => action === "run" ? runProject(projectId, project.updated_at) : cancelProject(projectId, project.updated_at));
  };

  const handleDelete = async () => {
    if (!deleteVersion) return;
    setPendingAction("delete");
    setError("");
    try {
      await deleteProject(projectId, deleteVersion);
      if (!isCurrent()) return;
      onDirtyChange(false);
      onBack();
    } catch (err) {
      setError(errorMessage(err));
      setDeleteVersion(undefined);
      await load();
    } finally {
      setPendingAction(null);
    }
  };

  const handleIterate = () => {
    if (!feedback.trim() || !project || project.updated_at !== iterationVersion) return;
    if (!confirmSavedState("迭代")) return;
    return runAction("iterate", async () => {
      const res = await iterateProject(projectId, feedback.trim(), iterationVersion);
      setFeedback("");
      setShowIterate(false);
      setNotice({ iteration: res.iteration });
    });
  };

  const openEdit = () => {
    if (!project) return;
    if (showEdit) {
      setShowEdit(false);
      return;
    }
    if (!editDirty) setDraft(startDraft(project));
    setEditError("");
    setShowIterate(false);
    setShowPublish(false);
    setShowEdit(true);
    setError("");
    setNotice("");
  };

  const handleEdit = () => {
    if (!project || !draft || draft.base.updated_at !== project.updated_at || pendingAction) return;
    return runAction("edit", async () => {
      if (editDirty) {
        const updated = await updateProject(projectId, draft.base.updated_at, changedFields(draft));
        setProject(prev => prev && { ...updated, tasks: prev.tasks });
      }
      finishEdit();
      setNotice(editDirty ? "项目信息已更新" : "项目信息没有变化");
    });
  };

  const handlePublish = () => {
    if (!repoName.trim() || !project || project.updated_at !== publishVersion) return;
    return runAction("publish", async () => {
      const res = await publishToGitHub(projectId, publishVersion, {
        repo_name: repoName.trim(),
        private: repoPrivate,
        description: repoDesc.trim(),
      });
      setShowPublish(false);
      setNotice(res.repo_url ? `已成功推送至 GitHub：${res.repo_url}` : "已成功推送至 GitHub");
    });
  };

  if (!project) {
    return loadError ? (
      <div className="page-stack" role="alert">
        <button onClick={onBack} className="back-link">← 返回列表</button>
        <p className="error-note">{loadError}</p>
        <button className="button" onClick={load}>重新加载</button>
      </div>
    ) : <p className="empty" role="status">加载中…</p>;
  }

  const tasks = project.tasks || [];
  const architect = tasks.slice().reverse().find(t => t.agent_role === "architect");
  const selected = tasks.find(t => t.id === selectedId);
  const isActive = ACTIVE_STATUSES.has(project.status);
  const message = typeof notice === "string" ? notice : isActive ? `已启动第 ${notice.iteration} 轮增量迭代` : "";
  const canIterate = ["completed", "failed", "cancelled"].includes(project.status);
  const origin = project.config?.forked_from as { project_id?: string; commit?: string } | undefined;
  const githubUrl = typeof project.config?.github_url === "string" ? project.config.github_url : "";

  return (
    <div className="page-stack">
      <div className="detail-topbar">
        <button onClick={onBack} className="back-link">← 返回列表</button>
        {!isActive && (
          <div className="inline-confirm">
            {deleteVersion ? (
              <>
                <span className="subtle">确认删除项目与本地工作区？{dirty && "未保存的草稿也将丢失。"}</span>
                <button type="button" onClick={handleDelete} disabled={pendingAction !== null} className="button compact danger">
                  {pendingAction === "delete" ? "删除中..." : "确认删除"}
                </button>
                <button type="button" onClick={() => setDeleteVersion(undefined)} className="button compact ghost">取消</button>
              </>
            ) : (
              <button type="button" onClick={() => setDeleteVersion(project.updated_at)} className="button compact ghost">删除项目</button>
            )}
          </div>
        )}
      </div>

      <section className="project-heading" data-state={project.status}>
        <div>
          <p className="eyebrow">研发工作台 / 项目详情</p>
          <h1 id="project-title" tabIndex={-1}>{project.name}</h1>
          {project.requirement && <Requirement text={project.requirement} find={find}
            design={architect?.status === "success" ? architect.output_data?.api_design : undefined}
            onReuse={!pendingAction && !dirty ? () => onReuse({ name: project.name, requirement: project.requirement }) : undefined} />}
          {typeof origin?.project_id === "string" && typeof origin.commit === "string" && <p className="repo-link-row">
            <a className="repo-link-pill" href={"#/projects/" + encodeURIComponent(origin.project_id)}>
              来源项目 · {origin.commit.slice(0, 10)} ↗
            </a>
          </p>}
          {/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/?$/.test(githubUrl) && (
            <p className="repo-link-row">
              <a href={githubUrl} target="_blank" rel="noreferrer" className="repo-link-pill">
                GitHub 仓库：{githubUrl} ↗
              </a>
            </p>
          )}
          {usage && <RunBudget key={usage.startSeq} {...usage}
            onInspect={seq => { setInspection(n => n + 1); onView("runs", seq); }}
            onSettings={onSettings} />}
        </div>
        <div className="actions">
          <span className="status-pill" data-status={project.status}>{projectStatus(project.status)}</span>
          {["planning", "failed", "cancelled"].includes(project.status) && (
            <button onClick={() => handleAction("run")} disabled={pendingAction !== null} className="button primary">
              {pendingAction === "run" ? "启动中..." : project.status === "planning" ? "运行 Agent" : "重新运行"}
            </button>
          )}
          {isActive && (
            <button onClick={() => handleAction("cancel")} disabled={pendingAction !== null} className="button">
              {pendingAction === "cancel" ? "取消中..." : "取消运行"}
            </button>
          )}
          {!isActive && (
            <button type="button" ref={editButton} aria-expanded={showEdit} aria-controls={showEdit ? "project-editor" : undefined}
              onClick={openEdit} disabled={pendingAction !== null} className="button">
              {showEdit ? "收起编辑" : editDirty ? "继续编辑草稿" : "编辑项目"}
            </button>
          )}
          {canIterate && (
            <button type="button" disabled={!!pendingAction} onClick={() => {
              if (!feedback.trim()) setIterationVersion(project.updated_at);
              setShowIterate(v => !v); setShowPublish(false); setShowEdit(false);
            }} className="button">
              {showIterate ? "收起迭代" : "继续迭代"}
            </button>
          )}
          {!offlineDemo && project.status === "completed" && (
            <button type="button" disabled={!!pendingAction} onClick={() => {
              setPublishVersion(project.updated_at);
              setShowPublish(v => !v); setShowIterate(false); setShowEdit(false);
            }} className="button primary">
              {showPublish ? "收起推送" : "推送到 GitHub"}
            </button>
          )}
        </div>
      </section>

      {project.status === "completed" && <DeliveryReceipt projectId={projectId} events={events}
        hasFrontend={tasks.some(task => task.agent_role === "frontend")}
        onDetails={() => { setInspection(n => n + 1); onView("deliveries"); }} />}
      {(isActive || project.status === "failed") && <ProjectActivity tasks={tasks} stages={stages}
        failed={project.status === "failed"} reason={failure} onSettings={onSettings}
        onInspect={id => {
          setSelectedId(id);
          setInspection(n => n + 1);
          onShowRuns();
        }}
        onQuality={() => { setInspection(n => n + 1); onView("quality"); }} />}
      {error && <p role="alert" className="error-note">{error}</p>}
      {message && <p role="status" className="success-note">{message}</p>}
      {loadError && <div role="alert" className="error-note">
        项目状态刷新失败，当前信息可能已过期。{loadError}
        <button className="button compact" onClick={load}>重新加载</button>
      </div>}

      {showEdit && draft && <ProjectEditor project={project} draft={draft} busy={!!pendingAction} active={isActive}
        saveError={editError} onChange={next => { setDraft(next); setEditError(""); }} onSave={handleEdit}
        onCancel={() => {
          if (editDirty && !window.confirm("放弃未保存的项目信息？")) return;
          finishEdit();
        }} />}

      {showIterate && (
        <form className="panel form-panel" onSubmit={e => { e.preventDefault(); void handleIterate(); }}>
          <div className="form-head">
            <h2>增量迭代需求</h2>
            <span className="subtle">保留需求分析与架构设计，基于现有源码重跑编码、测试与审查</span>
          </div>
          {iterationVersion !== project.updated_at && <div className="project-conflict" role="alert">
            <strong>项目已更新，迭代草稿仍保留。</strong>
            <p>请核对上方的最新需求。确认后还需要手动提交，本次不会自动运行。</p>
            <button type="button" className="button compact" disabled={!canIterate || !!pendingAction}
              onClick={() => { setIterationVersion(project.updated_at); setError(""); }}>基于最新项目继续</button>
          </div>}
          <label htmlFor="iterate-feedback">补充需求或修改意见</label>
          <textarea
            id="iterate-feedback" maxLength={4000} disabled={!!pendingAction}
            value={feedback}
            onChange={e => setFeedback(e.target.value)}
            placeholder="例如：增加按标签筛选功能，并在前端顶部加入深色模式切换按钮…"
            rows={3}
            required
          />
          <div className="actions">
            <button type="submit" disabled={!!pendingAction || !canIterate || iterationVersion !== project.updated_at} className="button primary">
              {pendingAction === "iterate" ? "启动迭代..." : "提交迭代并运行"}
            </button>
            <button type="button" disabled={!!pendingAction} onClick={() => {
              if (feedback.trim() && !window.confirm("放弃未提交的迭代需求？")) return;
              setShowIterate(false); setFeedback(""); setError("");
            }} className="button">取消</button>
          </div>
        </form>
      )}

      {showPublish && (
        <form className="panel form-panel" onSubmit={e => { e.preventDefault(); void handlePublish(); }}>
          <div className="form-head">
            <h2>一键推送至 GitHub 新仓库</h2>
            <span className="subtle">使用本机已登录的 GitHub CLI (gh) 创建仓库并推送代码</span>
          </div>
          {publishVersion !== project.updated_at && <div className="project-conflict" role="alert">
            <strong>项目已更新，请重新检查要发布的交付版本。</strong>
            <button type="button" className="button compact" disabled={project.status !== "completed" || !!pendingAction}
              onClick={() => { setPublishVersion(project.updated_at); setError(""); }}>已核对最新项目</button>
          </div>}
          <label htmlFor="gh-repo-name">仓库名称（仅支持字母、数字、点、横线与下划线）</label>
          <input
            id="gh-repo-name"
            value={repoName}
            onChange={e => setRepoName(e.target.value)}
            maxLength={100} pattern="[A-Za-z0-9_][A-Za-z0-9._\\-]*"
            required
          />
          <label htmlFor="gh-repo-desc">仓库简介</label>
          <input id="gh-repo-desc" maxLength={350} value={repoDesc} onChange={e => setRepoDesc(e.target.value)} />
          <label className="checkbox-inline" htmlFor="gh-repo-private">
            <input id="gh-repo-private" type="checkbox" checked={repoPrivate} onChange={e => setRepoPrivate(e.target.checked)} />
            <span>设为私有仓库（Private）</span>
          </label>
          {filesDirty && <p role="status" className="error-note">未保存的文件草稿不会推送到 GitHub。</p>}
          <p className={repoPrivate ? "subtle" : "error-note"}>
            {repoPrivate ? "将创建私有仓库。" : "将创建公开仓库，所有人都能访问代码。"}
            优先发布最近一次成功交付的 Git 版本，不包含历史提交。未记录版本的旧项目使用工作区文件。请先下载对应 ZIP，检查是否含凭据或个人数据。
          </p>
          <div className="actions">
            <button type="submit" disabled={!!pendingAction || project.status !== "completed" || publishVersion !== project.updated_at} className="button primary">
              {pendingAction === "publish" ? "正在推送..." : "创建仓库并推送"}
            </button>
            <button type="button" onClick={() => setShowPublish(false)} className="button">取消</button>
          </div>
        </form>
      )}

      {metricsFailed && <div className="actions" role="status">
        <span className="subtle">运行指标暂时不可用。</span>
        <button type="button" className="button compact" onClick={retryMetrics}>重试读取指标</button>
      </div>}
      {metrics && metrics.total_runs > 0 && <ProjectMetricsBar metrics={metrics} />}

      <ProjectNavigation view={view} onView={onView} inspection={inspection + viewRequest} filesDirty={filesDirty}>
        {view === "runs" && startSeq === null && <section className="panel history" aria-label="运行记录">
          <div role="alert" className="error-note">运行链接的轮次参数无效。
            <button type="button" className="button compact" onClick={onShowRuns}>清除筛选</button>
          </div>
        </section>}
        {view === "runs" && startSeq !== null && <RunHistory key={inspection} projectId={projectId} tasks={tasks}
          initialTask={startSeq ? "" : selected?.id ?? ""} events={events}
          startSeq={startSeq} onScope={seq => onView("runs", seq)} />}
        {(view === "deliveries" || restoring) && <div hidden={view !== "deliveries"}>
          <DeliveryHistory events={events} project={project} inspection={inspection}
            forks={forks} onForkChange={onForkChange}
            onInspect={seq => onView("runs", seq)}
            restoring={restoring} onRestoringChange={setRestoring}
            workspaceRevision={saved + restored} onRestore={() => { setRestored(n => n + 1); void load(); }} />
        </div>}
        {(view === "quality" || location) && <div hidden={view !== "quality"}>
          <QualityPanel tasks={tasks} projectId={view === "quality" ? projectId : undefined} revision={project.updated_at}
          onLocate={(path, line, origin = "review") => {
            setLocation(prev => ({ path, line, origin, request: (prev?.request ?? 0) + 1 }));
            onView("files");
          }} />
        </div>}
        <ProjectTasks visible={view === "tasks"} tasks={tasks} metrics={metrics} connection={connection}
          events={events} activeSkills={activeSkills} selectedId={selectedId} setSelectedId={setSelectedId}
          onShowRuns={onShowRuns} />

        <ProjectArtifacts key={projectId} projectId={projectId} projectStatus={project.status} location={location} focusLocation={view === "files"}
          restored={restored} restoring={restoring} onDirtyChange={setFilesDirty}
          onSave={() => { setSaved(n => n + 1); void load(); }} />
      </ProjectNavigation>
    </div>
  );
}
