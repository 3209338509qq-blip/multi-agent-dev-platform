import { useRef, useState } from "react";
import { downloadProjectReport, fetchProjectReport, type Task } from "../api";
import "./QualityPanel.css";

const states: Record<string, string> = {
  pending: "未执行", running: "执行中", retrying: "重试中",
  blocked: "已阻塞", cancelled: "已取消", failed: "执行失败", success: "执行完成",
};

const asText = (value: unknown) => typeof value === "string" ? value.trim() : "";

function TestResult({ data }: { data: Record<string, unknown> }) {
  const { passed, failed, skipped, total, exit_code, phase, smoke_only, report_valid } = data;
  const counts = [passed, failed, skipped, total];
  const hasCounts = counts.every(n => typeof n === "number" && Number.isInteger(n) && n >= 0);
  const output = asText(data.output);
  return <>
    {(data.sandbox === "docker" || data.sandbox === "local") &&
      <small>执行环境 · {data.sandbox === "docker" ? "Docker 容器" : "本地 Python 虚拟环境"}</small>}
    {phase === "environment" || phase === "install" ? (
      <p>{phase === "environment" ? "环境创建失败" : "依赖安装失败"}，未执行测试。</p>
    ) : <>
      {smoke_only === true && <p className="quality-warning">仅执行基础检查，未运行项目测试。</p>}
      {report_valid === false ? <p className="quality-warning">测试报告缺失或无效。</p>
        : hasCounts ? <div className="quality-counts">
          <span>通过 {String(passed)}</span><span>失败 {String(failed)}</span>
          <span>跳过 {String(skipped)}</span><span>共 {String(total)} 项</span>
        </div> : <p>暂无测试统计</p>}
    </>}
    {typeof exit_code === "number" && <small>退出码 {exit_code}</small>}
    {output && <details className="task-diagnostic">
      <summary>查看测试诊断</summary><pre>{output}</pre>
    </details>}
  </>;
}

const severity = new Map([["high", "高"], ["medium", "中"], ["low", "低"]]);

function ReviewResult({ data }: { data: Record<string, unknown> }) {
  const { verdict, issues } = data;
  const summary = asText(data.summary);
  const report = asText(data.report);
  const list = Array.isArray(issues) ? issues : [];
  const counts = { high: 0, medium: 0, low: 0 };
  for (const item of list) {
    if (item && typeof item === "object") {
      const level = asText((item as Record<string, unknown>).severity);
      if (level === "high" || level === "medium" || level === "low") counts[level] += 1;
    }
  }
  const hasSeverity = counts.high + counts.medium + counts.low > 0;
  return <>
    <strong>{verdict === "APPROVE" ? "审查通过" : verdict === "REQUEST_CHANGES" ? "需要修改" : "暂无审查结论"}</strong>
    {hasSeverity && (
      <div className="quality-counts" aria-label="问题严重度统计">
        {counts.high > 0 && <span className="status-pill" data-status="failed">高 {counts.high}</span>}
        {counts.medium > 0 && <span className="status-pill" data-status="blocked">中 {counts.medium}</span>}
        {counts.low > 0 && <span className="status-pill" data-status="pending">低 {counts.low}</span>}
      </div>
    )}
    {summary && <p>{summary}</p>}
    {list.length > 0 && <details className="task-diagnostic">
      <summary>查看问题（{list.length}）</summary>
      <ol>{list.map((item, index) => {
        const issue = item && typeof item === "object" ? item as Record<string, unknown> : {};
        const level = asText(issue.severity);
        const line = typeof issue.line === "number" ? String(issue.line) : asText(issue.line);
        return <li key={index}>
          {level && <b>[{severity.get(level) ?? level}] </b>}
          <code>{[asText(issue.file), line].filter(Boolean).join(":")}</code>
          <p>{asText(issue.description) || asText(item) || "未提供问题描述"}</p>
          {asText(issue.suggestion) && <p>建议：{asText(issue.suggestion)}</p>}
        </li>;
      })}</ol>
    </details>}
    {report && report !== summary && <details className="task-diagnostic">
      <summary>完整审查报告</summary><pre>{report}</pre>
    </details>}
  </>;
}

export default function QualityPanel({ tasks, projectId }: { tasks: Task[]; projectId?: string }) {
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const copyTimer = useRef<number | undefined>(undefined);

  async function handleExport() {
    if (!projectId) return;
    setBusy(true);
    setError("");
    try {
      await downloadProjectReport(projectId);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleCopy() {
    if (!projectId) return;
    setBusy(true);
    setError("");
    try {
      const md = await fetchProjectReport(projectId);
      await navigator.clipboard.writeText(md);
      setCopied(true);
      window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("无法自动写入剪贴板，请直接点击导出交付报告");
    } finally {
      setBusy(false);
    }
  }

  return <section className="panel" aria-label="质量报告">
    <div className="section-head">
      <h2>质量报告</h2>
      {projectId && (
        <div className="actions">
          <button type="button" onClick={handleCopy} disabled={busy} className="button compact ghost">
            {copied ? "已复制" : "复制报告"}
          </button>
          <button type="button" onClick={handleExport} disabled={busy} className="button compact">
            {busy ? "生成中…" : "导出报告 (.md)"}
          </button>
        </div>
      )}
    </div>
    {error && <p role="alert" className="error-note artifact-note">{error}</p>}
    <div className="quality-grid">
      {(["test", "review"] as const).map(role => {
        const matching = tasks.filter(task => task.agent_role === role);
        const Result = role === "test" ? TestResult : ReviewResult;
        return <div key={role}>
          <h3>{role === "test" ? "自动测试" : "代码审查"}</h3>
          {!matching.length && <p>尚未创建任务</p>}
          {matching.map(task => <div key={task.id} className="quality-result">
            {matching.length > 1 && <strong>{task.title}</strong>}
            <span className="status-pill" data-status={task.status}>{states[task.status] ?? task.status}</span>
            {["success", "failed"].includes(task.status) && <Result data={task.output_data ?? {}} />}
            {task.error && <p className="task-error">{task.error}</p>}
          </div>)}
        </div>;
      })}
    </div>
  </section>;
}
