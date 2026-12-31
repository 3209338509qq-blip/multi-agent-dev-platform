import { useCallback, useEffect, useRef, useState } from "react";

export const projectViews = [
  { id: "tasks", label: "任务协作", short: "任务", icon: "layers" },
  { id: "runs", label: "运行历史", short: "运行", icon: "running" },
  { id: "quality", label: "测试与审查", short: "质量", icon: "delivered" },
  { id: "deliveries", label: "交付记录", short: "交付", icon: "box" },
  { id: "files", label: "成果文件", short: "文件", icon: "folder" },
] as const;
export type ProjectView = typeof projectViews[number]["id"];
export type ReusableBrief = { name: string; requirement: string };
type Page = { type: "home"; brief?: ReusableBrief } |
  { type: "project"; id: string; view?: ProjectView; startSeq?: number | null; find?: string };

function parse(): Page {
  const [path, search] = window.location.hash.split("?", 2);
  const match = path.match(/^#\/?projects\/([^/]+)(?:\/([^/]+))?$/);
  if (!match) return { type: "home" };
  const view = projectViews.find(v => v.id === match[2])?.id;
  const starts = new URLSearchParams(search).getAll("start");
  const valid = starts.length === 1 && /^[1-9]\d{0,9}$/.test(starts[0]) && +starts[0] <= 2147483647;
  // null denotes a malformed link. Never display all runs for an invalid scope.
  const startSeq = view !== "runs" || !starts.length ? undefined : valid ? +starts[0] : null;
  return { type: "project", id: match[1], view, startSeq };
}

function projectHash(id: string, view: ProjectView = "tasks", startSeq?: number) {
  const scope = view === "runs" && startSeq ? "?start=" + startSeq : "";
  return "#/projects/" + id + (view === "tasks" ? "" : "/" + view) + scope;
}

export default function useHashRoute() {
  const [page, setPage] = useState<Page>(parse);
  const [dirty, setDirtyState] = useState(false);
  const unsaved = useRef(false);
  // Transfer a directory hit to the next matching page in memory only. Never
  // store requirement text in a URL, persistent storage or browser history.
  const pendingPage = useRef<Page | undefined>(undefined);
  const setDirty = useCallback((value: boolean) => {
    // Creating or deleting can navigate in the same tick as clearing a draft.
    unsaved.current = value;
    setDirtyState(value);
  }, []);
  useEffect(() => {
    if (!dirty) return;
    const unload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener("beforeunload", unload);
    return () => window.removeEventListener("beforeunload", unload);
  }, [dirty]);
  useEffect(() => {
    const handler = (event: HashChangeEvent) => {
      const next = parse();
      const pending = pendingPage.current;
      pendingPage.current = undefined;
      if (next.type === "project" && pending?.type === "project" && next.id === pending.id) next.find = pending.find;
      if (next.type === "home" && pending?.type === "home") next.brief = pending.brief;
      // Switching views keeps the same editor and its pending writes mounted.
      const withinProject = page.type === "project" && next.type === "project" && page.id === next.id;
      if (page.type === "home" && next.type === "home") return;
      const message = page.type === "home" ? "新建项目的草稿未能暂存，离开将丢失内容。确定离开？"
        : "离开项目将丢失未保存的文件草稿、项目信息、迭代需求或副本草稿，确定离开？";
      if (!withinProject && unsaved.current && !window.confirm(message)) {
        window.history.replaceState(null, "", event.oldURL);
        return;
      }
      if (!withinProject) setDirty(false);
      setPage(next);
    };
    window.addEventListener("hashchange", handler);
    return () => window.removeEventListener("hashchange", handler);
  }, [setDirty, page]);
  const navigate = useCallback((p: Page) => {
    const target = p.type === "home" ? "#/" : projectHash(p.id, p.view, p.startSeq ?? undefined);
    pendingPage.current = target === window.location.hash ? undefined : p;
    window.location.hash = target;
  }, []);
  const selectView = useCallback((view: ProjectView, startSeq?: number) => {
    if (page.type !== "project") return;
    // Commit the URL and React state in the same click. The browser still emits
    // hashchange on Back/Forward, but pushState does not replay this selection.
    const hash = projectHash(page.id, view, startSeq);
    if (hash !== window.location.hash) window.history.pushState(null, "", hash);
    setPage({ ...page, view, startSeq });
  }, [page]);
  return { page, navigate, selectView, dirty, setDirty };
}
