import { useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import "./EndpointIndex.css";

export type Endpoint = { method: string; path: string; source: string; start: number };
type Location = Pick<Endpoint, "source" | "start"> & { line: number };
type Entry = Endpoint & { locations?: Location[] };

const PAGE = 24;
const methods = new Set(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]);
const apiPath = /^\/api\/[A-Za-z0-9{}_.:/~-]+$/i;
export function designRoute(method: unknown, path: unknown) {
  if (typeof method !== "string" || typeof path !== "string") return;
  const verb = method.trim().toUpperCase(), route = path.trim().split(/[?#]/, 1)[0];
  if (methods.has(verb) && route.length <= 255 && apiPath.test(route)) return verb + " " + route;
}
const syntax = /(?<![/?=&#])\b([a-z]{3,7})(`|\*\*)?(?:[ \t]*\|[ \t]*|[ \t]+)(`|\*\*)?(\/api\/[A-Za-z0-9{}_.:/~-]+)/gi;

// Accept bare pairs, separate Markdown code spans and adjacent table cells.
// Keep only the verb and route in the index, never the query or fragment.
export function useEndpoints(text: string) {
  return useMemo(() => {
    const found = new Map<string, Endpoint & { locations: Location[] }>();
    let scanned = 0, line = 1;
    for (const match of text.matchAll(syntax)) {
      const [, verb, afterVerb, beforePath, rawPath] = match;
      const method = verb.toUpperCase();
      if (!methods.has(method) || rawPath.length > 255) continue;
      const path = rawPath.replace(/[.:]+$/, "");
      let start = match.index;
      let end = start + match[0].length - rawPath.length + path.length;
      if (afterVerb && text.slice(start - afterVerb.length, start) === afterVerb) start -= afterVerb.length;
      if (beforePath && text.startsWith(beforePath, end)) end += beforePath.length;
      if (path.length <= 5 || end - start > 255) continue;
      // Count each newline once, retaining raw UTF-16 offsets for both the reader and editor.
      for (; scanned < start; scanned++) {
        if (text[scanned] === "\n" || (text[scanned] === "\r" && text[scanned + 1] !== "\n")) line++;
      }
      const source = text.slice(start, end);
      const key = method + " " + path;
      const item = found.get(key);
      if (item) item.locations.push({ source, start, line });
      else found.set(key, { method, path, source, start, locations: [{ source, start, line }] });
    }
    return Array.from(found.values());
  }, [text]);
}

type Props = { endpoints: Entry[]; onLocate: (endpoint: Endpoint) => void; disabled?: boolean };

function Occurrences({ item, onLocate, disabled }: Omit<Props, "endpoints"> & { item: Entry }) {
  const [offset, setOffset] = useState(0);
  const positions = item.locations;
  if (!positions || positions.length < 2) return null;
  // Keep the native picker bounded even when a long document repeats one route.
  const start = offset < positions.length ? offset : 0;
  return <select value="" disabled={disabled} aria-label={"按行定位 " + item.method + " " + item.path}
    title="选择原文位置" onChange={event => {
      const value = event.target.value;
      if (value === "more") return setOffset(start + PAGE);
      if (value === "back") return setOffset(start - PAGE);
      const { source, start: index } = positions[Number(value)];
      onLocate({ method: item.method, path: item.path, source, start: index });
    }}>
    <option value="" disabled>{positions.length} 处</option>
    {start > 0 && <option value="back">上一页</option>}
    {positions.slice(start, start + PAGE).map(({ line }, i) =>
      <option key={start + i} value={start + i}>第 {start + i + 1} 处 · 第 {line} 行</option>)}
    {positions.length > start + PAGE && <option value="more">下一页</option>}
  </select>;
}

export function EndpointIndex({ endpoints, onLocate, disabled }: Props) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(PAGE);
  const filter = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const focusNext = useRef(false);
  const matches = useMemo(() => {
    const original = query.trim().split(/\s+/).filter(Boolean);
    const terms = original.map(term => term.toUpperCase());
    if (!terms.length) return endpoints;
    const rows = endpoints.filter(({ method, path }) => {
      const route = path.toUpperCase();
      return terms.every(term => methods.has(term) ? method === term : method.includes(term) || route.includes(term));
    });
    // The verb is case insensitive, but /api/Seat and /api/seat may be
    // different resources. Prefer the typed route before the folded fallback.
    const route = original.length === 2 && methods.has(terms[0]) ? original[1] : original.join(" ");
    let exact = rows.findIndex(({ path }) => path === route);
    if (exact < 0) {
      const folded = route.toUpperCase();
      exact = rows.findIndex(({ path }) => path.toUpperCase() === folded);
    }
    if (exact > 0) rows.unshift(...rows.splice(exact, 1));
    return rows;
  }, [query, endpoints]);

  useLayoutEffect(() => { setQuery(""); }, [endpoints]);
  useLayoutEffect(() => {
    setLimit(PAGE);
    if (list.current) list.current.scrollTop = 0;
  }, [endpoints, query]);
  useLayoutEffect(() => {
    if (focusNext.current) list.current?.querySelectorAll<HTMLButtonElement>(".endpoint-jump")[limit - PAGE]?.focus();
    focusNext.current = false;
  }, [limit]);

  function navigate(event: KeyboardEvent<HTMLDivElement>) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    const typing = event.target === filter.current;
    if (typing && event.key === "Enter") {
      // In the creator this is inside the project form. Even a miss must not submit it.
      event.preventDefault();
      if (matches[0] && !disabled) onLocate(matches[0]);
      return;
    }
    if (!typing && !(event.target instanceof HTMLElement && event.target.matches(".endpoint-jump,.endpoint-more"))) return;
    if (event.key === "Escape" && filter.current) {
      event.preventDefault();
      event.stopPropagation();
      if (typing) setQuery("");
      else { filter.current.focus(); filter.current.select(); }
      return;
    }
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const rows = Array.from(list.current?.querySelectorAll<HTMLButtonElement>(".endpoint-jump") ?? []);
    if (!rows.length) return;
    event.preventDefault();
    const up = event.key === "ArrowUp";
    const at = rows.indexOf(event.target as HTMLButtonElement);
    if (!typing && at < 0) rows[rows.length - 1]?.focus();
    else if (at === 0 && up) filter.current?.focus();
    else if (at === rows.length - 1 && !up) list.current?.querySelector<HTMLButtonElement>(".endpoint-more")?.focus();
    else rows[typing && up ? rows.length - 1 : at + (up ? -1 : 1)]?.focus();
  }

  return <div className="endpoint-index" role="group" aria-label="需求中的接口" onKeyDown={navigate}>
    {endpoints.length > 8 && <div className="endpoint-filter">
      <input type="search" ref={filter} value={query} onChange={event => setQuery(event.target.value)}
        aria-label="筛选接口" placeholder="按方法或路径筛选" title="回车定位首项，方向键选择，Esc 清空"
        disabled={disabled} maxLength={255} autoComplete="off" autoCapitalize="none" spellCheck={false} enterKeyHint="search" />
      <span role="status">{matches.length ? matches.length + " / " + endpoints.length : "无匹配"}</span>
    </div>}
    <div className="endpoint-list" ref={list}>
      {matches.slice(0, limit).map(item => (
        <div className="endpoint-entry" key={item.method + item.path}>
          <button className="endpoint-jump" type="button" disabled={disabled}
            aria-label={"定位 " + item.method + " " + item.path} onClick={() => onLocate(item)}>
            <b data-method={item.method}>{item.method}</b><code>{item.path}</code>
          </button>
          <Occurrences key={item.start} item={item} onLocate={onLocate} disabled={disabled} />
        </div>
      ))}
      {matches.length > limit && <button type="button" className="endpoint-more" disabled={disabled}
        onClick={() => { focusNext.current = true; setLimit(n => n + PAGE); }}>
        展开更多接口 · 还有 {matches.length - limit} 个
      </button>}
    </div>
  </div>;
}
