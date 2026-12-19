import { useEffect, useRef, useState } from "react";
import {
  listArtifacts, previewArtifact, downloadArtifacts, saveArtifactFile,
  getPreviewStatus, startPreview, stopPreview,
  type Artifact, type ArtifactPreview, type DeliveryVersion, type PreviewStatus,
} from "../api";
import "./ProjectArtifacts.css";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

const message = (error: unknown) => error instanceof Error ? error.message : String(error);
const modes = ["fullstack", "frontend", "backend"] as const;
type Mode = typeof modes[number];
const labels: Record<Mode, string> = { fullstack: "全栈", frontend: "前端", backend: "后端 API" };

type Props = { projectId: string; projectStatus?: string; version?: DeliveryVersion };

function LocalPreview({ projectId, projectStatus, revision }: Props & { revision: number }) {
  const [status, setStatus] = useState<PreviewStatus>();
  const [busy, setBusy] = useState<Mode | "stop" | null>(null);
  const [error, setError] = useState("");
  const [statusError, setStatusError] = useState("");
  const actionId = useRef(0);
  const [recheck, setRecheck] = useState(0);

  // Keep status checks independent of file loading. A late poll must never undo a start/stop.
  useEffect(() => {
    if (busy) return;
    const current = actionId.current;
    let active = true;
    let timer: number;
    async function check() {
      try {
        const result = await getPreviewStatus(projectId);
        if (!active || current !== actionId.current) return;
        setStatus(result);
        setStatusError("");
        if (!result.running) return;
      } catch (e) {
        if (!active || current !== actionId.current) return;
        setStatusError("无法确认试跑状态，请刷新文件重试。" + message(e));
      }
      timer = window.setTimeout(check, 5000);
    }
    void check();
    return () => { active = false; window.clearTimeout(timer); };
  }, [projectId, projectStatus, revision, busy, recheck]);

  async function change(action: Mode | "stop") {
    const current = ++actionId.current;
    setBusy(action);
    setError("");
    try {
      const result = action === "stop" ? await stopPreview(projectId) : await startPreview(projectId, action);
      if (current !== actionId.current) return;
      setStatus(prev => ({ ...result, available_modes: result.available_modes ?? prev?.available_modes }));
      setStatusError("");
    } catch (e) {
      if (current !== actionId.current) return;
      setError((action === "stop" ? "停止试跑失败。" : "启动试跑失败。") + message(e));
    } finally {
      if (current === actionId.current) setBusy(null);
      else setRecheck(n => n + 1); // A cancelled start may have reached the server after stop.
    }
  }

  const generating = ["architecting", "coding", "testing", "reviewing"].includes(projectStatus ?? "");
  const available = modes.filter(mode => status?.available_modes?.includes(mode));
  if (!status?.running && !available.length && !statusError && !error) return null;
  return (
    <div className="artifact-runner">
      <div className="actions">
        {busy ? (
          <>
            <span className="subtle" role="status">{busy === "stop" ? "停止中…" : "正在启动" + labels[busy] + "…"}</span>
            {busy !== "stop" && (
              <button type="button" onClick={() => change("stop")} className="button compact">取消启动</button>
            )}
          </>
        ) : status?.running ? (
          <>
            {status.url && !statusError && (
              <a href={status.url} target="_blank" rel="noreferrer" className="repo-link-pill">
                试跑中（{labels[status.mode as Mode] ?? "应用"}）↗
              </a>
            )}
            {status.mode === "fullstack" && status.url && !statusError && (
              <a href={status.url + "/docs"} target="_blank" rel="noreferrer" className="repo-link-pill">API 文档 ↗</a>
            )}
            <button type="button" onClick={() => change("stop")} className="button compact">停止试跑</button>
          </>
        ) : available.map(mode => (
          <button type="button" key={mode} onClick={() => change(mode)} disabled={!!statusError || generating}
            className="button compact">
            试跑{labels[mode]}
          </button>
        ))}
      </div>
      {!status?.running && available.includes("backend") && (
        <p className="subtle">
          {available.includes("fullstack") && "全栈模式会将 /api 请求转发给后端。"}
          后端会在本机安装依赖并执行生成的代码，请仅试跑可信项目。
        </p>
      )}
      {statusError && <p role="alert" className="error-note">{statusError}</p>}
      {error && <p role="alert" className="error-note">{error}</p>}
    </div>
  );
}

