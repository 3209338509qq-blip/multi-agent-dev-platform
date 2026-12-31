import { useEffect, useRef, useState } from "react";
import {
  ApiError, errorMessage, getProject, getProjectMetrics,
  type Connection, type Event, type ProjectMetrics,
} from "../api";
import { connectWS } from "../projectEvents";

// A live socket may stay silent after the final project event. Give a transient
// read failure a bounded chance to recover without replaying the user's action.
export const RETRY_DELAYS = [1000, 3000, 9000] as const;
const PROJECT_RECONNECTED = "madp:project-reconnected";

// Multiple windows can stay visible at the same time. Metadata edits in one
// window, and reconnects with an empty replay, need not produce task events.
export function watchProjectResume(projectId: string, refresh: () => void, signal: AbortSignal) {
  const visible = () => { if (!document.hidden) refresh(); };
  window.addEventListener("focus", visible, { signal });
  window.addEventListener("pageshow", event => { if (event.persisted) visible(); }, { signal });
  window.addEventListener("online", refresh, { signal });
  document.addEventListener("visibilitychange", visible, { signal });
  window.addEventListener(PROJECT_RECONNECTED, event => {
    if (event instanceof CustomEvent && event.detail === projectId) refresh();
  }, { signal });
}

// Background notifications share one read and at most one follow-up. Manual
// refreshes after a write must supersede any pre-write response, even on error.
function createReader<T>(
  read: () => Promise<T>, accept: (result: T) => void, fail: (error: unknown) => void,
) {
  let current = 0;
  let busy = false;
  let queued = false;
  let retry: number | undefined;
  let failures = 0;
  async function refresh(urgent = false) {
    if (busy && !urgent) {
      queued = true;
      return;
    }
    window.clearTimeout(retry);
    if (urgent) failures = 0;
    const request = ++current;
    busy = true;
    queued = false;
    try {
      const result = await read();
      if (request === current) {
        failures = 0;
        accept(result);
      }
    } catch (error) {
      if (request === current) {
        fail(error);
        if (!queued && failures < RETRY_DELAYS.length) {
          retry = window.setTimeout(refresh, RETRY_DELAYS[failures++]);
        }
      }
    } finally {
      if (request === current) {
        busy = false;
        if (queued) void refresh();
      }
    }
  }
  return { refresh, dispose: () => { current++; window.clearTimeout(retry); } };
}

export default function useProjectSync(projectId: string) {
  const [project, setProject] = useState<Awaited<ReturnType<typeof getProject>> | null>(null);
  const [metrics, setMetrics] = useState<ProjectMetrics | null>(null);
  const [connection, setConnection] = useState<Connection>("connecting");
  const [events, setEvents] = useState<Event[]>([]);
  const [loadError, setLoadError] = useState("");
  const reload = useRef<() => Promise<void>>(null);
  const [metricsFailed, setMetricsFailed] = useState(false);
  const reloadMetrics = useRef<() => Promise<void>>(null);

  useEffect(() => {
    const reads = new AbortController();
    let failed = false;
    const details = createReader(() => getProject(projectId, reads.signal), result => {
      failed = false;
      setLoadError("");
      setProject(result);
    }, error => {
      failed = true;
      setLoadError(errorMessage(error));
    });
    const stats = createReader(() => getProjectMetrics(projectId, reads.signal), result => {
      setMetrics(result);
      setMetricsFailed(false);
    }, error => {
      // Never display stale usage or retry counts as the current run's.
      setMetrics(null);
      setMetricsFailed(!(error instanceof ApiError && error.status === 404));
    });
    reloadMetrics.current = () => stats.refresh(true);
    let timer: number | undefined;
    function refresh(urgent = false) {
      window.clearTimeout(timer);
      timer = undefined;
      // The optional metrics endpoint must never delay a project or action.
      void stats.refresh(urgent);
      return details.refresh(urgent);
    }
    reload.current = () => refresh(true);
    function schedule() {
      if (timer === undefined) timer = window.setTimeout(refresh, 100);
    }

    // A replay can contain hundreds of events. Preserve cursor order, but
    // append in batches so each event doesn't copy and render the full log.
    let pending: Event[] = [];
    let batchTimer: number | undefined;
    function append(event: Event) {
      pending.push(event);
      if (batchTimer === undefined) {
        batchTimer = window.setTimeout(() => {
          const batch = pending;
          pending = [];
          batchTimer = undefined;
          setEvents(previous => previous.concat(batch));
        }, 16);
      }
      if (/^(task|project|agent)_/.test(event.type)) schedule();
    }
    watchProjectResume(projectId, schedule, reads.signal);
    const reconnected = () => window.dispatchEvent(new CustomEvent(PROJECT_RECONNECTED, { detail: projectId }));
    let offline = false;
    let close: (() => void) | undefined;
    let disposed = false;
    queueMicrotask(() => {
      if (disposed) return; // Skip a discarded mount (including React StrictMode).
      void refresh();
      close = connectWS(projectId, append, reconnected, status => {
        setConnection(status);
        // A failed poll followed by a successful one also restores a connection.
        // Ordinary empty polls must not continuously reload healthy pages.
        if (status === "offline") offline = true;
        if (status === "polling" && offline) reconnected();
        else if (status === "polling" && failed) schedule();
        if (status === "polling" || status === "live") offline = false;
      });
    });
    return () => {
      disposed = true;
      reload.current = null;
      reloadMetrics.current = null;
      close?.();
      window.clearTimeout(timer);
      window.clearTimeout(batchTimer);
      details.dispose();
      stats.dispose();
      reads.abort();
    };
  }, [projectId]);

  return {
    project, setProject, metrics, metricsFailed, connection, events, loadError,
    retryMetrics: () => reloadMetrics.current?.(),
    load: () => reload.current?.(),
    isCurrent: () => reload.current !== null,
  };
}
