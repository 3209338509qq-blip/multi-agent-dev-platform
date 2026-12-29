import type { Event } from "../api";

export type BackendProgress = { label: string; failed: boolean };

export function backendStage(event: Event) {
  if (event.type !== "agent_stage" || event.payload?.role !== "backend") return;
  if (event.payload.stage === "implementation") return "1/2 生成实现";
  if (event.payload.stage === "tests") return "2/2 编写测试";
}

// Both views number runs in replay order. A start can survive an interrupted
// process without a terminal event. Never attribute the next run to that start.
export function runTimeline(events: Event[]) {
  const rows: { start?: Event; end?: Event }[] = [];
  let pending: Event | undefined;
  for (const event of events) {
    if (event.type === "project_started") {
      if (pending) rows.push({ start: pending });
      pending = event;
    }
    if (["project_completed", "project_failed", "project_cancelled"].includes(event.type)) {
      rows.push({ start: pending, end: event });
      pending = undefined;
    }
  }
  if (pending) rows.push({ start: pending });
  let count = 0;
  return rows.map((row, i) => {
    // Cancelling a planning project creates a terminal event without a run.
    // Keep older deliveries that only recorded the terminal snapshot numbered.
    const beforeStart = !row.start && row.end?.type === "project_cancelled";
    return { ...row, beforeStart, number: beforeStart ? 0 : ++count, incomplete: !row.end && i < rows.length - 1 };
  }).reverse();
}
