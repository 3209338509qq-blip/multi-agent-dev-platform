import { useCallback, useLayoutEffect, useRef, useState } from "react";
import Icon from "../components/Icon";
import { downloadArtifacts, errorMessage, type DeliveryVersion, type ZipCheck } from "../api";
import "./ZipDownload.css";

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

function ZipResult({ check }: { check: ZipCheck }) {
  const [feedback, setFeedback] = useState("");
  const { sha256, unchecked, bytes } = check;
  async function copy(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setFeedback("已复制");
    } catch {
      setFeedback("请选中校验值手动复制");
    }
  }
  return <div className="zip-result" role="status">
    <span><Icon name={sha256 ? "delivered" : "warning"} size={16} />
      {sha256 ? "已核对 ZIP" : "ZIP 未校验"} · {formatSize(bytes)}
    </span>
    {sha256 ? <>
      <code aria-label="SHA-256">{sha256}</code>
      <button type="button" onClick={() => copy(sha256)}>复制 SHA-256</button>
      {feedback && <span>{feedback}</span>}
    </> : <span>{unchecked}</span>}
  </div>;
}

export function useZipDownload(projectId: string, version?: DeliveryVersion) {
  const [state, setState] = useState<"busy" | ZipCheck | { error: string }>();
  const pending = useRef<AbortController | null>(null);
  const invalidate = useCallback(() => {
    pending.current?.abort();
    pending.current = null;
    setState(undefined);
  }, []);
  useLayoutEffect(() => () => pending.current?.abort(), []);

  async function download() {
    if (pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setState("busy");
    try {
      const check = await downloadArtifacts(projectId, version, undefined, request.signal);
      if (!request.signal.aborted) setState(check);
    } catch (err) {
      if (!request.signal.aborted) setState({ error: errorMessage(err) });
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }
  const result = !state || state === "busy" ? null : "error" in state
    ? <p role="alert" className="zip-error">{version ? "版本下载失败。" : "下载失败。"}{state.error}</p>
    : <ZipResult check={state} />;
  return { busy: state === "busy", download, result, invalidate };
}
