import { useEffect, useRef, useState } from "react";
import { listArtifacts, previewArtifact, downloadArtifacts, type Artifact, type ArtifactPreview } from "../api";

export default function ProjectArtifacts({ projectId }: { projectId: string }) {
  const [files, setFiles] = useState<Artifact[]>([]);
  const [preview, setPreview] = useState<ArtifactPreview | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const request = useRef(0);
  const listRequest = useRef(0);
  async function refresh() {
    const current = ++listRequest.current;
    ++request.current;
    setPreview(null); setPreviewing(false); setLoading(true); setError("");
    try {
      const result = await listArtifacts(projectId);
      if (current === listRequest.current) setFiles(result.files);
    } catch (e) {
      if (current === listRequest.current) { setFiles([]); setError(String(e)); }
    } finally { if (current === listRequest.current) setLoading(false); }
  }
  useEffect(() => {
    refresh();
    return () => { ++request.current; ++listRequest.current; };
  }, [projectId]);
  async function select(path: string) {
    const current = ++request.current;
    setPreview(null); setError(""); setPreviewing(true);
    try {
      const result = await previewArtifact(projectId, path);
      if (current === request.current) setPreview(result);
    } catch (e) { if (current === request.current) setError(String(e)); }
    finally { if (current === request.current) setPreviewing(false); }
  }
  async function download() {
    setDownloading(true); setError("");
    try { await downloadArtifacts(projectId); }
    catch (e) { setError(String(e)); }
    finally { setDownloading(false); }
  }
  return <section className="panel">
    <div className="section-head artifact-head">
      <h2>成果文件</h2>
      <div className="actions">
        <button onClick={refresh} disabled={loading} className="button compact">{loading ? "加载中…" : "刷新文件"}</button>
        <button onClick={download} disabled={loading || downloading || !files.length} className="button primary compact">{downloading ? "打包中…" : "下载 ZIP"}</button>
      </div>
    </div>
    <p className="artifact-note">运行期间文件可能变化。仅预览 256 KiB 以内的 UTF-8 文本。</p>
    {error && <p role="alert" className="error-note artifact-note">{error}</p>}
    <div className="artifact-grid">
      <div className="file-list">
        {!loading && !files.length && <p className="empty">暂无可用成果文件</p>}
        {files.map(file => <button key={file.path} onClick={() => select(file.path)} className="file-row" aria-pressed={preview?.path === file.path}>
          <span>{file.path}</span><small>{file.size} B</small>
        </button>)}
      </div>
      <div className="file-preview">
        <p className="subtle">{previewing ? "读取中…" : preview?.path || "选择文件查看代码"}</p>
        {preview && <pre><code>{preview.content}</code></pre>}
      </div>
    </div>
  </section>;
}
