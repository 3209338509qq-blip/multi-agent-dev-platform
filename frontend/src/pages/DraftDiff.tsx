import { useMemo } from "react";

type Edit = { old: number; added: boolean; previous?: Edit };
type Row = { kind: "added" | "deleted" | "context" | "gap"; old?: number; next?: number; text: string };

// Bounded Myers diff. Follow the longest matching run on each diagonal, keeping
// only the edits along that path. Distant edits in a long file stay inexpensive.
function changes(before: string[], after: string[]) {
  const maxEdits = 240;
  if (Math.abs(before.length - after.length) > maxEdits) return;
  const paths = new Map<number, { x: number; last?: Edit }>([[1, { x: 0 }]]);
  let budget = 500_000;
  for (let distance = 0; distance <= maxEdits; distance++) {
    for (let k = -distance; k <= distance; k += 2) {
      const left = paths.get(k - 1);
      const right = paths.get(k + 1);
      const added = k === -distance || (k !== distance && left!.x < right!.x);
      const path = (added ? right : left)!;
      let x = path.x + (added ? 0 : 1);
      let y = x - k;
      const last = distance ? { old: path.x, added, previous: path.last } : undefined;
      while (x < before.length && y < after.length && before[x] === after[y]) {
        if (--budget < 0) return;
        x++;
        y++;
      }
      if (x === before.length && y === after.length) {
        const edits: Edit[] = [];
        for (let edit: Edit | undefined = last; edit; edit = edit.previous) edits.push(edit);
        return edits.reverse();
      }
      paths.set(k, { x, last });
    }
  }
}

function compare(original: string, text: string) {
  // Keep terminators, including a missing final newline, as part of each line.
  const lines = (value: string) => value.match(/[^\r\n]+(?:\r\n?|\n)?|\r\n?|\n/g) ?? [];
  const before = lines(original), after = lines(text);
  const edits = changes(before, after);
  if (!edits) return;
  const rows: Row[] = [];
  let old = 0, next = 0, added = 0;
  function context(end: number, trailing = false) {
    const left = rows.length ? old + 2 : old;
    const right = trailing ? end : end - 2;
    while (old < end) {
      if (old >= left && right - old > 1) {
        rows.push({ kind: "gap", text: "省略 " + (right - old) + " 行未改动内容" });
        next += right - old;
        old = right;
      } else {
        rows.push({ kind: "context", text: before[old], old: old + 1, next: next + 1 });
        old++;
        next++;
      }
    }
  }
  for (const edit of edits) {
    context(edit.old);
    if (edit.added) {
      rows.push({ kind: "added", text: after[next], next: next + 1 });
      next++;
      added++;
    } else {
      rows.push({ kind: "deleted", text: before[old], old: old + 1 });
      old++;
    }
  }
  context(before.length, true);
  const mixed = [original, text].some(value => /(^|[^\r])\n/.test(value)) &&
    [original, text].some(value => value.includes("\r\n"));
  return { rows, added, deleted: edits.length - added, mixed };
}

export default function DraftDiff({ original, text, tooLarge, conflict }: {
  original: string; text: string; tooLarge: boolean; conflict?: boolean;
}) {
  const same = original === text;
  const diff = useMemo(() => same || tooLarge ? null : compare(original, text), [original, text, same, tooLarge]);
  if (!diff) return <p role="status" className="subtle">{same ? "草稿与原文一致。" :
    tooLarge ? "缩减至 256 KiB 后可预览改动。" : "改动较多，请下载草稿后在本地对比。"}</p>;
  if (diff.rows.some(row => row.text.length > 4096))
    return <p role="status" className="subtle">单行内容过长，请下载草稿后在本地对比。</p>;

  return <div className="draft-diff" role="region" aria-label="草稿改动" tabIndex={0}>
    <div className="draft-summary">
      <strong>原文 → 草稿</strong>
      <span data-kind="added">新增 {diff.added} 行</span>
      <span data-kind="deleted">删除 {diff.deleted} 行</span>
      {conflict && <span>仍与编辑前的原文对比，工作区已更新。</span>}
    </div>
    {diff.rows.map(({ kind, text, old, next }, i) => {
      if (kind === "gap") return <div className="draft-gap" key={i}>{text}</div>;
      const code = text.replace(/\r\n?$|\n$/, "");
      const ending = text.endsWith("\r") ? "CR" : !text.endsWith("\n") ? "无末尾换行"
        : diff.mixed ? (text.endsWith("\r\n") ? "CRLF" : "LF") : "";
      return <div className="draft-line" data-kind={kind} key={i}>
        <span>{old}</span><span>{next}</span>
        <b>{kind === "added" ? "+" : kind === "deleted" ? "−" : ""}</b>
        <code>{code}{ending && kind !== "context" && <small>{ending}</small>}</code>
      </div>;
    })}
  </div>;
}
