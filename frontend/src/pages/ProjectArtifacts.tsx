import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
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
  if (!status?.running && status?.disabled_reason && !statusError && !error) {
    return <p className="artifact-note" role="status">{status.disabled_reason}</p>;
  }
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

type Draft = { base: ArtifactPreview; text: string; saving?: boolean; error?: string };

function downloadDraft(path: string, text: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  link.download = "draft-" + path.split("/").pop() + ".txt";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function SourceViewer({ content, wrap }: { content: string; wrap: boolean }) {
  const input = useRef<HTMLInputElement>(null);
  const viewport = useRef<HTMLPreElement>(null);
  const marker = useRef<HTMLElement>(null);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const offsets = useMemo(() => {
    if (!query) return [];
    // Escape the literal query and preserve original offsets across Unicode case folds.
    const pattern = new RegExp(query.replace(/[.*+?^$()|[\]{}\\]/g, "\\$&"), "giu");
    const found: number[] = [];
    let match;
    while ((match = pattern.exec(content))) found.push(match.index);
    return found;
  }, [content, query]);
  const current = offsets[index] ?? -1;
  const line = useMemo(() => {
    const breaks = /\r\n?|\n/g;
    let count = 1;
    while (breaks.exec(content) && (current === -1 || breaks.lastIndex <= current)) count++;
    return count;
  }, [content, current]);

  useLayoutEffect(() => {
    // Move only the code pane. Scrolling the whole document can hide the search controls.
    const pane = viewport.current;
    const hit = marker.current?.getClientRects()[0];
    if (!pane || !hit) return;
    const box = pane.getBoundingClientRect();
    if (hit.top < box.top || hit.bottom > box.bottom)
      pane.scrollTop += hit.top - box.top - (pane.clientHeight - hit.height) / 2;
    if (hit.left < box.left || hit.right > box.right)
      pane.scrollLeft += hit.left - box.left - Math.max(0, (pane.clientWidth - hit.width) / 2);
  }, [current, query, wrap]);

  function move(step: number) {
    if (offsets.length) setIndex(i => (i + step + offsets.length) % offsets.length);
  }

  return (
    <div className="artifact-source" onKeyDown={event => {
      if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "f") {
        event.preventDefault();
        input.current?.focus();
        input.current?.select();
      } else if (event.key === "Enter" && event.target === input.current) {
        event.preventDefault();
        move(event.shiftKey ? -1 : 1);
      } else if (event.key === "Escape" && query) {
        event.preventDefault();
        setQuery("");
        setIndex(0);
        input.current?.focus();
      }
    }}>
      <div className="source-find" role="group" aria-label="源码查找">
        <input type="search" ref={input} aria-label="查找文件内容" placeholder="查找文件内容…"
          title="在源码中按 ⌘F 或 Ctrl+F 查找，Enter 下一处，Shift+Enter 上一处，Esc 清空"
          spellCheck={false} autoComplete="off" autoCapitalize="none" enterKeyHint="search"
          value={query} maxLength={512} onChange={event => {
            setQuery(event.target.value);
            setIndex(0);
          }} />
        <div className="source-results">
          <span role="status" aria-atomic="true">
            {!query ? line + " 行" : !offsets.length ? "无匹配" :
              "第 " + line + " 行 · " + (index + 1) + "/" + offsets.length}
          </span>
          {query && <>
            <button type="button" className="button compact" aria-label="上一处" title="上一处 (Shift+Enter)"
              disabled={offsets.length < 2} onClick={() => move(-1)}>↑</button>
            <button type="button" className="button compact" aria-label="下一处" title="下一处 (Enter)"
              disabled={offsets.length < 2} onClick={() => move(1)}>↓</button>
          </>}
        </div>
      </div>
      <pre ref={viewport} tabIndex={0} data-wrap={wrap} aria-label="文件源码"><code>{current < 0 ? content : <>
        {content.slice(0, current)}
        <mark ref={marker}>{content.slice(current, current + query.length)}</mark>
        {content.slice(current + query.length)}
      </>}</code></pre>
    </div>
  );
}

