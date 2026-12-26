import { useLayoutEffect, useMemo, useRef, useState } from "react";

export default function SourceViewer({ content, wrap, initialLine }: { content: string; wrap: boolean; initialLine?: number }) {
  const input = useRef<HTMLInputElement>(null);
  const number = useRef<HTMLInputElement>(null);
  const viewport = useRef<HTMLPreElement>(null);
  const marker = useRef<HTMLElement>(null);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [target, setTarget] = useState(initialLine);
  const [jumping, setJumping] = useState(false);
  const starts = useMemo(() => {
    const lines = [0];
    const breaks = /\r\n?|\n/g;
    while (breaks.exec(content)) lines.push(breaks.lastIndex);
    return lines;
  }, [content]);
  const offsets = useMemo(() => {
    if (!query) return [];
    // Escape the literal query and preserve original offsets across Unicode case folds.
    const pattern = new RegExp(query.replace(/[.*+?^$()|[\]{}\\]/g, "\\$&"), "giu");
    const found: number[] = [];
    let match;
    while ((match = pattern.exec(content))) found.push(match.index);
    return found;
  }, [content, query]);
  const current = target ? starts[target - 1] ?? -1 : offsets[index] ?? -1;
  const length = target && current >= 0
    ? content.slice(current, starts[target]).replace(/(?:\r\n?|\n)$/, "").length : query.length;
  const line = useMemo(() => {
    if (target || current < 0) return target;
    const next = starts.findIndex(start => start > current);
    return next === -1 ? starts.length : next;
  }, [target, current, starts]);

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
  }, [current, query, wrap, jumping]);

  function move(step: number) {
    if (offsets.length) setIndex(i => (i + step + offsets.length) % offsets.length);
  }

  return (
    <div className="artifact-source" onKeyDown={event => {
      if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
      const mod = event.metaKey || event.ctrlKey;
      if (mod && event.key.toLowerCase() === "g") {
        event.preventDefault();
        setJumping(true);
        number.current?.select();
      } else if ((mod && event.key.toLowerCase() === "f") || (jumping && event.key === "Escape")) {
        event.preventDefault();
        setJumping(false);
        input.current?.focus();
        input.current?.select();
      } else if (event.key === "Enter" && event.target === input.current) {
        event.preventDefault();
        move(event.shiftKey ? -1 : 1);
      } else if (event.key === "Escape" && (query || target)) {
        event.preventDefault();
        setTarget(undefined);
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
            setTarget(undefined);
            setQuery(event.target.value);
            setIndex(0);
          }} />
        <div className="source-results">
          <span role="status" aria-atomic="true">
            {target ? (current < 0 ? "行号超出范围，共 " + starts.length + " 行" : "第 " + target + " 行 · 共 " + starts.length + " 行")
              : !query ? starts.length + " 行" : !offsets.length ? "无匹配" :
              "第 " + line + " 行 · " + (index + 1) + "/" + offsets.length}
          </span>
          {query && <>
            <button type="button" className="button compact" aria-label="上一处" title="上一处 (Shift+Enter)"
              disabled={offsets.length < 2} onClick={() => move(-1)}>↑</button>
            <button type="button" className="button compact" aria-label="下一处" title="下一处 (Enter)"
              disabled={offsets.length < 2} onClick={() => move(1)}>↓</button>
          </>}
          <button type="button" className="button compact source-jump-toggle" aria-label="跳转到行"
            aria-expanded={jumping} title="跳转到行 (⌘G / Ctrl+G)" onClick={() => setJumping(!jumping)}>行号</button>
        </div>
      </div>
      {jumping && <form className="source-jump" onSubmit={event => {
        event.preventDefault();
        if (!number.current) return;
        setTarget(number.current.valueAsNumber);
        setIndex(0);
        setQuery("");
        setJumping(false);
        viewport.current?.focus({ preventScroll: true });
      }}>
        <input ref={number} type="number" inputMode="numeric" min={1} max={starts.length} required autoFocus
          aria-label="目标行号" placeholder={"1 – " + starts.length} />
        <button className="button compact" type="submit">定位</button>
      </form>}
      <pre ref={viewport} tabIndex={0} data-wrap={wrap} aria-label="文件源码"><code>{current < 0 ? content : <>
        {content.slice(0, current)}
        <mark ref={marker}>{content.slice(current, current + length)}</mark>
        {content.slice(current + length)}
      </>}</code></pre>
    </div>
  );
}
