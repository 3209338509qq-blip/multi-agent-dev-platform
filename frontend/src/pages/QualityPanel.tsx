import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { downloadProjectReport, errorMessage, fetchProjectReport, type Task } from "../api";
import Icon from "../components/Icon";
import { escapeSearch } from "./textSearch";
import "./QualityPanel.css";

const states: Record<string, string> = {
  pending: "未执行", running: "执行中", retrying: "重试中",
  blocked: "已阻塞", cancelled: "已取消", failed: "执行失败", success: "执行完成",
};

const asText = (value: unknown) => typeof value === "string" ? value.trim() : "";

function TestConflict({ output, requirement }: { output: string; requirement?: string }) {
  // The pytest log is truncated. Its summary is a set of hints, never the test count.
  // Keep parameter suffixes and render only text, without turning it into arbitrary links.
  const cases = new Map<string, string>();
  for (const raw of output.slice(-8192).split(/\r?\n/)) {
    const match = /^(?:FAILED|ERROR) ([\p{L}\p{M}\p{N}._/-]+\.py)::(.+)$/u.exec(raw);
    if (!match || !sourcePath(match[1])) continue;
    const name = match[2].split(" - ", 1)[0].trim();
    if (name) cases.set(match[1] + "::" + name, name);
    if (cases.size === 8) break;
  }
  return <section className="test-conflict" aria-label="测试与需求核对">
    <strong>自动修复已停止</strong>
    <p>测试预期可能与需求冲突。本轮调试没有修改文件。请先核对请求参数、操作顺序和预期结果，再检查对应代码。</p>
    {!!cases.size && <>
      <small>日志中的失败用例节选</small>
      <ul>{[...cases].map(([id, name]) => <li key={id}><code>{name}</code></li>)}</ul>
    </>}
    {requirement?.trim() && <details>
      <summary>对照原始需求</summary>
      <p tabIndex={0} role="region" aria-label="原始需求内容">{requirement}</p>
    </details>}
  </section>;
}

function TestResult({ data, onLocate }: { data: Record<string, unknown>; onLocate?: Locate }) {
  const { passed, failed, skipped, total, exit_code, phase, smoke_only, report_valid } = data;
  const counts = [passed, failed, skipped, total];
  const valid = report_valid === true && counts.every(n => typeof n === "number" && Number.isSafeInteger(n) && n >= 0)
    && Number(passed) + Number(failed) + Number(skipped) === total;
  const output = asText(data.output);
  const targets = onLocate && valid && Number(failed) > 0 ? pytestLocations(output) : [];
  const fixture = valid && Number(failed) > 0 && /^E\s+fixture '([a-zA-Z_]\w{0,63})' not found\s*$/m.exec(output);
  return <>
    {(data.sandbox === "docker" || data.sandbox === "local") &&
      <small>执行环境 · {data.sandbox === "docker" ? "Docker 容器" : "本地 Python 虚拟环境"}</small>}
    {phase === "environment" || phase === "install" ? (
      <p>{phase === "environment" ? "环境创建失败" : "依赖安装失败"}，未执行测试。</p>
    ) : smoke_only === true ? <p className="quality-warning">仅执行基础检查，未运行项目测试。</p>
      : valid ? <div className="quality-counts">
        <span>通过 {String(passed)}</span><span>失败 {String(failed)}</span>
        <span>跳过 {String(skipped)}</span><span>共 {String(total)} 项</span>
      </div> : report_valid === undefined && counts.every(n => n === undefined)
        ? <p>暂无测试统计</p> : <p className="quality-warning">测试报告缺失或无效。</p>}
    {typeof exit_code === "number" && <small>退出码 {exit_code}</small>}
    {fixture && <p className="quality-warning">
      找不到测试夹具 <code>{fixture[1]}</code>。请核对测试函数的参数名与 pytest 夹具的注册名。
    </p>}
    {targets.length > 0 && <div className="pytest-locations" role="group" aria-label="测试报错位置">
      {/\bKeyError:\s*\d+\s*$/m.test(output) && <p className="quality-warning">
        检测到数字键 KeyError。若此处读取 JSON，请核对对象的字段名和数组下标。
      </p>}
      {targets.map(({ path, line, label }) => <button key={label} type="button" className="button compact"
        onClick={() => onLocate?.(path, line, "test")}>
        定位报错 · {label}
      </button>)}
    </div>}
    {output && <details className="task-diagnostic">
      <summary>查看测试诊断</summary><pre>{output}</pre>
    </details>}
  </>;
}

