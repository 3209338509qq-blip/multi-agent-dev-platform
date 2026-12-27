import { useMemo, useState } from "react";
import "./EndpointIndex.css";

export type Endpoint = { method: string; path: string; source: string; start: number };

// Index explicit request lines only. Do not turn prose into links, make requests,
// or surface parameters and their values in a separate panel.
export function useEndpoints(text: string) {
  return useMemo(() => {
    const found = new Map<string, Endpoint>();
    const syntax = /\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)[ \t]+(\/api\/[A-Za-z0-9{}_.:/~-]+)/gi;
    for (const match of text.matchAll(syntax)) {
      const method = match[1].toUpperCase();
      const path = match[2].replace(/\.+$/, "");
      const source = match[0].slice(0, match[0].length - match[2].length + path.length);
      const key = method + " " + path;
      if (path.length > 5 && source.length <= 255 && !found.has(key)) {
        found.set(key, { method, path, source, start: match.index });
      }
    }
    return Array.from(found.values());
  }, [text]);
}

export function EndpointIndex({ endpoints, onLocate, disabled }: {
  endpoints: Endpoint[]; onLocate: (endpoint: Endpoint) => void; disabled?: boolean;
}) {
  const [limit, setLimit] = useState(24);
  return <div className="endpoint-list" role="group" aria-label="需求中的接口">
    {endpoints.slice(0, limit).map(item => (
      <button key={item.method + item.path} type="button" disabled={disabled}
        aria-label={"定位 " + item.method + " " + item.path} onClick={() => onLocate(item)}>
        <b data-method={item.method}>{item.method}</b><code>{item.path}</code>
      </button>
    ))}
    {endpoints.length > limit && <button type="button" className="endpoint-more" onClick={() => setLimit(n => n + 24)}>
      展开更多接口 · 还有 {endpoints.length - limit} 个
    </button>}
  </div>;
}