function FilePreview({
  projectId, path, version, canEdit, onSaved, draft, updateDraft,
}: Props & {
  path: string; canEdit: boolean; onSaved: (updated: ArtifactPreview) => void;
  draft?: Draft; updateDraft: (draft?: Draft) => void;
}) {
  const [preview, setPreview] = useState<ArtifactPreview>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [copyState, setCopyState] = useState<"idle" | "pending" | "copied" | "failed">("idle");
  const copyId = useRef(0);
  const [live, setLive] = useState(false);
  const [wrap, setWrap] = useState(true);
  const conflict = draft && preview && draft.base.revision !== preview.revision;
  const bytes = draft ? new TextEncoder().encode(draft.text).byteLength : 0;
  const tooLarge = bytes > 256 * 1024;
  const [saveState, setSaveState] = useState<"idle" | "saved">("idle");

  useEffect(() => {
    let active = true;
    setError("");
    setPreview(undefined);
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

  function resetCopy() {
    // A clipboard permission prompt can outlive the originating preview mode.
    copyId.current++;
    setCopyState("idle");
  }

  function switchMode(next: boolean) {
    if (next === live) return;
    resetCopy();
    setLive(next);
  }

  async function copy() {
    if (!preview) return;
    const current = ++copyId.current;
    setCopyState("pending");
    try {
      await navigator.clipboard.writeText(preview.content);
      if (current === copyId.current) setCopyState("copied");
    } catch {
      if (current !== copyId.current) return;
      setCopyState("failed");
      setLive(false);
    }
  }

  async function save() {
    if (!canEdit || !draft || draft.saving || !preview?.revision || conflict || tooLarge) return;
    updateDraft({ ...draft, saving: true, error: "" });
    try {
      const updated = await saveArtifactFile(projectId, path, draft.text, preview.revision);
      setPreview(updated);
      updateDraft();
      setSaveState("saved");
      onSaved(updated);
    } catch (e) {
      updateDraft({ ...draft, error: "保存失败。" + message(e) });
      setAttempt(n => n + 1);
    }
  }

  function discard() {
    if (draft && draft.text !== draft.base.content && !window.confirm("放弃这个文件未保存的修改？")) return;
    updateDraft();
  }

  return (
    <div className="file-preview">
      <div className="preview-bar">
        <p className="preview-path" title={path}>{path}</p>
        <div className="actions">
          {saveState === "saved" && <span className="subtle" role="status">已保存修改</span>}
          {!draft && <FileDownload projectId={projectId} path={path} version={version} />}
          {preview && !draft && <>
            {/\.html?$/i.test(path) && (
              <div className="filter-tabs preview-mode-toggle" role="group" aria-label="预览模式">
                <button type="button" className="filter-tab" aria-pressed={!live} onClick={() => switchMode(false)}>源码</button>
                <button type="button" className="filter-tab" aria-pressed={live} onClick={() => switchMode(true)}>沙箱预览</button>
              </div>
            )}
            {!live && canEdit && preview.revision && (
              <button type="button" className="button compact" onClick={() => {
                resetCopy();
                setSaveState("idle");
                updateDraft({ base: preview, text: preview.content });
              }}>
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
          {draft && <>
            <button type="button" className="button compact" onClick={() => downloadDraft(path, draft.text)}>下载草稿</button>
            <button type="button" className="button primary compact" onClick={save}
              disabled={draft.saving || !canEdit || !preview?.revision || conflict || tooLarge}>
              {draft.saving ? "保存中…" : "保存文件"}
            </button>
            <button type="button" className="button compact" disabled={draft.saving} onClick={discard}>
              {draft.text === draft.base.content ? "取消" : "放弃草稿"}
            </button>
          </>}
        </div>
      </div>
      {copyState === "failed" && <p role="alert" className="error-note">无法写入剪贴板，请手动选中源码复制。</p>}
      {error && (
        <div role="alert" className="error-note">
          无法预览此文件。{error} <button type="button" className="button compact" onClick={() => setAttempt(n => n + 1)}>重新读取</button>
        </div>
      )}
      {!preview && !error && <p className="empty" role="status">读取中…</p>}
      {draft && <>
        {draft.error && !conflict && <p className="error-note" role="alert">{draft.error}</p>}
        {conflict && preview && <div className="artifact-conflict">
          <strong role="alert">工作区文件已变化，草稿仍保留。</strong>
          <p>请将需要保留的内容合并到下方草稿。确认后仍需点击「保存文件」才会写入。</p>
          <details><summary>查看编辑前的内容</summary><pre data-wrap="true">{draft.base.content || "（空文件）"}</pre></details>
          <strong>工作区最新内容</strong>
          <pre data-wrap="true" tabIndex={0}>{preview.content || "（空文件）"}</pre>
          <button type="button" className="button compact" onClick={() => updateDraft({ base: preview, text: draft.text })}>
            已核对，继续编辑草稿
          </button>
        </div>}
        {!canEdit && <p className="subtle" role="status">项目运行中，结束后才能保存草稿。</p>}
        <p className={tooLarge ? "error-note" : "subtle"} role="status">
          我的草稿 · {formatSize(bytes)} / 256 KiB{tooLarge && " · 内容过大，请缩减后再保存"}
        </p>
        <textarea
          className="artifact-editor"
          aria-label="编辑文件内容"
          value={draft.text.replace(/\r\n/g, "\n")}
          onChange={event => {
            const text = event.target.value;
            // Textareas normalize newlines to LF. Keep CRLF for Windows sources.
            const crlf = draft.base.content.includes("\r\n") && !/(^|[^\r])\n/.test(draft.base.content);
            updateDraft({ base: draft.base, text: crlf ? text.replace(/\n/g, "\r\n") : text });
          }}
          spellCheck={false}
          disabled={draft.saving}
        />
      </>}
      {preview && !draft && !live && (
        preview.content.length
          ? <SourceViewer content={preview.content} wrap={wrap} />
          : <p className="empty" role="status">空文件</p>
      )}
      {preview && !draft && live && (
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

export default function ProjectArtifacts({ projectId, projectStatus, version, restored, onSave, onDirtyChange }: Props & {
  restored?: number; onSave?: () => void; onDirtyChange?: (dirty: boolean) => void;
}) {
  // Keep source code in this project's component only, never in browser storage.
  const [drafts, setDrafts] = useState(() => new Map<string, Draft>());
  const dirty = Array.from(drafts.values()).some(d => d.text !== d.base.content || d.saving);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);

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
  }, [projectId, projectStatus, revision, version?.seq, restored]);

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
  const activePath = drafts.has(selected) || files.some(f => f.path === selected) ? selected : "";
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
      {drafts.size > 0 && <div className="artifact-drafts" role="group" aria-label="编辑中的文件">
        <span>编辑中 · 仅当前页面保留</span>
        {Array.from(drafts, ([path, draft]) => (
          <button type="button" className="button compact" key={path} aria-pressed={selected === path}
            onClick={() => setSelected(path)}>{draft.text !== draft.base.content && "● "}{path}</button>
        ))}
      </div>}
      {loading && <p className="empty" role="status">正在读取成果文件…</p>}
      {!loading && (!error || drafts.size > 0) && (files.length === 0 && !drafts.size ? (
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
          {activePath ? (
            <FilePreview
              key={selected}
              projectId={projectId}
              path={selected}
              version={version}
              canEdit={!version && !["architecting", "coding", "testing", "reviewing"].includes(projectStatus ?? "")}
              draft={drafts.get(selected)}
              updateDraft={draft => setDrafts(prev => {
                const next = new Map(prev);
                if (draft) next.set(selected, draft);
                else next.delete(selected);
                return next;
              })}
              onSaved={updated => {
                setFiles(prev => prev.map(f => f.path === updated.path ? { ...f, size: updated.size } : f));
                onSave?.();
              }}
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