type Locate = (path: string, line?: number, origin?: "test" | "review") => void;
const severity = new Map([["high", "高"], ["medium", "中"], ["low", "低"], ["other", "其他"]]);

// Review excerpts use paths relative to src/. The file browser checks the
// exact workspace inventory before opening a file.
function sourcePath(file: string) {
  const path = file.replace(/^\.\//, "");
  if (/[\\:?#\x00-\x1f\x7f]/.test(path) || path.startsWith("~") ||
      path.split("/").some(part => !part || part.startsWith("."))) return "";
  return /^(frontend|backend)\//.test(path) ? "src/" + path : path;
}

// Treat pytest output as untrusted text. Only relative Python paths can
// become in-app targets. The artifact viewer still checks the file index.
function pytestLocations(output: string) {
  const rows = new Map<string, { path: string; line: number; label: string }>();
  for (const raw of output.split(/\r?\n/)) {
    const line = raw.trimStart();
    const match = /^([\p{L}\p{M}\p{N}._/-]+\.py):([1-9]\d{0,6}):(?:\s|$)/u.exec(line) ??
      /^file ([\p{L}\p{M}\p{N}._/-]+\.py), line ([1-9]\d{0,6})\s*$/u.exec(line);
    if (!match) continue;
    const file = sourcePath(match[1]);
    if (!file || (file.startsWith("src/") && !file.startsWith("src/backend/"))) continue;
    const relative = file.replace(/^src\/backend\//, "");
    const label = relative + ":" + match[2];
    rows.set(label, { path: "src/backend/" + relative, line: Number(match[2]), label });
    if (rows.size === 6) break;
  }
  return [...rows.values()];
}

function firstLine(line: string) {
  const range = /^L?([1-9]\d*)(?:\s*[-–—]\s*L?([1-9]\d*))?$/i.exec(line);
  if (!range) return;
  const start = Number(range[1]), end = Number(range[2] ?? start);
  if (Number.isSafeInteger(start) && Number.isSafeInteger(end) && start <= end) return start;
}

function reviewIssue(item: unknown, index: number) {
  const issue = item && typeof item === "object" ? item as Record<string, unknown> : {};
  const label = asText(issue.severity);
  const level = severity.has(label.toLowerCase()) ? label.toLowerCase() : "other";
  const file = asText(issue.file);
  const line = typeof issue.line === "number" ? String(issue.line) : asText(issue.line);
  const description = asText(issue.description) || asText(item) || "未提供问题描述";
  const suggestion = asText(issue.suggestion);
  const location = [file, line].filter(Boolean).join(":");
  return { index, level, label, location, path: sourcePath(file), line: firstLine(line), description, suggestion,
    search: [location, description, suggestion].join(" ").toLowerCase() };
}

const REVIEW_PAGE_SIZE = 16;

function ReviewIssues({ issues, onLocate }: { issues: unknown[]; onLocate?: Locate }) {
  const rows = useMemo(() => issues.map(reviewIssue), [issues]);
  const paths = useMemo(() => [...new Set(rows.map(row => row.path).filter(Boolean))].sort(), [rows]);
  const [level, setLevel] = useState("");
  const [file, setFile] = useState("");
  const [page, setPage] = useState(0);
  const [query, setQuery] = useState("");
  const details = useRef<HTMLDetailsElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const first = useRef<HTMLLIElement>(null);
  const terms = [...new Set(query.toLowerCase().split(/\s+/).filter(Boolean))];
  const pattern = terms.length ? new RegExp("(" + terms.map(escapeSearch).join("|") + ")", "giu") : null;
  const highlight = (text: string) => pattern ? text.split(pattern).map((part, i) =>
    i % 2 ? <mark key={i}>{part}</mark> : part) : text;
  const selected = paths.length > 1 && paths.includes(file) ? file : "";
  const activeLevel = rows.some(row => row.level === level) ? level : "";
  const shown = rows.filter(row => (!activeLevel || row.level === activeLevel) && (!selected || row.path === selected)
    && terms.every(term => row.search.includes(term)));
  const last = Math.max(0, Math.ceil(shown.length / REVIEW_PAGE_SIZE) - 1);
  const current = Math.min(page, last);
  const start = current * REVIEW_PAGE_SIZE;
  const visible = shown.slice(start, start + REVIEW_PAGE_SIZE);
  const focusResult = useRef(false);
  useLayoutEffect(() => {
    if (focusResult.current) first.current?.focus();
    focusResult.current = false;
  }, [current]);
  function jump(next: number) {
    focusResult.current = true;
    setPage(next);
  }
  return <>
    <div className="review-filters" role="group" aria-label="问题严重度统计">
      {[["", "全部"], ...severity].map(([key, title]) => {
        const count = key ? rows.filter(row => row.level === key).length : rows.length;
        return count > 0 && <button key={key} type="button" data-level={key} aria-pressed={key === activeLevel}
          onClick={() => {
            setLevel(key);
            setPage(0);
            if (details.current) details.current.open = true;
          }}>{title} {count}</button>;
      })}
    </div>
    <details className="task-diagnostic review-issues" ref={details}>
      <summary>查看问题（{issues.length}）</summary>
      {paths.length > 1 && <select aria-label="按文件筛选审查问题" value={selected}
        onChange={e => { setFile(e.target.value); setPage(0); }}>
        <option value="">全部文件</option>
        {paths.map(path => <option key={path}>{path}</option>)}
      </select>}
      <input type="search" className="search-input" ref={input} aria-label="搜索审查问题" maxLength={128}
        placeholder="搜索文件、描述或建议" value={query} onChange={e => { setQuery(e.target.value); setPage(0); }}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
          if (e.key === "Enter") first.current?.focus();
          else if (e.key === "PageDown" && current < last) setPage(current + 1);
          else if (e.key === "PageUp" && current > 0) setPage(current - 1);
          else return;
          e.preventDefault();
        }} />
      <small>空格组合关键词，回车定位本页首项</small>
      <div className="review-matches">
        <span role="status">{shown.length ? `匹配 ${shown.length} / ${issues.length} 项` : "没有匹配的问题"}
          {last > 0 && ` · 第 ${current + 1} / ${last + 1} 页`}</span>
        {(query || activeLevel || selected) && <button type="button" className="button compact" onClick={() => {
          setLevel(""); setFile(""); setPage(0); setQuery(""); input.current?.focus();
        }}>清空筛选</button>}
      </div>
      {last > 0 && <div className="review-pages">
        <button type="button" className="button compact" disabled={!current} onClick={() => jump(current - 1)}>上一页</button>
        <button type="button" className="button compact" disabled={current === last} onClick={() => jump(current + 1)}>下一页</button>
      </div>}
      <ol onKeyDown={e => {
        if (e.key === "Escape") input.current?.focus();
      }}>{visible.map((row, index) => <li key={row.index} ref={index === 0 ? first : undefined}
        tabIndex={-1} value={row.index + 1}>
        <div className="review-location">
          <b data-level={row.level}>{row.level === "other" ? row.label || "未分级" : severity.get(row.level)}</b>
          {row.location && <code>{highlight(row.location)}</code>}
          {onLocate && row.path && <button type="button" className="button compact"
            aria-label={`查看源码 · ${row.location}`} onClick={() => onLocate(row.path, row.line)}>
            查看源码 <Icon name="arrow" size={14} />
          </button>}
        </div>
        <p>{highlight(row.description)}</p>
        {row.suggestion && <p className="review-suggestion">建议：{highlight(row.suggestion)}</p>}
      </li>)}</ol>
      {visible.length > 5 && <button type="button" className="button compact"
        onClick={() => input.current?.focus()}>回到筛选</button>}
    </details>
  </>;
}

function ReviewResult({ data, onLocate }: { data: Record<string, unknown>; onLocate?: Locate }) {
  const { verdict, issues } = data;
  const summary = asText(data.summary);
  const report = asText(data.report);
  const list = Array.isArray(issues) ? issues : [];
  return <>
    <strong>{verdict === "APPROVE" ? "审查通过" : verdict === "REQUEST_CHANGES" ? "需要修改"
      : verdict === "FILES_CHECKED" ? "仅核对示例文件" : "暂无审查结论"}</strong>
    {summary && <p>{summary}</p>}
    {list.length > 0 && <ReviewIssues issues={list} onLocate={onLocate} />}
    {report && report !== summary && <details className="task-diagnostic">
      <summary>完整审查报告</summary><pre>{report}</pre>
    </details>}
  </>;
}

type ReportState =
  | { phase: "idle" | "copy" | "export" | "copied" }
  | { phase: "error"; message: string }
  | { phase: "manual"; markdown: string };

function ReportHeader({ projectId }: { projectId?: string }) {
  const [state, setState] = useState<ReportState>({ phase: "idle" });
  const request = useRef(0);
  const manual = useRef<HTMLTextAreaElement>(null);
  const copyButton = useRef<HTMLButtonElement>(null);
  const busy = state.phase === "copy" || state.phase === "export";

  useLayoutEffect(() => () => { request.current++; }, []);

  useLayoutEffect(() => {
    if (state.phase !== "copy" && state.phase !== "copied") return;
    function onVisibilityChange() {
      if (!document.hidden) return;
      request.current++;
      setState({ phase: "idle" });
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    const timer = state.phase === "copied" ? window.setTimeout(() => setState({ phase: "idle" }), 2000) : undefined;
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [state.phase]);

  async function handleReport(action: "copy" | "export") {
    if (!projectId) return;
    const id = ++request.current;
    setState({ phase: action });
    let markdown: string;
    try {
      markdown = await fetchProjectReport(projectId);
      if (id !== request.current) return;
      if (action === "export") {
        downloadProjectReport(projectId, markdown);
        setState({ phase: "idle" });
        return;
      }
    } catch (err) {
      if (id === request.current) {
        const reason = action === "copy" ? "读取报告失败" : "导出报告失败";
        setState({ phase: "error", message: reason + "，" + errorMessage(err) });
      }
      return;
    }
    // Check before the write itself. Ignoring a late result cannot restore the clipboard.
    if (document.hidden) {
      setState({ phase: "idle" });
      return;
    }
    try {
      await navigator.clipboard.writeText(markdown);
      if (id === request.current) setState({ phase: "copied" });
    } catch {
      if (id === request.current) setState({ phase: "manual", markdown });
    }
  }

  return <>
    <div className="section-head">
      <h2>质量报告</h2>
      {projectId && (
        <div className="actions">
          <button type="button" ref={copyButton} onClick={() => handleReport("copy")} disabled={busy}
            aria-live="polite" className="button compact ghost">
            {state.phase === "copied" ? "已复制" : state.phase === "copy" ? "读取中…" : "复制报告"}
          </button>
          <button type="button" onClick={() => handleReport("export")} disabled={busy} className="button compact">
            {state.phase === "export" ? "生成中…" : "导出报告 (.md)"}
          </button>
        </div>
      )}
    </div>
    {state.phase === "error" && <p role="alert" className="error-note artifact-note">{state.message}</p>}
    {state.phase === "manual" && <div className="report-manual">
      <p role="alert">无法自动写入剪贴板。请选中下方报告手动复制，或导出 Markdown 文件。</p>
      <div className="actions">
        <button type="button" className="button compact" onClick={() => {
          manual.current?.focus();
          manual.current?.select();
        }}>全选报告</button>
        <button type="button" className="button compact ghost" onClick={() => {
          setState({ phase: "idle" });
          copyButton.current?.focus();
        }}>收起原文</button>
      </div>
      <textarea ref={manual} aria-label="报告原文" readOnly rows={6} value={state.markdown} />
    </div>}
  </>;
}

export default function QualityPanel({ tasks, projectId, revision, onLocate, requirement }: {
  tasks: Task[]; projectId?: string; revision: string; onLocate?: Locate; requirement?: string;
}) {
  return <section className="panel quality-panel" aria-label="质量报告">
    {/* The review filters stay mounted on file navigation. Report actions belong to one visible revision. */}
    <ReportHeader key={JSON.stringify([projectId, revision])} projectId={projectId} />
    {tasks.some(task => task.agent_role === "frontend") && <p className="subtle">
      自动测试统计后端用例。网页交互需另行验证，请用交付版本检查连续操作、错误恢复和刷新后的结果。
    </p>}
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
            {role === "test" && task.status === "failed" && task.output_data?.repair_blocked === "test_conflict" &&
              <TestConflict output={asText(task.output_data.output)} requirement={requirement} />}
            {["success", "failed"].includes(task.status) && <Result data={task.output_data ?? {}} onLocate={onLocate} />}
            {task.error && <p className="task-error">{task.error}</p>}
          </div>)}
        </div>;
      })}
    </div>
  </section>;
}
