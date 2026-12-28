import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReusableBrief } from "../useHashRoute";
import "./BriefImport.css";

export type BriefSource = File | ReusableBrief;
const MAX_BYTES = 1024 * 1024;

async function readFile(file: File) {
  if (!/\.(?:md|markdown|txt)$/i.test(file.name)) throw new Error("请选择 Markdown 或 TXT 文件。");
  if (file.size > MAX_BYTES) throw new Error("文件超过 1 MB，请选取需要的段落粘贴到需求框。");
  let text: string;
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
  } catch {
    throw new Error("文件无法读取，请使用 UTF-8 编码的文本。");
  }
  if (text.includes("\0")) throw new Error("文件包含二进制内容，请选择纯文本。");
  if (!text.trim()) throw new Error("文件为空，请选择包含需求的文档。");
  return text.replace(/\r\n?/g, "\n");
}

function suggestedName(source: BriefSource) {
  const stem = source instanceof File ? source.name.replace(/\.[^.]+$/, "") : source.name;
  const suffix = source instanceof File ? "" : " · 副本";
  // The name input's maxlength is measured in UTF-16 code units.
  return stem.slice(0, 255 - suffix.length).replace(/[\uD800-\uDBFF]$/, "").trim() + suffix;
}

export default function BriefImport({ source, hasName, hasText, onApply, onDismiss }: {
  source: BriefSource; hasName: boolean; hasText: boolean;
  onApply: (name: string, text: string, append: boolean) => void; onDismiss: () => void;
}) {
  const [result, setResult] = useState<{ file: File; text?: string; error?: string }>();
  const panel = useRef<HTMLElement>(null);
  const file = source instanceof File;
  const loaded = result?.file === source ? result : undefined;
  const text = file ? loaded?.text : source.requirement;
  const title = suggestedName(source);
  useEffect(() => {
    if (!file) return;
    let current = true;
    readFile(source).then(
      text => { if (current) setResult({ file: source, text }); },
      error => { if (current) setResult({ file: source, error: error.message }); },
    );
    return () => { current = false; };
  }, [source, file]);

  useLayoutEffect(() => {
    const el = panel.current;
    el?.focus({ preventScroll: true });
    el?.scrollIntoView({ block: "nearest" });
    el?.querySelector("pre")?.scrollTo({ top: 0 });
  }, [source]);

  return <section ref={panel} className="brief-import" tabIndex={-1} aria-label="需求导入预览"
    onKeyDown={event => {
      if (event.key === "Escape" && !event.nativeEvent.isComposing) {
        event.preventDefault();
        onDismiss();
      }
    }}>
    <div className="brief-import-head">
      <strong>{file ? "本地文件" : "复用项目"} · {source.name}</strong>
      <button type="button" className="button compact ghost" onClick={onDismiss}>取消导入</button>
    </div>
    {loaded?.error ? <p role="alert">{loaded.error}</p> : !text ?
      <p role="status">正在读取文件…</p> : <>
        <pre tabIndex={0} aria-label="待导入的正文">{text}</pre>
        <p role="status">{Array.from(text).length.toLocaleString("zh-CN")} 字符 ·
          {file ? " 仅在本机预览，创建时提交正文。" : " 仅复用已保存的需求，不带入代码、技能或运行记录。"}
          {hasName ? "保留当前项目名称。" : title && <>将填入名称「{title}」。</>}</p>
        <div className="actions">
          {hasText && <button type="button" className="button compact primary"
            onClick={() => onApply(title, text, true)}>追加到末尾</button>}
          <button type="button" className={"button compact" + (hasText ? "" : " primary")}
            onClick={() => onApply(title, text, false)}>{hasText ? "替换当前需求" : "填入需求"}</button>
        </div>
      </>}
  </section>;
}
