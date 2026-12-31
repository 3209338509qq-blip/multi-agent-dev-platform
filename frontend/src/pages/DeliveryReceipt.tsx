import { useZipDownload } from "./ZipDownload";
import Icon from "../components/Icon";
import type { DeliveryVersion, Event } from "../api";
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

export function versionFor({ end, number }: ReturnType<typeof runTimeline>[number]): DeliveryVersion | undefined {
  const commit = (end?.payload?.delivery as Evidence | undefined)?.commit;
  if (end?.type !== "project_completed" || !Number.isSafeInteger(end.seq) || end.seq < 1 ||
    typeof commit !== "string" || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i.test(commit)) return;
  return { seq: end.seq, run: number, commit };
}

function Receipt({ projectId, version, data, hasFrontend, onDetails }: {
  projectId: string; version: DeliveryVersion; data: Evidence; hasFrontend: boolean; onDetails: () => void;
}) {
  const { busy, result, download } = useZipDownload(projectId, version);
  return <section className="delivery-receipt" aria-label="本次交付">
    <span className="receipt-icon"><Icon name="box" size={24} /></span>
    <div className="receipt-result">
      <h2>交付快照 · 第 {version.run} 次运行 <code title={version.commit}>{version.commit.slice(0, 10)}</code></h2>
      <div className="receipt-evidence">
        {data.tests ? <TestEvidence test={data.tests} /> : <span>未记录测试结果</span>}
        {data.verdict === "APPROVE" ? <span>{data.review_reused ? "沿用上次审查" : "审查通过"}</span>
          : data.verdict === "REQUEST_CHANGES" ? <span data-kind="failed">审查要求修改</span>
          : <span>{data.verdict === "FILES_CHECKED" ? "仅核对示例文件" : "未记录审查结论"}</span>}
        {Array.isArray(data.files) && <span>{data.files.length ? data.files.length + " 个文件变更" : "源码未变更"}</span>}
      </div>
      {hasFrontend && data.tests?.report_valid && !data.tests.smoke_only &&
        <details className="receipt-scope">
          <summary>仅统计后端用例 · 查看网页自检步骤</summary>
          <ol>
            <li>先核对本次 ZIP 的提交号。在隔离环境中打开可信的交付版本。</li>
            <li>不刷新页面，连续提交两笔不同的数据，检查按钮能否再次使用。</li>
            <li>在慢网下交替操作两个表单。等所有请求结束，确认最新状态仍在，已完成的操作不会重新出现。</li>
            <li>检查错误提示和恢复操作。刷新页面后核对结果，确认没有漏记或重复写入。</li>
          </ol>
        </details>}
    </div>
    <div className="receipt-controls">
      <button type="button" onClick={onDetails}>版本详情 <Icon name="arrow" size={15} /></button>
      <button type="button" onClick={download} disabled={busy} className="receipt-download">
        <Icon name="download" size={16} />{busy ? "正在打包…" : "下载交付 ZIP"}
      </button>
    </div>
    {result}
  </section>;
}

export default function DeliveryReceipt({ projectId, events, hasFrontend, onDetails }: {
  projectId: string; events: Event[]; hasFrontend: boolean; onDetails: () => void;
}) {
  // Never fall back to a prior commit when the latest run is missing its own snapshot.
  const latest = runTimeline(events)[0];
  const version = latest && versionFor(latest);
  if (!version) return null;
  return <Receipt key={version.seq + ":" + version.commit} projectId={projectId} version={version}
    data={latest.end!.payload!.delivery as Evidence} hasFrontend={hasFrontend} onDetails={onDetails} />;
}
