import { useCallback, useEffect, useState } from "react";

export const projectViews = [
  { id: "tasks", label: "任务协作", short: "任务", icon: "layers" },
  { id: "runs", label: "运行历史", short: "运行", icon: "running" },
  { id: "quality", label: "测试与审查", short: "质量", icon: "delivered" },
  { id: "deliveries", label: "交付记录", short: "交付", icon: "box" },
  { id: "files", label: "成果文件", short: "文件", icon: "folder" },
] as const;
export type ProjectView = typeof projectViews[number]["id"];
type Page = { type: "home" } | { type: "project"; id: string; view?: ProjectView };

function parse(): Page {
  const match = window.location.hash.match(/^#\/?projects\/([^/]+)(?:\/([^/]+))?$/);
  if (!match) return { type: "home" };
  return { type: "project", id: match[1], view: projectViews.find(v => v.id === match[2])?.id };
}

function projectHash(id: string, view: ProjectView = "tasks") {
  return "#/projects/" + id + (view === "tasks" ? "" : "/" + view);
}

export default function useHashRoute() {
  const [page, setPage] = useState<Page>(parse);
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    if (!dirty) return;
    const unload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener("beforeunload", unload);
    return () => window.removeEventListener("beforeunload", unload);
  }, [dirty]);
  useEffect(() => {
    const handler = (event: HashChangeEvent) => {
      const next = parse();
      // Switching views keeps the same editor and its pending writes mounted.
      const withinProject = page.type === "project" && next.type === "project" && page.id === next.id;
      if (!withinProject && dirty && !window.confirm("离开项目将丢失未保存的文件草稿、项目信息或迭代需求，确定离开？")) {
        window.history.replaceState(null, "", event.oldURL);
        return;
      }
      if (!withinProject) setDirty(false);
      setPage(next);
    };
    window.addEventListener("hashchange", handler);
    return () => window.removeEventListener("hashchange", handler);
  }, [dirty, page]);
  const navigate = useCallback((p: Page) => {
    if (p.type === "home") window.location.hash = "/";
    else window.location.hash = projectHash(p.id, p.view);
  }, []);
  const selectView = useCallback((view: ProjectView) => {
    if (page.type !== "project") return;
    // Commit the URL and React state in the same click. The browser still emits
    // hashchange on Back/Forward, but pushState does not replay this selection.
    const hash = projectHash(page.id, view);
    if (hash !== window.location.hash) window.history.pushState(null, "", hash);
    setPage({ ...page, view });
  }, [page]);
  return { page, navigate, selectView, dirty, setDirty };
}
