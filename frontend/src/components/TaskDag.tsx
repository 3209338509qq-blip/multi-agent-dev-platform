import { Fragment, useMemo } from "react";
import type { Task } from "../api";

interface TaskDagProps {
  tasks: Task[];
  selectedId: string;
  onSelect: (id: string) => void;
  roles: Record<string, { name: string; code: string }>;
  taskStatus: Record<string, string>;
}

export default function TaskDag({ tasks, selectedId, onSelect, roles, taskStatus }: TaskDagProps) {
  const { layers, upstream, downstream } = useMemo(() => {
    const byId = new Map(tasks.map(t => [t.id, t]));
    const memo = new Map<string, number>();

    function depth(id: string, visiting: Set<string>): number {
      const cached = memo.get(id);
      if (cached !== undefined) return cached;
      if (visiting.has(id)) return 0;
      visiting.add(id);
      const task = byId.get(id);
      const deps = (task?.dependency_ids ?? []).filter(dep => byId.has(dep));
      const level = deps.length === 0 ? 0 : Math.max(...deps.map(dep => depth(dep, visiting))) + 1;
      visiting.delete(id);
      memo.set(id, level);
      return level;
    }

    const grouped = new Map<number, Task[]>();
    for (const task of tasks) {
      const level = depth(task.id, new Set());
      const bucket = grouped.get(level);
      if (bucket) bucket.push(task);
      else grouped.set(level, [task]);
    }
    const orderedLayers = Array.from(grouped.entries())
      .sort(([a], [b]) => a - b)
      .map(([, list]) => list);

    const up = new Set<string>();
    const down = new Set<string>();
    if (selectedId && byId.has(selectedId)) {
      const selected = byId.get(selectedId)!;
      for (const dep of selected.dependency_ids ?? []) {
        if (byId.has(dep)) up.add(dep);
      }
      for (const task of tasks) {
        if ((task.dependency_ids ?? []).includes(selectedId)) down.add(task.id);
      }
    }
    return { layers: orderedLayers, upstream: up, downstream: down };
  }, [tasks, selectedId]);

  return (
    <div className="dag-flow" aria-label="Agent 流水线阶段">
      {layers.map((layer, idx) => (
        <Fragment key={idx}>
          {idx > 0 && <span className="dag-connector" aria-hidden="true">→</span>}
          <div className="dag-layer" data-dag-layer={idx} data-parallel={layer.length > 1}>
            {layer.length > 1 && <span className="dag-parallel-tag">并行 ×{layer.length}</span>}
            {layer.map(t => {
              const role = roles[t.agent_role] ?? { name: t.agent_role, code: "··" };
              const relation = upstream.has(t.id) ? "upstream" : downstream.has(t.id) ? "downstream" : undefined;
              return (
                <button
                  key={t.id}
                  type="button"
                  className="pipeline-step"
                  data-status={t.status}
                  data-relation={relation}
                  aria-pressed={selectedId === t.id}
                  onClick={() => onSelect(selectedId === t.id ? "" : t.id)}
                >
                  <span className="pipeline-step-dot" aria-hidden="true" />
                  <span className="pipeline-step-copy">
                    <strong>{role.code} · {role.name}</strong>
                    <small>{taskStatus[t.status] ?? t.status}</small>
                  </span>
                </button>
              );
            })}
          </div>
        </Fragment>
      ))}
    </div>
  );
}
