import { useCallback, useEffect, useState } from "react";
import { searchProjects, type ProjectPage, type ProjectCategory, type ProjectSort } from "../api";

export interface Filters {
  query: string;
  category: ProjectCategory;
  sort: ProjectSort;
  page: number;
}

export const defaultFilters: Filters = { query: "", category: "all", sort: "updated", page: 1 };
export const PAGE_SIZE = 12;

type Result = { key: string; data: ProjectPage };

// Keep the last counters while typing, but never show cards for a different search.
export function useProjectDirectory(filters: Filters, setFilters: (filters: Filters) => void) {
  const [last, setLast] = useState<Result>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(n => n + 1), []);
  const key = JSON.stringify(filters);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function load() {
      if (document.hidden) return;
      let delay = 15_000;
      try {
        const data = await searchProjects({ ...filters, query: filters.query.trim(), limit: PAGE_SIZE }, signal);
        if (signal.aborted) return;
        // A delete from another tab can remove the last page.
        if (filters.page !== data.page) {
          setFilters({ ...filters, page: data.page });
          return;
        }
        setLast({ key, data });
        setError("");
        if (data.active) delay = 3000;
      } catch (err) {
        if (!signal.aborted) setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (!signal.aborted) timer = window.setTimeout(load, delay);
      }
    }
    setError("");
    timer = window.setTimeout(load, filters.query ? 200 : 0);
    const resume = () => { if (!document.hidden) refresh(); };
    window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.removeEventListener("focus", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [key, filters, revision, refresh, setFilters]);

  return { stats: last?.data, results: last?.key === key ? last.data : undefined, error, refresh };
}
