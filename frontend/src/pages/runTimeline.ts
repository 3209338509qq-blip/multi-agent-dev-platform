import type { Event } from "../api";

export type BackendProgress = { label: string; failed: boolean };

type RoleUsage = { role: string; reported: number; estimated: number; attempts: number };
export type Usage = {
  used: number; limit: number; estimated?: number; startSeq?: number; roles?: RoleUsage[];
};

function tokenCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

// A run snapshot includes concurrent work. Only add explicit attempt totals,
// never differences between snapshots, and hide an incomplete breakdown.
export function runUsage(events: Event[], first: number): Usage | undefined {
  const start = events[first];
  const startSeq = start?.type === "project_started" && tokenCount(start.seq) && start.seq > 0 ? start.seq : undefined;
  let usage: Usage | undefined;
  const roles = new Map<string, RoleUsage>();
  const ids = new Set<string>();
  let complete = !!startSeq, local = 0, reported = 0;
  for (let i = first; i < events.length; i++) {
    const event = events[i];
    const { run_tokens, token_budget, estimated_tokens, role, total_tokens, attempt_estimated_tokens } = event.payload ?? {};
    if (tokenCount(run_tokens) && tokenCount(token_budget)) {
      const estimated = tokenCount(estimated_tokens) && estimated_tokens <= run_tokens ? estimated_tokens : undefined;
      usage = { used: run_tokens, limit: token_budget, estimated, startSeq };
    }
    if (!complete || (event.type !== "agent_completed" && event.type !== "agent_failed")) continue;
    if (!event.run_id || ids.has(event.run_id) || typeof role !== "string" || !role ||
        !tokenCount(total_tokens) || !tokenCount(attempt_estimated_tokens)) {
      complete = false;
      continue;
    }
    ids.add(event.run_id);
    if (!total_tokens && !attempt_estimated_tokens) continue;
    const row = roles.get(role) ?? { role, reported: 0, estimated: 0, attempts: 0 };
    row.reported += total_tokens;
    row.estimated += attempt_estimated_tokens;
    row.attempts++;
    roles.set(role, row);
    reported += total_tokens;
    local += attempt_estimated_tokens;
  }
  if (usage && complete && roles.size && usage.estimated === local && usage.used === reported + local) {
    usage.roles = Array.from(roles.values()).sort((a, b) => b.reported + b.estimated - a.reported - a.estimated);
  }
  return usage;
}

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
