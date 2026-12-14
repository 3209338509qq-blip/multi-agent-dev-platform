import { useCallback, useEffect, useRef, useState } from "react";
import {
  listArtifacts, previewArtifact, downloadArtifacts,
  getPreviewStatus, startPreview, stopPreview,
  type Artifact, type ArtifactPreview, type PreviewStatus,
} from "../api";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export default function ProjectArtifacts({ projectId, projectStatus }: { projectId: string; projectStatus?: string }) {
  const [files, setFiles] = useState<Artifact[]>([]);
  const [preview, setPreview] = useState<ArtifactPreview | null>(null);
  const [viewMode, setViewMode] = useState<"code" | "live">("code");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [copied, setCopied] = useState(false);
  const [fileQuery, setFileQuery] = useState("");
  const [previewSrv, setPreviewSrv] = useState<PreviewStatus | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const request = useRef(0);
  const listRequest = useRef(0);
  const copyTimer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async () => {
    const current = ++listRequest.current;
    ++request.current;
    setPreview(null); setPreviewing(false); setLoading(true); setError(""); setCopied(false); setViewMode("code");
    try {
      const [result, srv] = await Promise.all([
        listArtifacts(projectId),
        getPreviewStatus(projectId).catch(() => null),
      ]);
      if (current === listRequest.current) {
        setFiles(result.files);
        if (srv) setPreviewSrv(srv);
      }
    } catch (e) {
      if (current === listRequest.current) { setFiles([]); setError(String(e)); }
    } finally {
      if (current === listRequest.current) setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void refresh();
    return () => {
      ++request.current;
      ++listRequest.current;
      window.clearTimeout(copyTimer.current);
    };
  }, [refresh]);

  useEffect(() => {
    if (projectStatus === "completed") {
      void refresh();
    }
  }, [projectStatus, refresh]);

  async function select(path: string) {
    const current = ++request.current;
    setPreview(null); setError(""); setPreviewing(true); setCopied(false); setViewMode("code");
    try {
      const result = await previewArtifact(projectId, path);
      if (current === request.current) setPreview(result);
    } catch (e) {
      if (current === request.current) setError(String(e));
    } finally {
      if (current === request.current) setPreviewing(false);
    }
  }

  async function download() {
    setDownloading(true); setError("");
    try { await downloadArtifacts(projectId); }
    catch (e) { setError(String(e)); }
    finally { setDownloading(false); }
  }

  async function copyPreview() {
    if (!preview) return;
    try {
      await navigator.clipboard.writeText(preview.content);
      setCopied(true);
      window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("无法自动写入剪贴板，请手动选中代码复制");
    }
  }

  async function handleStartPreview(mode: "frontend" | "backend") {
    setPreviewBusy(true); setError("");
    try {
      setPreviewSrv(await startPreview(projectId, mode));
    } catch (e) {
      setError(String(e));
    } finally {
      setPreviewBusy(false);
    }
  }

  async function handleStopPreview() {
    setPreviewBusy(true); setError("");
    try {
      const stopped = await stopPreview(projectId);
      setPreviewSrv(prev => ({ ...stopped, available_modes: prev?.available_modes }));
    } catch (e) {
      setError(String(e));
    } finally {
      setPreviewBusy(false);
    }
  }

  const query = fileQuery.trim().toLowerCase();
  const visibleFiles = query ? files.filter(f => f.path.toLowerCase().includes(query)) : files;
  const isHtml = Boolean(preview && /\.html?$/i.test(preview.path));
  const modes = previewSrv?.available_modes ?? [];

  return (
    <section className="panel">
      <div className="section-head artifact-head">
        <h2>成果文件{files.length > 0 ? ` (${files.length})` : ""}</h2>
        <div className="actions">
          {previewSrv?.running && previewSrv.url ? (
            <>
              <a href={previewSrv.url} target="_blank" rel="noreferrer" className="repo-link-pill">
                试跑中（{previewSrv.mode === "backend" ? "后端 API" : "前端"}）↗
              </a>
              <button type="button" onClick={handleStopPreview} disabled={previewBusy} className="button compact">
                {previewBusy ? "停止中…" : "停止试跑"}
              </button>
            </>
          ) : (
            <>
              {modes.includes("frontend") && (
                <button type="button" onClick={() => handleStartPreview("frontend")} disabled={previewBusy} className="button compact">
                  {previewBusy ? "启动中…" : "试跑前端"}
                </button>
              )}
              {modes.includes("backend") && (
                <button type="button" onClick={() => handleStartPreview("backend")} disabled={previewBusy} className="button compact">
                  {previewBusy ? "启动中…" : "试跑后端 API"}
                </button>
              )}
            </>
          )}
          <button onClick={refresh} disabled={loading} className="button compact">{loading ? "加载中…" : "刷新文件"}</button>
          <button onClick={download} disabled={loading || downloading || !files.length} className="button primary compact">{downloading ? "打包中…" : "下载 ZIP"}</button>
        </div>
      </div>
      <p className="artifact-note">运行期间文件可能变化。仅预览 256 KiB 以内的 UTF-8 文本；HTML 文件支持安全沙箱实时渲染。</p>
      {error && <p role="alert" className="error-note artifact-note">{error}</p>}
      <div className="artifact-grid">
        <div className="file-sidebar">
          {files.length > 5 && (
            <div className="file-filter">
              <input
                type="search"
                aria-label="筛选成果文件"
                placeholder="筛选文件路径…"
                value={fileQuery}
                onChange={event => setFileQuery(event.target.value)}
              />
            </div>
          )}
          <div className="file-list">
            {!loading && !files.length && <p className="empty">暂无可用成果文件</p>}
            {!loading && files.length > 0 && !visibleFiles.length && <p className="empty">无匹配文件</p>}
            {visibleFiles.map(file => (
              <button key={file.path} onClick={() => select(file.path)} className="file-row" aria-pressed={preview?.path === file.path}>
                <span>{file.path}</span>
                <small>{formatSize(file.size)}</small>
              </button>
            ))}
          </div>
        </div>
        <div className="file-preview">
          <div className="preview-bar">
            <p className="preview-path subtle">{previewing ? "读取中…" : preview?.path || "选择左侧文件查看源码"}</p>
            <div className="actions">
              {isHtml && (
                <div className="filter-tabs preview-mode-toggle" role="group" aria-label="预览模式">
                  <button type="button" className="filter-tab" aria-pressed={viewMode === "code"} onClick={() => setViewMode("code")}>源码</button>
                  <button type="button" className="filter-tab" aria-pressed={viewMode === "live"} onClick={() => setViewMode("live")}>沙箱预览</button>
                </div>
              )}
              {preview && (
                <button type="button" onClick={copyPreview} className="button compact ghost">
                  {copied ? "已复制" : "复制代码"}
                </button>
              )}
            </div>
          </div>
          {preview && viewMode === "code" && <pre><code>{preview.content}</code></pre>}
          {preview && isHtml && viewMode === "live" && (
            <iframe
              className="sandbox-frame"
              sandbox="allow-scripts"
              title={`预览 ${preview.path}`}
              srcDoc={preview.content}
            />
          )}
        </div>
      </div>
    </section>
  );
}