function FileList({ files, selected, onSelect }: {
  files: Artifact[]; selected: string; onSelect: (path: string) => void;
}) {
  const groups = new Map<string, Artifact[]>();
  for (const file of files) {
    const dir = file.path.slice(0, file.path.lastIndexOf("/") + 1);
    if (!groups.has(dir)) groups.set(dir, []);
    groups.get(dir)!.push(file);
  }
  return (
    <div className="file-list">
      {Array.from(groups, ([dir, items]) => {
        const rows = items.map(file => (
          <button key={file.path} type="button" onClick={() => onSelect(file.path)}
            title={file.path} aria-label={file.path} aria-pressed={selected === file.path} className="file-row">
            <span>{file.path.slice(dir.length)}</span>
            <small>{formatSize(file.size)}</small>
          </button>
        ));
        return dir ? (
          <details key={dir} open>
            <summary>{dir} <small>({items.length})</small></summary>
            {rows}
          </details>
        ) : rows;
      })}
    </div>
  );
}

// srcdoc inherits the workbench base URL. Restrict this view to self-contained HTML.
const htmlPolicy = `<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; base-uri 'none'; form-action 'none'">`;

export function FileDownload({ projectId, path, version, label = "下载文件" }: Props & { path: string; label?: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function download() {
    setBusy(true);
    setError("");
    try { await downloadArtifacts(projectId, version, path); }
    catch (e) { setError("文件下载失败。" + message(e)); }
    finally { setBusy(false); }
  }
  return <>
    <button type="button" className="button compact" disabled={busy} onClick={download}>
      {busy ? "正在下载…" : label}
    </button>
    {error && <span role="alert" className="task-error">{error}</span>}
  </>;
}

function FilePreview({
  projectId, path, version, canEdit, onSaved,
}: Props & { path: string; canEdit?: boolean; onSaved?: (updated: ArtifactPreview) => void }) {
  const [preview, setPreview] = useState<ArtifactPreview>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [copyState, setCopyState] = useState<"idle" | "pending" | "copied" | "failed">("idle");
  const [live, setLive] = useState(false);
  const [wrap, setWrap] = useState(true);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveState, setSaveState] = useState<"idle" | "saved">("idle");

  useEffect(() => {
    let active = true;
    setError("");
    setEditing(false);
    setSaveState("idle");
    previewArtifact(projectId, path, version).then(
      result => { if (active) setPreview(result); },
      e => { if (active) setError(message(e)); },
    );
    return () => { active = false; };
  }, [projectId, path, version?.seq, attempt]);

  useEffect(() => {
    if (copyState !== "copied") return;
    const timer = window.setTimeout(() => setCopyState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  useEffect(() => {
    if (saveState !== "saved") return;
    const timer = window.setTimeout(() => setSaveState("idle"), 2500);
    return () => window.clearTimeout(timer);
  }, [saveState]);

  async function copy() {
    if (!preview) return;
    setCopyState("pending");
    try {
      await navigator.clipboard.writeText(preview.content);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
      setLive(false);
    }
  }

  async function save() {
    if (!preview || saving) return;
    setSaving(true);
    setError("");
    try {
      const updated = await saveArtifactFile(projectId, path, draft);
      setPreview(updated);
      setEditing(false);
      setSaveState("saved");
      onSaved?.(updated);
    } catch (e) {
      setError("保存失败。" + message(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="file-preview">
      <div className="preview-bar">
        <p className="preview-path" title={path}>{path}</p>
        <div className="actions">
          {saveState === "saved" && <span className="subtle" role="status">已保存修改</span>}
          {!editing && <FileDownload projectId={projectId} path={path} version={version} />}
          {preview && !editing && <>
            {/\.html?$/i.test(path) && (
              <div className="filter-tabs preview-mode-toggle" role="group" aria-label="预览模式">
                <button type="button" className="filter-tab" aria-pressed={!live} onClick={() => setLive(false)}>源码</button>
                <button type="button" className="filter-tab" aria-pressed={live} onClick={() => setLive(true)}>沙箱预览</button>
              </div>
            )}
            {!live && canEdit && (
              <button type="button" className="button compact" onClick={() => { setDraft(preview.content); setEditing(true); setError(""); }}>
                编辑文件
              </button>
            )}
            {!live && (
              <button type="button" className="button compact ghost" aria-pressed={wrap} onClick={() => setWrap(!wrap)}>
                自动换行
              </button>
            )}
            <button type="button" onClick={copy} className="button compact" disabled={copyState === "pending"} aria-live="polite">
              {copyState === "copied" ? "已复制" : "复制代码"}
            </button>
          </>}
          {preview && editing && <>
            <button type="button" className="button primary compact" disabled={saving} onClick={save}>
              {saving ? "保存中…" : "保存文件"}
            </button>
            <button type="button" className="button compact" disabled={saving} onClick={() => { setEditing(false); setError(""); }}>
              取消
            </button>
          </>}
        </div>
      </div>
      {copyState === "failed" && <p role="alert" className="error-note">无法写入剪贴板，请手动选中源码复制。</p>}
      {error && (
        <div role="alert" className="error-note">
          {editing ? error : <>无法预览此文件。{error} <button type="button" className="button compact" onClick={() => setAttempt(n => n + 1)}>重新读取</button></>}
        </div>
      )}
      {!preview && !error && <p className="empty" role="status">读取中…</p>}
      {preview && editing && (
        <textarea
          className="artifact-editor"
          aria-label="编辑文件内容"
          value={draft}
          onChange={event => setDraft(event.target.value)}
          spellCheck={false}
          disabled={saving}
        />
      )}
      {preview && !editing && !live && (
        preview.content.length
          ? <pre tabIndex={0} data-wrap={wrap}><code>{preview.content}</code></pre>
          : <p className="empty" role="status">空文件</p>
      )}
      {preview && !editing && live && (
        <>
          <p className="subtle">{version ? "仅渲染此版本的单文件 HTML。本地试跑使用当前工作区。"
            : "仅渲染单文件 HTML。需要其他文件或 API 时，请使用本地试跑。"}</p>
          <iframe className="sandbox-frame" sandbox="allow-scripts" referrerPolicy="no-referrer"
            title={`预览 ${path}`} srcDoc={htmlPolicy + preview.content} />
        </>
      )}
    </div>
  );
}

export default function ProjectArtifacts({ projectId, projectStatus, version }: Props) {
  const [files, setFiles] = useState<Artifact[]>([]);
  const [selected, setSelected] = useState("");
  const [fileQuery, setFileQuery] = useState("");
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState("");

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    listArtifacts(projectId, version).then(
      ({ files }) => {
        if (!active) return;
        setFiles(files);
        setSelected(path => files.some(file => file.path === path) ? path : "");
        setLoading(false);
      },
      e => {
        if (!active) return;
        setFiles([]);
        setError(message(e));
        setLoading(false);
      },
    );
    return () => { active = false; };
  }, [projectId, projectStatus, revision, version?.seq]);

  async function download() {
    setDownloading(true);
    setDownloadError("");
    try { await downloadArtifacts(projectId); }
    catch (e) { setDownloadError("下载失败，请重试。" + message(e)); }
    finally { setDownloading(false); }
  }

  const query = fileQuery.trim().toLowerCase();
  const visibleFiles = query ? files.filter(f => f.path.toLowerCase().includes(query)) : files;
  const total = files.reduce((sum, file) => sum + file.size, 0);
  const title = version ? `第 ${version.run} 次运行的文件` : "成果文件";

  return (
    <section className="panel artifact-browser" aria-label={title}>
      <div className="section-head artifact-head">
        <h2>{title}{files.length > 0 && <small> {files.length} 个 · {formatSize(total)}</small>}</h2>
        <div className="actions">
          {(!version || error) && <button type="button" onClick={() => setRevision(n => n + 1)} disabled={loading} className="button compact">
            {loading ? "加载中…" : "刷新文件"}
          </button>}
          {!version && <button type="button" onClick={download} disabled={loading || downloading || !files.length} className="button primary compact">
            {downloading ? "打包中…" : "下载 ZIP"}
          </button>}
        </div>
      </div>
      {!version && <LocalPreview projectId={projectId} projectStatus={projectStatus} revision={revision} />}
      {downloadError && <p role="alert" className="error-note artifact-note">{downloadError}</p>}
      {error && <p role="alert" className="error-note artifact-note">文件列表加载失败，请刷新文件。{error}</p>}
      {loading && <p className="empty" role="status">正在读取成果文件…</p>}
      {!loading && !error && (files.length === 0 ? (
        <p className="empty">暂无可用成果文件</p>
      ) : (
        <div className="artifact-grid">
          <div className="file-sidebar">
            <div className="file-filter">
              <input type="search" aria-label={version ? "筛选版本文件" : "筛选成果文件"} placeholder="筛选文件路径…" value={fileQuery}
                onChange={event => setFileQuery(event.target.value)} />
              <span role="status">{visibleFiles.length}/{files.length}</span>
            </div>
            {!visibleFiles.length && (
              <div className="empty">无匹配文件 <button type="button" className="button compact" onClick={() => setFileQuery("")}>清空筛选</button></div>
            )}
            <FileList key={query} files={visibleFiles} selected={selected} onSelect={setSelected} />
          </div>
          {selected ? (
            <FilePreview
              key={selected}
              projectId={projectId}
              path={selected}
              version={version}
              canEdit={!version && !["architecting", "coding", "testing", "reviewing"].includes(projectStatus ?? "")}
              onSaved={updated => setFiles(prev => prev.map(f => f.path === updated.path ? { ...f, size: updated.size } : f))}
            />
          ) : (
            <div className="empty artifact-placeholder">
              <strong>选择文件查看源码</strong>
              <p>可预览 256 KiB 以内的 UTF-8 文本。其他文件可单独下载。</p>
            </div>
          )}
        </div>
      ))}
    </section>
  );
}
