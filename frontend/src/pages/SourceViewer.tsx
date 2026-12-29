import { useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { literalOffsets } from "./textSearch";
import "./SourceViewer.css";

const PAGE_SIZE = 5;

// One-based line number. Repeated lookups near the end of a file must stay cheap.
function lineAt(starts: number[], offset: number) {
  let left = 0, right = starts.length;
  while (left < right) {
    const mid = (left + right) >>> 1;
    if (starts[mid] <= offset) left = mid + 1;
    else right = mid;
  }
  return left;
}

function Snippet({ content, starts, offset, length }: {
  content: string; starts: number[]; offset: number; length: number;
}) {
  const line = lineAt(starts, offset);
  const end = offset + length;
  // Slice near this occurrence, even if the entire file is on one line.
  const before = content.slice(Math.max(starts[line - 1], offset - 32), offset).replace(/^[\uDC00-\uDFFF]/, "");
  const after = content.slice(end, Math.min(starts[line] ?? content.length, end + 64))
    .replace(/[\r\n]+$|[\uD800-\uDBFF]$/g, "");
  return <>
    <span className="hit-line">第 {line} 行</span>
    <span className="hit-context">
      <span className="hit-before"><span>{before}</span></span>
      <b>{content.slice(offset, end)}</b>
      <span className="hit-after">{after}</span>
    </span>
  </>;
}

export default function SourceViewer({ content, wrap, initialLine }: { content: string; wrap: boolean; initialLine?: number }) {
  const input = useRef<HTMLInputElement>(null);
  const number = useRef<HTMLInputElement>(null);
  const viewport = useRef<HTMLPreElement>(null);
  const marker = useRef<HTMLElement>(null);
  const activeHit = useRef<HTMLButtonElement>(null);
  const focus = useRef<"hit" | "source" | null>(null);
  const listId = useId();
  const jumpId = useId();
  const [matchCase, setMatchCase] = useState(false);
  const [showList, setShowList] = useState(false);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [target, setTarget] = useState(initialLine);
  const [jumping, setJumping] = useState(false);
  const [invalid, setInvalid] = useState(false);
  const [savedHit, setSavedHit] = useState<{ query: string; index: number; matchCase: boolean }>();
  // A bare CR in a DOM text node occupies no line in <pre>. Keep offsets and
  // CRLF pairs intact, and leave the original clipboard/download data untouched.
  const display = useMemo(() => content.replace(/\r(?!\n)/g, "\n"), [content]);
  const starts = useMemo(() => {
    const lines = [0];
    const breaks = /\r\n?|\n/g;
    while (breaks.exec(content)) lines.push(breaks.lastIndex);
    return lines;
  }, [content]);
  const offsets = useMemo(() => literalOffsets(content, query, matchCase), [content, query, matchCase]);
  const expanded = showList && offsets.length > 0;
  const first = Math.floor(index / PAGE_SIZE) * PAGE_SIZE;
  const last = Math.min(first + PAGE_SIZE, offsets.length);
  const current = target ? starts[target - 1] ?? -1 : offsets[index] ?? -1;
  const length = target && current >= 0
    ? content.slice(current, starts[target]).replace(/(?:\r\n?|\n)$/, "").length : query.length;
  const line = target || lineAt(starts, current);
  const selectedLine = target && current >= 0 ? target : undefined;

  useLayoutEffect(() => {
    if (jumping) number.current?.select();
  }, [jumping]);

  useLayoutEffect(() => {
    if (focus.current === "hit") activeHit.current?.focus();
    if (focus.current === "source") viewport.current?.focus();
    focus.current = null;
    // Move only the code pane. Scrolling the whole document can hide the search controls.
    const pane = viewport.current;
    const hit = marker.current?.getClientRects()[0];
    if (!pane || !hit) return;
    const box = pane.getBoundingClientRect();
    if (hit.top < box.top || hit.bottom > box.bottom)
      pane.scrollTop += hit.top - box.top - (pane.clientHeight - hit.height) / 2;
    if (hit.left < box.left || hit.right > box.right)
      pane.scrollLeft += hit.left - box.left - Math.max(0, (pane.clientWidth - hit.width) / 2);
  }, [current, query, wrap, jumping, expanded, target]);

  function openJump() {
    setShowList(false);
    setInvalid(false);
    setJumping(true);
    if (jumping) number.current?.select();
  }

  function goToLine(next: number) {
    if (next < 1 || next > starts.length || !Number.isInteger(next)) return;
    if (offsets.length) setSavedHit({ query, index, matchCase });
    setTarget(next);
    setQuery("");
    setIndex(0);
    setJumping(false);
    viewport.current?.focus({ preventScroll: true });
  }

  function move(step: number) {
    if (offsets.length) setIndex(i => (i + step + offsets.length) % offsets.length);
  }

  function browse(next: number) {
    if (expanded && next === index) return activeHit.current?.focus();
    focus.current = "hit";
    setJumping(false);
    setShowList(true);
    setIndex(next);
  }

  return (
    <div className="artifact-source" onKeyDown={event => {
      if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
      const mod = event.metaKey || event.ctrlKey;
      if (mod && event.key.toLowerCase() === "g") {
        event.preventDefault();
        openJump();
      } else if (event.target === viewport.current && selectedLine && !jumping && !event.shiftKey &&
          event.altKey && !mod && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
        // Plain arrows still scroll within long, wrapped lines.
        event.preventDefault();
        goToLine(selectedLine + (event.key === "ArrowUp" ? -1 : 1));
      } else if ((mod && event.key.toLowerCase() === "f") || ((jumping || expanded) && event.key === "Escape")) {
        event.preventDefault();
        setJumping(false);
        setShowList(false);
        input.current?.focus();
        input.current?.select();
      } else if (event.key === "ArrowDown" && event.target === input.current && offsets.length && !mod) {
        event.preventDefault();
        browse(index);
      } else if (event.key === "Enter" && event.target === input.current) {
        event.preventDefault();
        move(event.shiftKey ? -1 : 1);
      } else if (event.key === "Escape" && (query || target)) {
        event.preventDefault();
        setShowList(false);
        setTarget(undefined);
        setSavedHit(undefined);
        setQuery("");
        setIndex(0);
        input.current?.focus();
      }
    }}>
      <div className="source-find" role="group" aria-label="源码查找">
        <div className="source-query">
          <input type="search" ref={input} aria-label="查找文件内容" placeholder="查找文件内容…"
            title="⌘F 或 Ctrl+F 查找，Enter 下一处，Shift+Enter 上一处，↓ 查看列表，Esc 关闭或清空"
            spellCheck={false} autoComplete="off" autoCapitalize="none" enterKeyHint="search"
            value={query} maxLength={512} onChange={event => {
              setTarget(undefined);
              setSavedHit(undefined);
              setJumping(false);
              if (!event.target.value) setShowList(false);
              setQuery(event.target.value);
              setIndex(0);
            }} />
          <button className="button compact" type="button" aria-label="区分大小写" title="区分大小写"
            aria-pressed={matchCase} onClick={() => { setMatchCase(!matchCase); setIndex(0); }}>Aa</button>
        </div>
        <div className="source-results">
          <span role="status" aria-atomic="true">
            {target ? (current < 0 ? "行号超出范围，共 " + starts.length + " 行" : "第 " + target + " 行 · 共 " + starts.length + " 行")
              : !query ? starts.length + " 行" : !offsets.length ? "无匹配" :
              "第 " + line + " 行 · " + (index + 1) + "/" + offsets.length}
          </span>
          <div className="source-controls">
            {selectedLine && !jumping && <>
              <button type="button" className="button compact" aria-label="上一行" title="上一行 (Alt+↑)"
                disabled={selectedLine === 1} onClick={() => goToLine(selectedLine - 1)}>↑</button>
              <button type="button" className="button compact" aria-label="下一行" title="下一行 (Alt+↓)"
                disabled={selectedLine === starts.length} onClick={() => goToLine(selectedLine + 1)}>↓</button>
              {savedHit ? <button type="button" className="button compact source-list-toggle" onClick={() => {
                setTarget(undefined);
                setQuery(savedHit.query);
                setMatchCase(savedHit.matchCase);
                setIndex(savedHit.index);
                setSavedHit(undefined);
                input.current?.focus({ preventScroll: true });
              }}>返回匹配</button> : initialLine && initialLine !== selectedLine && initialLine <= starts.length &&
                <button type="button" className="button compact source-list-toggle"
                  onClick={() => goToLine(initialLine)}>返回审查行</button>}
            </>}
            {query && <>
              <button type="button" className="button compact" aria-label="上一处" title="上一处 (Shift+Enter)"
                disabled={offsets.length < 2} onClick={() => move(-1)}>↑</button>
              <button type="button" className="button compact" aria-label="下一处" title="下一处 (Enter)"
                disabled={offsets.length < 2} onClick={() => move(1)}>↓</button>
              <button type="button" className="button compact source-list-toggle" aria-label="匹配列表"
                aria-expanded={expanded} aria-controls={expanded ? listId : undefined} disabled={!offsets.length}
                title="查看匹配位置及上下文" onClick={() => { setJumping(false); setShowList(!expanded); }}>列表</button>
            </>}
            <button type="button" className="button compact source-jump-toggle" aria-label="跳转到行"
              aria-expanded={jumping} aria-controls={jumping ? jumpId : undefined} title="跳转到行 (⌘G / Ctrl+G)"
              onClick={() => jumping ? setJumping(false) : openJump()}>行号</button>
          </div>
        </div>
      </div>
      {expanded && <div className="source-hits" role="group" aria-label="文件内匹配位置" id={listId}>
        <div className="hit-header">
          <span>{first + 1}–{last} / {offsets.length}</span>
          {offsets.length > PAGE_SIZE && <>
            <button type="button" className="button compact" aria-label="上一页匹配" disabled={!first}
              onClick={() => browse(first - PAGE_SIZE)}>上一页</button>
            <button type="button" className="button compact" aria-label="下一页匹配" disabled={last === offsets.length}
              onClick={() => browse(last)}>下一页</button>
          </>}
        </div>
        {offsets.slice(first, last).map((offset, i) => {
          const position = first + i;
          const selected = position === index;
          return <button key={offset} type="button" className="source-hit" ref={selected ? activeHit : null}
            aria-current={selected ? "true" : undefined} tabIndex={selected ? 0 : -1}
            title="↑ ↓ 浏览匹配，Enter 查看源码，Esc 返回查找"
            onClick={() => { focus.current = "source"; setIndex(position); setShowList(false); }}
            onKeyDown={event => {
              if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              const keys: Record<string, number> = { ArrowUp: position - 1, ArrowDown: position + 1,
                PageUp: position - PAGE_SIZE, PageDown: position + PAGE_SIZE, Home: 0, End: offsets.length - 1 };
              const next = keys[event.key];
              if (typeof next !== "number") return;
              event.preventDefault();
              browse(Math.max(0, Math.min(offsets.length - 1, next)));
            }}>
            <Snippet content={content} starts={starts} offset={offset} length={length} />
          </button>;
        })}
      </div>}
      {jumping && <form id={jumpId} className="source-jump" noValidate onSubmit={event => {
        event.preventDefault();
        if (!number.current) return;
        const value = number.current.value.trim();
        if (!/^\d+$/.test(value) || Number(value) < 1 || Number(value) > starts.length) {
          setInvalid(true);
          number.current.select();
          return;
        }
        goToLine(Number(value));
      }}>
        <input ref={number} type="number" min={1} max={starts.length} inputMode="numeric" enterKeyHint="go"
          required autoFocus autoComplete="off"
          aria-label="目标行号" aria-describedby={jumpId + "-hint"} aria-invalid={invalid}
          defaultValue={line && current >= 0 ? line : ""} placeholder={"1 – " + starts.length}
          onChange={() => setInvalid(false)} />
        <button className="button compact primary" type="submit">定位</button>
        <button className="button compact" type="button" onClick={() => goToLine(1)}>首行</button>
        <button className="button compact" type="button" onClick={() => goToLine(starts.length)}>末行</button>
        <span id={jumpId + "-hint"} role={invalid ? "alert" : undefined}>
          {invalid ? "请输入 1 至 " + starts.length + " 的整数" : "共 " + starts.length + " 行 · 定位后用 Alt+↑↓ 逐行查看"}
        </span>
      </form>}
      <pre ref={viewport} tabIndex={0} data-wrap={wrap} aria-label="文件源码"><code>{current < 0 ? display : <>
        {display.slice(0, current)}
        <mark ref={marker}>{display.slice(current, current + length)}</mark>
        {display.slice(current + length)}
      </>}</code></pre>
    </div>
  );
}
