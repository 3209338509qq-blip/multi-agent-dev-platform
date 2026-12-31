import { useLayoutEffect, useMemo, useState } from "react";
import { designRoute, type Endpoint } from "./EndpointIndex";
import "./EndpointComparison.css";

type Design = Record<string, unknown>;
type Row = { key: string; original?: Endpoint; designs: Design[] };

function status(row: Row) {
  if (row.designs.length > 1) return "设计重复";
  if (!row.original) return "仅见于设计";
  return row.designs.length ? "两处均列出" : "仅见于需求";
}

function needsReview(row: Row) {
  return !row.original || row.designs.length !== 1;
}

function compare(endpoints: Endpoint[], design: unknown) {
  if (!Array.isArray(design)) return;
  const map = new Map<string, Row>();
  for (const original of endpoints) {
    const key = original.method + " " + original.path;
    map.set(key, { key, original, designs: [] });
  }
  let skipped = 0;
  for (const item of design) {
    const key = designRoute(item?.method, item?.path);
    if (!key) { skipped++; continue; }
    const row: Row = map.get(key) ?? { key, designs: [] };
    row.designs.push(item);
    map.set(key, row);
  }
  const all = Array.from(map.values());
  if (all.length) return { all, differences: all.filter(needsReview), skipped };
}

function field(value: unknown) {
  if (value === null) return "无";
  if (typeof value === "string") return value.trim() || "未说明";
  return JSON.stringify(value) ?? "未说明";
}

const dataTypes = new Map([
  ["integer", "整数"], ["number", "数字"], ["boolean", "布尔值"], ["string", "字符串"],
  ["object", "对象"], ["array", "数组"], ["object[]", "对象数组"], ["string[]", "字符串数组"],
  ["integer[]", "整数数组"], ["number[]", "数字数组"], ["boolean[]", "布尔数组"],
]);

function RequestExample({ types }: { types: unknown }) {
  if (!types || typeof types !== "object" || Array.isArray(types)) return null;
  const entries = Object.entries(types).filter(([field, type]) =>
    /^[a-zA-Z_][\w-]{0,63}$/.test(field) && typeof type === "string" && dataTypes.has(type)).slice(0, 64);
  if (!entries.length) return null;
  return <div className="compare-types">
    <strong>需求示例中的请求字段</strong>
    <ul aria-label="需求示例字段类型">{entries.map(([name, type]) =>
      <li key={name}><code>{name}</code> {dataTypes.get(type)}</li>)}</ul>
    {entries.some(([, type]) => type === "array" || type.endsWith("[]")) &&
      <p>核对前端实际发送的 JSON。表单中的分隔文本需要先转为数组。</p>}
  </div>;
}

function excerpt(text: string, original: Endpoint) {
  // A short literal excerpt, with query strings and fragments left in the original reader.
  const tail = text.slice(original.start + original.source.length, original.start + original.source.length + 321);
  const line = tail.split(/[\n\r]/, 1)[0].replace(/^[?#]\S*/, "").trim();
  if (/[?#]/.test(line)) return "";
  return line.length > 320 ? line.slice(0, 320) + "…" : line;
}

export default function EndpointComparison({ text, endpoints, design, onLocate, onFollow, onToggleFollow }: {
  text: string; endpoints: Endpoint[]; design: unknown; onLocate: (item: Endpoint) => void;
  onFollow?: (item?: Endpoint) => void; onToggleFollow: () => void;
}) {
  const comparison = useMemo(() => compare(endpoints, design), [endpoints, design]);
  const [onlyDifferences, setOnlyDifferences] = useState(false);
  const [selected, setSelected] = useState("");
  const { all, differences, skipped } = comparison ?? { all: [], differences: [], skipped: 0 };
  const filtered = onlyDifferences && differences.length > 0;
  const rows = filtered ? differences : all;
  const index = Math.max(0, rows.findIndex(row => row.key === selected));
  const row = rows[index];
  const original = row?.original;
  // Keep focus on the picker when browsing. Only an explicit jump should
  // select the search input. Design-only rows must clear the previous mark.
  useLayoutEffect(() => { onFollow?.(original); }, [onFollow, original]);
  if (!row) return null;
  const move = (by: number) => setSelected(rows[(index + by + rows.length) % rows.length].key);
  return <section className="route-compare" aria-label="需求与架构接口对照">
    <div className="compare-bar">
      <strong>共 {all.length} 个接口</strong>
      <button className="button compact compare-sync" type="button" aria-pressed={!!onFollow}
        title="切换接口时跟随原文。手动查找会暂停联动。" onClick={onToggleFollow}>联动原文</button>
      {differences.length > 0 && <label>
        <input type="checkbox" checked={filtered} onChange={event => {
          setOnlyDifferences(event.target.checked);
          setSelected(event.target.checked ? differences[0].key : row.key);
        }} />只看单侧或重复项 · {differences.length}
      </label>}
    </div>
    <p>按方法和路径对照，忽略查询参数和片段。请另核对字段、返回类型和实际行为。
      {skipped > 0 && <>有 {skipped} 条设计未识别出本地 API 路径。</>}</p>
    <div className="compare-picker">
      <span className="compare-select">
        <select aria-label="选择对照接口" value={row.key} onChange={event => setSelected(event.target.value)}>
          {rows.map(item => <option key={item.key} value={item.key}>{item.key} · {status(item)}</option>)}
        </select>
      </span>
      <button type="button" className="button compact" aria-label="上一个对照接口"
        disabled={rows.length < 2} onClick={() => move(-1)}>←</button>
      <button type="button" className="button compact" aria-label="下一个对照接口"
        disabled={rows.length < 2} onClick={() => move(1)}>→</button>
    </div>
    <div className="compare-current" role="status" aria-live="polite" aria-atomic="true">
      <span>{index + 1} / {rows.length}</span><code>{row.key}</code>
      <b data-review={needsReview(row)}>{status(row)}</b>
    </div>
    {original ? <div className="compare-brief">
      {excerpt(text, original)}{" "}
      <button type="button" className="brief-toggle" onClick={() => onLocate(original)}>
        定位需求原文 <span className="compare-direction">↑</span>
      </button>
    </div> : <p>需求中没有找到相同的方法和路径。</p>}
    {row.designs.map((item, i) => <div className="compare-design" key={i}>
      {row.designs.length > 1 && <strong>设计 {i + 1}</strong>}
      {typeof item.description === "string" && <div>{item.description}</div>}
      {original && <RequestExample types={item.request_example_types} />}
      <dl>
        <div><dt>请求</dt><dd>{field(item.request)}</dd></div>
        <div><dt>响应</dt><dd>{field(item.response)}</dd></div>
      </dl>
    </div>)}
  </section>;
}
