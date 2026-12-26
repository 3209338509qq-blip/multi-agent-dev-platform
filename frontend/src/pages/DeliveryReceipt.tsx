import { useState } from "react";
import Icon from "../components/Icon";
import { downloadArtifacts, type DeliveryVersion, type Event } from "../api";
import { runTimeline } from "./runTimeline";
import "./DeliveryReceipt.css";

export type Evidence = {
  iteration?: number;
  repairs?: number;
  failure?: string;
  tests?: {
    passed?: number; failed?: number; skipped?: number; total?: number; smoke_only?: boolean;
    report_valid?: boolean; sandbox?: string; exit_code?: number; phase?: string; status?: string; reused?: boolean; image_id?: string;
  };
  review_reused?: boolean;
  retest_reason?: "source_changed" | "missing_revision" | "environment_changed";
  verdict?: string;
  commit?: string;
  files?: string[];
};

export function TestEvidence({ test }: { test: NonNullable<Evidence["tests"]> }) {
  const { passed, failed, skipped, total, report_valid, status, exit_code } = test;
  if (status === "blocked" || status === "pending") return <span>未执行测试</span>;
  if (status === "cancelled") return <span>测试已取消</span>;
  if (test.phase === "install") return <span>依赖安装失败，未执行测试</span>;
  if (test.phase === "environment") return <span>环境创建失败，未执行测试</span>;
  if (test.smoke_only) return <span>仅基础检查</span>;
  if (report_valid === false) return <span>测试报告缺失或无效</span>;
  const valid = report_valid && [passed, failed, skipped, total].every(n => Number.isInteger(n) && Number(n) >= 0)
    && Number(passed) + Number(failed) + Number(skipped) === total;
  if (!valid) return <span>{status === "failed" ? "测试未通过，缺少有效统计" : "暂无有效测试统计"}</span>;
  const failedRun = status === "failed" || !!failed || (exit_code !== undefined && exit_code !== 0);
  const label = failedRun ? "测试未通过" : !passed ? "无通过用例"
    : status === "success" ? "测试通过" : "通过用例";
  return <span data-kind={failedRun || !passed ? "failed" : undefined}>
    {test.reused && "沿用上次结果 · "}{label} {passed} / {total}
    {!!failed && ` · 失败 ${failed}`}{!!skipped && ` · 跳过 ${skipped}`}
    {!!exit_code && ` · 退出码 ${exit_code}`}
  </span>;
}

export function errorMessage(error: unknown) {
  if (error instanceof DOMException && error.name === "TimeoutError") return "请求超时，请重试。";
  return error instanceof Error ? error.message : "请检查网络后重试。";
}

export function versionFor({ end, number }: ReturnType<typeof runTimeline>[number]): DeliveryVersion | undefined {
  const commit = (end?.payload?.delivery as Evidence | undefined)?.commit;
  if (end?.type !== "project_completed" || !Number.isSafeInteger(end.seq) || end.seq < 1 ||
    typeof commit !== "string" || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(commit)) return;
  return { seq: end.seq, run: number, commit };
}

export function useVersionDownload(projectId: string, version: DeliveryVersion) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function download() {
    setBusy(true);
    setError("");
    try {
      await downloadArtifacts(projectId, version);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, download };
}

function Receipt({ projectId, version, data, onDetails }: {
  projectId: string; version: DeliveryVersion; data: Evidence; onDetails: () => void;
}) {
  const { busy, error, download } = useVersionDownload(projectId, version);
  return <section className="delivery-receipt" aria-label="本次交付">
    <span className="receipt-icon"><Icon name="box" size={24} /></span>
    <div className="receipt-result">
      <h2>交付快照 · 第 {version.run} 次运行 <code title={version.commit}>{version.commit.slice(0, 10)}</code></h2>
      <div className="receipt-evidence">
        {data.tests ? <TestEvidence test={data.tests} /> : <span>未记录测试结果</span>}
        {data.verdict === "APPROVE" ? <span>{data.review_reused ? "沿用上次审查" : "审查通过"}</span>
          : data.verdict === "REQUEST_CHANGES" ? <span data-kind="failed">审查要求修改</span> : <span>未记录审查结论</span>}
        {Array.isArray(data.files) && <span>{data.files.length ? data.files.length + " 个文件变更" : "源码未变更"}</span>}
      </div>
    </div>
    <div className="receipt-controls">
      <button type="button" onClick={onDetails}>版本详情 <Icon name="arrow" size={15} /></button>
      <button type="button" onClick={download} disabled={busy} className="receipt-download">
        <Icon name="download" size={16} />{busy ? "正在打包…" : "下载交付 ZIP"}
      </button>
    </div>
    {error && <p role="alert">版本下载失败。{error}</p>}
  </section>;
}

export default function DeliveryReceipt({ projectId, events, onDetails }: {
  projectId: string; events: Event[]; onDetails: () => void;
}) {
  // Never fall back to a prior commit when the latest run is missing its own snapshot.
  const latest = runTimeline(events)[0];
  const version = latest && versionFor(latest);
  if (!version) return null;
  return <Receipt key={version.seq} projectId={projectId} version={version}
    data={latest.end!.payload!.delivery as Evidence} onDetails={onDetails} />;
}
