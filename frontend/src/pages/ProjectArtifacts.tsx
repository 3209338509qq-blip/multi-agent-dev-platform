import { memo, useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import {
  listArtifacts, previewArtifact, downloadArtifacts, saveArtifactFile,
  getPreviewStatus, startPreview, stopPreview,
  type Artifact, type ArtifactPreview, type DeliveryVersion, type PreviewStatus,
} from "../api";
import { formatSize, useZipDownload } from "./ZipDownload";
import DraftDiff from "./DraftDiff";
import SourceViewer from "./SourceViewer";
import Icon from "../components/Icon";
import { escapeSearch } from "./textSearch";
import "./ProjectArtifacts.css";

const message = (error: unknown) => error instanceof Error ? error.message : String(error);
const modes = ["fullstack", "frontend", "backend"] as const;
type Mode = typeof modes[number];
const labels: Record<Mode, string> = { fullstack: "全栈", frontend: "前端", backend: "后端 API" };

type Props = { projectId: string; projectStatus?: string; version?: DeliveryVersion };
export type SourceLocation = { path: string; line?: number; request: number; origin: "review" | "test" };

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

function filterFiles(files: Artifact[], query: string) {
  const terms = [...new Set(query.split(/\s+/).filter(Boolean))].sort((a, b) => b.length - a.length);
  const tests = terms.map(term => new RegExp(escapeSearch(term), "iu"));
  const matches = files.filter(file => tests.every(test => test.test(file.path)));
  // An exact pasted path takes precedence over another path containing the same words.
  const exact = matches.findIndex(file => file.path === query);
  if (exact > 0) matches.unshift(...matches.splice(exact, 1));
  const highlight = tests.length ? new RegExp("(" + terms.map(escapeSearch).join("|") + ")", "iu") : null;
  // Show the full path in search results so matches spanning a directory boundary stay visible.
  const groups = new Map<string, Artifact[]>();
  for (const file of matches) {
    const dir = highlight ? "" : file.path.slice(0, file.path.lastIndexOf("/") + 1);
    if (!groups.has(dir)) groups.set(dir, []);
    groups.get(dir)!.push(file);
  }
  return { groups, highlight, matches };
}

// An edit in the other pane should not render up to 1,000 file rows on each keystroke.
const FileList = memo(function FileList({ files, selected, onSelect, filter, onFilter, version }: {
  files: Artifact[]; selected: string; onSelect: (path: string) => void;
  filter: string; onFilter: (value: string) => void; version?: DeliveryVersion;
}) {
  const search = useRef<HTMLInputElement>(null);
  const query = filter.trim().replace(/\\/g, "/").replace(/^\.\//, "");
  const { groups, matches, highlight } = useMemo(() => filterFiles(files, query), [files, query]);
  function focusSearch() {
    search.current?.focus({ preventScroll: true });
    search.current?.scrollIntoView({ block: "nearest" });
  }
  function clear() {
    onFilter("");
    focusSearch();
  }
  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229 ||
        event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const typing = event.target === search.current;
    if (event.key === "Escape") {
      event.preventDefault();
      if (typing) clear();
      else {
        focusSearch();
        search.current?.select();
      }
      return;
    }
    if (typing && event.key === "Enter" && query && matches.length) {
      event.preventDefault();
      onSelect(matches[0].path);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp" &&
        (typing || (event.key !== "Home" && event.key !== "End"))) return;
    // Native <details> owns its open state. Skip collapsed files, including at list boundaries.
    const rows = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(
      ".file-list > .file-row, details[open] > .file-row"));
    const position = rows.indexOf(event.target as HTMLButtonElement);
    if (!rows.length || (!typing && position < 0)) return;
    event.preventDefault();
    if (event.key === "ArrowUp" && position === 0) return focusSearch();
    if (event.key === "Home") rows[0].focus();
    else if (event.key === "End" || (typing && event.key === "ArrowUp")) rows[rows.length - 1].focus();
    else rows[Math.min(position + (event.key === "ArrowUp" ? -1 : 1), rows.length - 1)].focus();
  }
  return (
    <div className="file-sidebar" onKeyDown={navigate}>
      <div className="file-filter">
        <div className="file-query">
          <input type="search" ref={search} aria-label={version ? "筛选版本文件" : "筛选成果文件"}
            placeholder="搜路径，空格分词" title="空格分隔多个关键词，↑ ↓ 浏览，Enter 打开，Esc 清空"
            spellCheck={false} autoComplete="off" autoCapitalize="none" enterKeyHint="search" maxLength={8192}
            value={filter} onChange={event => onFilter(event.target.value)} />
          {filter && <button type="button" aria-label="清空筛选" title="清空筛选 (Esc)" onClick={clear}>
            <Icon name="close" size={16} />
          </button>}
        </div>
        <span role="status">{matches.length}/{files.length}</span>
      </div>
      {!matches.length ? <div className="empty">无匹配文件</div> :
        query && selected && !matches.some(file => file.path === selected) &&
          <div className="file-filter-note">当前打开的文件不在筛选结果中</div>}
      <div className="file-list" key={query}>
        {Array.from(groups, ([dir, items]) => {
          const rows = items.map(file => (
            <button key={file.path} type="button" onClick={() => onSelect(file.path)}
              title={file.path} aria-label={file.path} aria-pressed={selected === file.path} className="file-row">
              <span>{highlight ? file.path.split(highlight).map((part, i) =>
                i % 2 ? <mark key={i}>{part}</mark> : part) : file.path.slice(dir.length)}</span>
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
    </div>
  );
});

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

type Draft = {
  base: ArtifactPreview;
  text: string;
  saving?: boolean;
  unconfirmed?: { text: string; bytes: number; error: string };
};

function isArtifact(file: Artifact) {
  return typeof file?.path === "string" && !!file.path && Number.isSafeInteger(file.size) && file.size >= 0;
}

async function readFiles(projectId: string, version?: DeliveryVersion) {
  const result = await listArtifacts(projectId, version);
  if (!Array.isArray(result?.files) || !result.files.every(isArtifact)) {
    throw new Error("服务器返回的文件列表不完整。");
  }
  return result.files;
}

async function readPreview(projectId: string, path: string, version?: DeliveryVersion) {
  const file = await previewArtifact(projectId, path, version);
  if (!isArtifact(file) || file.path !== path || typeof file.content !== "string" ||
      (file.revision != null && typeof file.revision !== "string")) {
    throw new Error("服务器返回的文件信息与所选文件不符。");
  }
  return file;
}

function matchesSubmission(file: ArtifactPreview, path: string, text: string, bytes: number) {
  return file?.path === path && file.content === text && file.size === bytes &&
    typeof file.revision === "string" && !!file.revision;
}

function downloadDraft(path: string, text: string) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  link.download = "draft-" + path.split("/").pop() + ".txt";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function FilePreview({
  projectId, path, version, canEdit, onSaved, draft, updateDraft, location, focusReview, onBack,
}: Props & {
  location?: SourceLocation;
  focusReview: (node: HTMLParagraphElement | null) => void;
  onBack: () => void;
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
  const [showChanges, setShowChanges] = useState(false);
  const conflict = draft && preview && draft.base.revision !== preview.revision;
  const bytes = useMemo(() => new TextEncoder().encode(draft?.text ?? "").byteLength, [draft?.text]);
  const tooLarge = bytes > 256 * 1024;
  const [saveState, setSaveState] = useState<"idle" | "saved" | "verified">("idle");
  // A previous instance can still be saving this path after A → B → A.
  // Until it settles a GET might return old bytes and a stale revision.
  const waitForWrite = !!draft?.saving && !preview;
  useEffect(() => {
    if (waitForWrite) return;
    let active = true;
    setError("");
    setPreview(undefined);
    setSaveState("idle");
    readPreview(projectId, path, version).then(
      result => { if (active) setPreview(result); },
      e => { if (active) setError(message(e)); },
    );
    return () => { active = false; };
  }, [projectId, path, version?.seq, attempt, waitForWrite]);

  // A lost response can follow a successful write. Only a fresh read of the
  // submitted bytes confirms it. Keep edits made while that read was pending.
  useLayoutEffect(() => {
    if (!draft?.unconfirmed || !preview) return;
    const { text, bytes } = draft.unconfirmed;
    if (!matchesSubmission(preview, path, text, bytes)) return;
    updateDraft(draft.text === text ? undefined : { base: preview, text: draft.text });
    setSaveState("verified");
    onSaved(preview);
  }, [draft, preview, path, updateDraft, onSaved]);

  useEffect(() => {
    if (copyState !== "copied") return;
    const timer = window.setTimeout(() => setCopyState("idle"), 2000);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  useEffect(() => {
    if (saveState === "idle") return;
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
    setSaveState("idle");
    updateDraft({ base: draft.base, text: draft.text, saving: true });
    try {
      const updated = await saveArtifactFile(projectId, path, draft.text, preview.revision);
      if (!matchesSubmission(updated, path, draft.text, bytes)) {
        throw new Error("保存回执与提交的文件不符。");
      }
      setPreview(updated);
      updateDraft();
      setSaveState("saved");
      onSaved(updated);
    } catch (e) {
      setPreview(undefined);
      updateDraft({ ...draft, unconfirmed: { text: draft.text, bytes, error: message(e) } });
      setAttempt(n => n + 1);
    }
  }

  function discard() {
    if (draft && draft.text !== draft.base.content && !window.confirm("放弃这个文件未保存的修改？")) return;
    updateDraft();
  }

  return (
    <div className="file-preview">
      {location && <p className="review-pointer" ref={focusReview} tabIndex={-1}>
        {location.origin === "test" ? "测试报错位置" : "审查位置"}{location.line && " · 第 " + location.line + " 行"}。
        {draft ? "已保留编辑中的草稿，行号可能已变化。" :
          location.origin === "test" ? "显示当前工作区，内容可能与测试时不同。" : "显示当前工作区，内容可能与审查时不同。"}
      </p>}
      <div className="preview-bar" onKeyDown={event => {
        if (event.key === "Escape" && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
          event.preventDefault();
          onBack();
        }
      }}>
        <p className="preview-path" title={path} tabIndex={-1}>{path}</p>
        <div className="actions">
          <button type="button" className="button compact ghost file-return" onClick={onBack}
            title="返回文件列表 (Esc)">
            <Icon name="list" size={15} />返回文件列表
          </button>
          {saveState === "saved" && <span className="subtle" role="status">已保存修改</span>}
          {saveState === "verified" && <span className="subtle" role="status">
            工作区已包含上次提交的内容。{draft && "后续修改尚未保存。"}
          </span>}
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
                setShowChanges(false);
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
      {!preview && !error && <p className="empty" role="status">
        {draft?.unconfirmed ? "正在核对工作区中的文件…" : "读取中…"}
      </p>}
      {draft && <>
        {draft.unconfirmed && !conflict && (preview || error) && <p className="error-note" role="alert">
          未能确认保存，草稿已保留。{draft.unconfirmed.error}
        </p>}
        {conflict && preview && <div className="artifact-conflict">
          <strong role="alert">工作区文件已变化，草稿仍保留。</strong>
          <p>请将需要保留的内容合并到下方草稿。确认后仍需点击「保存文件」才会写入。</p>
          <details><summary>查看编辑前的内容</summary><pre data-wrap="true">{draft.base.content || "（空文件）"}</pre></details>
          <strong>工作区最新内容</strong>
          <pre data-wrap="true" tabIndex={0}>{preview.content || "（空文件）"}</pre>
          <button type="button" className="button compact" disabled={draft.saving}
            onClick={() => updateDraft({ base: preview, text: draft.text })}>
            已核对，继续编辑草稿
          </button>
        </div>}
        {!canEdit && <p className="subtle" role="status">项目运行中，结束后才能保存草稿。</p>}
        <div className="draft-meta">
          <p className={tooLarge ? "error-note" : "subtle"} role="status">
            我的草稿 · {formatSize(bytes)} / 256 KiB{tooLarge && " · 内容过大，请缩减后再保存"}
          </p>
          <button type="button" className="button compact" aria-expanded={showChanges}
            onClick={() => setShowChanges(open => !open)}>
            {showChanges ? "收起改动" : "预览改动"}
          </button>
        </div>
        {showChanges && <DraftDiff original={draft.base.content} text={draft.text} tooLarge={tooLarge} conflict={conflict} />}
        <textarea
          className="artifact-editor"
          aria-label="编辑文件内容"
          value={draft.text.replace(/\r\n/g, "\n")}
          onChange={event => {
            const text = event.target.value;
            // Textareas normalize newlines to LF. Keep CRLF for Windows sources.
            const crlf = draft.base.content.includes("\r\n") && !/(^|[^\r])\n/.test(draft.base.content);
            updateDraft({ ...draft, text: crlf ? text.replace(/\n/g, "\r\n") : text });
          }}
          spellCheck={false}
          disabled={draft.saving}
        />
      </>}
      {preview && !draft && !live && (
        preview.content.length
          ? <SourceViewer content={preview.content} wrap={wrap} initialLine={location?.line} />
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

export default function ProjectArtifacts({ projectId, projectStatus, projectRevision, version, restored, restoring,
  onSave, onDirtyChange, location, focusLocation }: Props & {
  projectRevision?: string; restored?: number; restoring?: boolean;
  onSave?: () => void; onDirtyChange?: (dirty: boolean) => void;
  location?: SourceLocation;
  focusLocation?: boolean;
}) {
  // Keep source code in this project's component only, never in browser storage.
  const [drafts, setDrafts] = useState(() => new Map<string, Draft>());
  const edits = Array.from(drafts.values());
  const saving = edits.some(d => d.saving);
  const dirty = saving || edits.some(d => d.text !== d.base.content);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);

  const [files, setFiles] = useState<Artifact[]>([]);
  const [opened, setOpened] = useState<{ path: string; review?: SourceLocation }>({ path: "" });
  const { path: selected, review } = opened;
  const [fileQuery, setFileQuery] = useState("");
  const grid = useRef<HTMLDivElement>(null);
  const focused = useRef(0);
  function focusReview(node: HTMLParagraphElement | null) {
    if (!node || !review || !focusLocation || focused.current === review.request) return;
    focused.current = review.request;
    node.focus({ preventScroll: true });
    node.scrollIntoView({ block: "center" });
  }
  useLayoutEffect(() => {
    if (!location || version) return;
    setFileQuery("");
    setOpened({ path: location.path, review: location });
  }, [location, version]);
  const selectFile = useCallback((path: string) => setOpened({ path }), []);
  // Reopening the same path moves focus without remounting the editor or rereading the file.
  useLayoutEffect(() => {
    if (!opened.path || opened.review) return;
    const path = grid.current?.querySelector<HTMLElement>(".preview-path");
    path?.focus({ preventScroll: true });
    path?.scrollIntoView({ block: window.matchMedia("(max-width: 680px)").matches ? "start" : "nearest" });
  }, [opened]);
  function returnToFiles() {
    const row = grid.current?.querySelector<HTMLButtonElement>('.file-row[aria-pressed="true"]');
    const folder = row?.closest("details");
    if (folder) folder.open = true;
    // Another filter or a deleted file with a retained draft can hide the current selection.
    const target = row ?? grid.current?.querySelector<HTMLInputElement>(".file-filter input");
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest" });
  }
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const { invalidate, ...zip } = useZipDownload(projectId);
  const zipNoteId = useId();
  const zipNote = restoring ? "正在恢复工作区文件，完成后可下载 ZIP。"
    : saving ? "正在保存工作区文件，完成后可下载 ZIP。"
    : dirty ? "ZIP 仅包含已保存的工作区文件，不含未保存的草稿。" : "";
  // A confirmed write replaces files even when the new bytes have the same length.
  // A save in another window also advances projectRevision. Expire the
  // workspace digest without unmounting an editor that may have local changes.
  useLayoutEffect(invalidate, [invalidate, projectId, projectStatus, projectRevision, revision, restored, restoring, saving, files]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError("");
    readFiles(projectId, version).then(
      files => {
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
          {!version && <button type="button" onClick={zip.download} aria-describedby={zipNote ? zipNoteId : undefined}
            disabled={loading || saving || restoring || zip.busy || !files.length} className="button primary compact">
            {zip.busy ? "打包中…" : "下载 ZIP"}
          </button>}
        </div>
      </div>
      {!version && zipNote && <p className="artifact-note" role="status" id={zipNoteId}>{zipNote}</p>}
      {!version && <LocalPreview projectId={projectId} projectStatus={projectStatus} revision={revision} />}
      {!version && zip.result}
      {error && <p role="alert" className="error-note artifact-note">文件列表加载失败，请刷新文件。{error}</p>}
      {review && !activePath && !loading && !error && <p role="alert" className="error-note artifact-note">
        当前成果文件中找不到{review.origin === "test" ? "测试报错" : "审查"}指向的文件 <code>{review.path}</code>。请核对路径或刷新文件。
      </p>}
      {drafts.size > 0 && <div className="artifact-drafts" role="group" aria-label="编辑中的文件">
        <span>编辑中 · 仅当前页面保留</span>
        {Array.from(drafts, ([path, draft]) => (
          <button type="button" className="button compact" key={path} aria-pressed={selected === path}
            onClick={() => selectFile(path)}>{draft.text !== draft.base.content && "● "}{path}</button>
        ))}
      </div>}
      {loading && <p className="empty" role="status">正在读取成果文件…</p>}
      {!loading && (!error || drafts.size > 0) && (files.length === 0 && !drafts.size ? (
        <p className="empty">暂无可用成果文件</p>
      ) : (
        <div className="artifact-grid" ref={grid}>
          <FileList files={files} selected={activePath} onSelect={selectFile}
            filter={fileQuery} onFilter={setFileQuery} version={version} />
          {activePath ? (
            <FilePreview
              key={JSON.stringify([selected, review?.request])}
              location={review}
              focusReview={focusReview}
              onBack={returnToFiles}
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
