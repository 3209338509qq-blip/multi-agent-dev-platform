import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Icon from "../components/Icon";
import { literalOffsets } from "./textSearch";
import { EndpointIndex, useEndpoints, type Endpoint } from "./EndpointIndex";
import EndpointComparison from "./EndpointComparison";
import "./Requirement.css";

export default function Requirement({ text, find = "", onReuse, design }: {
  text: string; find?: string; onReuse?: () => void; design?: unknown;
}) {
  const [expanded, setExpanded] = useState(false);
  const [searching, setSearching] = useState(!!find);
  const [query, setQuery] = useState(find);
  const [index, setIndex] = useState(0);
  const [copy, setCopy] = useState("");
  const endpoints = useEndpoints(text);
  const [panel, setPanel] = useState<"index" | "compare">();
  const [following, setFollowing] = useState(false);
  const canCompare = Array.isArray(design) && endpoints.length > 0;
  const linked = following && panel === "compare" && canCompare;
  const input = useRef<HTMLInputElement>(null);
  const open = useRef<HTMLButtonElement>(null);
  const pane = useRef<HTMLParagraphElement>(null);
  const marker = useRef<HTMLElement>(null);
  const foldable = text.length > 180 || text.split("\n", 5).length >= 5;
  const offsets = useMemo(() => searching ? literalOffsets(text, query) : [], [text, query, searching]);
  const selected = index < offsets.length ? index : 0;
  const at = offsets[selected];
  const step = (direction: number) => {
    if (offsets.length > 1) {
      setFollowing(false);
      setIndex((selected + direction + offsets.length) % offsets.length);
    }
  };

  useLayoutEffect(() => {
    const node = pane.current;
    if (!node) return;
    const center = () => {
      const hit = marker.current?.getClientRects()[0];
      node.scrollTop = hit ? node.scrollTop + hit.top - node.getBoundingClientRect().top
        - (node.clientHeight - hit.height) / 2 : 0;
    };
    center();
    if (!searching || at === undefined) return;
    // The same match can move by hundreds of lines after a phone rotates.
    const observer = new ResizeObserver(center);
    observer.observe(node);
    return () => observer.disconnect();
  }, [at, text, query, searching]);

  useEffect(() => {
    if (!copy) return;
    const timer = window.setTimeout(() => setCopy(""), 3000);
    return () => window.clearTimeout(timer);
  }, [copy]);

  async function copyAll() {
    try {
      await navigator.clipboard.writeText(text);
      setCopy("已复制完整需求");
    } catch {
      setCopy("无法写入剪贴板，请手动选择需求文本");
    }
  }

  function close() {
    setFollowing(false);
    setSearching(false);
    requestAnimationFrame(() => open.current?.focus({ preventScroll: true }));
  }

  const follow = useCallback((item?: Endpoint) => {
    setQuery(item?.source ?? "");
    setIndex(item ? Math.max(0, literalOffsets(text, item.source).indexOf(item.start)) : 0);
  }, [text]);

  function locate(item: Endpoint) {
    if (panel === "index") setPanel(undefined);
    setFollowing(panel === "compare");
    setSearching(true);
    follow(item);
    requestAnimationFrame(() => { input.current?.focus(); input.current?.select(); });
  }

  function toggle(next: "index" | "compare") {
    setFollowing(false);
    setPanel(panel === next ? undefined : next);
  }

  return <div className="brief-reader" data-search={searching} onKeyDown={event => {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (event.key === "Escape" && searching) {
      event.preventDefault();
      close();
    } else if (event.key === "Enter" && event.target === input.current) {
      event.preventDefault();
      step(event.shiftKey ? -1 : 1);
    }
  }}>
    {searching && <div className="brief-tools" role="search" aria-label="需求查找">
      <input type="search" ref={input} aria-label="查找需求内容" placeholder="输入关键词"
        autoComplete="off" autoCapitalize="none" spellCheck={false} enterKeyHint="search"
        maxLength={255} value={query} onChange={event => {
          setFollowing(false);
          setQuery(event.target.value);
          setIndex(0);
        }} />
      <span role="status" aria-live="polite">
        {!query ? (linked ? "仅见于设计" : "输入关键词") : offsets.length ? (selected + 1) + " / " + offsets.length : "无匹配"}
      </span>
      <button className="button compact" type="button" aria-label="上一处需求匹配" title="上一处 (Shift+Enter)"
        disabled={offsets.length < 2} onClick={() => step(-1)}>↑</button>
      <button className="button compact" type="button" aria-label="下一处需求匹配" title="下一处 (Enter)"
        disabled={offsets.length < 2} onClick={() => step(1)}>↓</button>
      <button type="button" className="button compact ghost" aria-label="关闭需求查找" onClick={close}>
        <Icon name="close" />
      </button>
    </div>}
    <p ref={pane} id="project-brief" className="requirement" tabIndex={searching ? 0 : undefined}
      data-folded={foldable && !expanded && !searching}>
      {at === undefined ? text : <>{text.slice(0, at)}
        <mark ref={marker}>{text.slice(at, at + query.length)}</mark>{text.slice(at + query.length)}</>}
    </p>
    <div className="brief-actions">
      {foldable && !searching && <button className="brief-toggle" type="button" aria-controls="project-brief"
        aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
        {expanded ? "收起需求" : "展开完整需求"}
      </button>}
      {!searching && <button ref={open} type="button" className="brief-toggle" onClick={() => {
        setSearching(true);
        requestAnimationFrame(() => { input.current?.focus(); input.current?.select(); });
      }}><Icon name="search" size={14} />查找需求</button>}
      <button className="brief-toggle" type="button" onClick={copyAll}>复制需求</button>
      {!!endpoints.length && <button className="brief-toggle" type="button" aria-expanded={panel === "index"}
        onClick={() => toggle("index")}>接口定位 · {endpoints.length}</button>}
      {canCompare && <button className="brief-toggle" type="button" aria-expanded={panel === "compare"}
        onClick={() => toggle("compare")}>接口对照</button>}
      {onReuse && <button className="brief-toggle" type="button" onClick={onReuse}
        title="在新建表单中预览完整需求，保留原项目和草稿"><Icon name="plus" size={14} />复用需求</button>}
      {copy && <span role="status">{copy}</span>}
    </div>
    {panel === "index" && endpoints.length > 0 && <EndpointIndex endpoints={endpoints} onLocate={locate} />}
    {panel === "compare" && canCompare &&
      <EndpointComparison text={text} endpoints={endpoints} design={design} onLocate={locate}
        onFollow={linked ? follow : undefined} onToggleFollow={() => {
          setSearching(true);
          setFollowing(!linked);
        }} />}
  </div>;
}
