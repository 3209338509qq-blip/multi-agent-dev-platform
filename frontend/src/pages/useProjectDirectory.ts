import { useEffect, useRef, useState } from "react";
import { errorMessage, searchProjects, type ProjectPage, type ProjectSearch, type ProjectSummary } from "../api";

export type Filters = Required<Omit<ProjectSearch, "limit">>;

export const defaultFilters: Filters = { query: "", scope: "all", category: "all", stage: null, sort: "updated", page: 1 };
export const PAGE_SIZE = 12;

function isCount(value: number) {
  return Number.isSafeInteger(value) && value >= 0;
}

function canOpenProject(row: ProjectSummary) {
  return typeof row?.id === "string" && /^[\w-]+$/.test(row.id) &&
    typeof row.name === "string" && typeof row.status === "string";
}

function canDisplayCard(row: ProjectSummary) {
  return typeof row.requirement === "string" &&
    isCount(row.task_count) && isCount(row.completed_tasks) &&
    (row.match_excerpt == null || typeof row.match_excerpt === "string") &&
    (row.stages == null || (Array.isArray(row.stages) && row.stages.every(stage =>
      typeof stage?.role === "string" && typeof stage.status === "string" && isCount(stage.count))));
}

// The command palette needs only navigation fields and pagination.
export async function readDirectoryPage(search: ProjectSearch, signal: AbortSignal) {
  const data = await searchProjects({ ...search, limit: PAGE_SIZE }, signal);
  if (!Number.isSafeInteger(data?.page) || data.page < 1 || data.page > (search.page ?? 1) ||
      !isCount(data.matched) || !Array.isArray(data.items) || !data.items.every(canOpenProject)) {
    throw new Error("项目数据格式不正确，请检查后端版本。");
  }
  return data;
}

type Result = { filters: Filters; data: ProjectPage };
type Failure = { filters: Filters; message: string; retrying: boolean };

// Keep the last counters while typing, but never show cards for a different search.
export function useProjectDirectory(filters: Filters, setFilters: (filters: Filters) => void, composing: boolean) {
  const [last, setLast] = useState<Result>();
  const [failure, setFailure] = useState<Failure>();
  const refresh = useRef<() => void>(undefined);

  useEffect(() => {
    if (composing) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    let loading = false;
    async function load() {
      if (document.hidden || loading || signal.aborted) return;
      window.clearTimeout(timer);
      loading = true;
      setFailure(prev => prev?.filters === filters ? { ...prev, retrying: true } : undefined);
      let delay = 15_000;
      try {
        const data = await readDirectoryPage({ ...filters, query: filters.query.trim() }, signal);
        if (signal.aborted) return;
        if (![data.total, data.active, data.completed, data.failed].every(isCount) || !data.items.every(canDisplayCard)) {
          throw new Error("项目摘要格式不正确，请检查后端版本。");
        }
        // A delete from another tab can remove the last page.
        if (filters.page !== data.page) {
          setFilters({ ...filters, page: data.page });
          return;
        }
        setLast({ filters, data });
        setFailure(undefined);
        if (data.active) delay = 3000;
      } catch (err) {
        if (!signal.aborted) setFailure({ filters, message: errorMessage(err), retrying: false });
      } finally {
        loading = false;
        if (!signal.aborted) timer = window.setTimeout(load, delay);
      }
    }
    refresh.current = load;
    timer = window.setTimeout(load, filters.query ? 200 : 0);
    window.addEventListener("focus", load);
    window.addEventListener("online", load);
    document.addEventListener("visibilitychange", load);
    return () => {
      refresh.current = undefined;
      controller.abort();
      window.clearTimeout(timer);
      window.removeEventListener("focus", load);
      window.removeEventListener("online", load);
      document.removeEventListener("visibilitychange", load);
    };
  }, [filters, composing, setFilters]);

  // A → B → A is a new query. Only refreshes of the same filter object can reuse its rows.
  return {
    stats: last?.data,
    results: last?.filters === filters ? last.data : undefined,
    error: failure?.filters === filters ? failure : undefined,
    refresh: () => refresh.current?.(),
  };
}
