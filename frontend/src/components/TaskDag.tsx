import { Fragment } from "react";
import { ROLES, TASK_STATUS, type buildTaskGraph } from "./taskGraph";

interface TaskDagProps {
  graph: ReturnType<typeof buildTaskGraph>;
  selectedId: string;
  onSelect: (id: string) => void;
}

export default function TaskDag({ graph, selectedId, onSelect }: TaskDagProps) {
  const { layers, byId, children, unresolved } = graph;
  const upstream = byId.get(selectedId)?.dependency_ids;
  const downstream = children.get(selectedId);
  return (
    <>
      {unresolved.length > 0 && <p role="alert" className="error-note">
        {unresolved.length} 项任务存在缺失或循环依赖，已保留在任务列表末尾。
      </p>}
      <div className="dag-flow" role="group" aria-label="Agent 流水线阶段" data-long={layers.length > 6}>
        {layers.map((layer, idx) => (
          <Fragment key={idx}>
            {idx > 0 && <span className="dag-connector" aria-hidden="true">→</span>}
            <div className="dag-layer" data-dag-layer={idx} data-parallel={layer.length > 1}>
              <span className="dag-label">阶段 {idx + 1}{layer.length > 1 && ` · 并行 ×${layer.length}`}</span>
              {layer.map(t => {
                const role = ROLES[t.agent_role] ?? { name: t.agent_role, code: "··" };
                const relation = upstream?.includes(t.id) ? "upstream" : downstream?.has(t.id) ? "downstream" : undefined;
                return (
                  <button key={t.id} type="button" className="pipeline-step"
                    data-status={t.status} data-relation={relation} aria-pressed={selectedId === t.id}
                    aria-label={`${role.code} · ${role.name} ${TASK_STATUS[t.status] ?? t.status}`}
                    onClick={() => onSelect(selectedId === t.id ? "" : t.id)}>
                    <span className="pipeline-step-copy">
                      <strong><span>{role.code} · </span>{role.name}</strong>
                      <small><span className="pipeline-step-dot" />{TASK_STATUS[t.status] ?? t.status}</small>
                    </span>
                  </button>
                );
              })}
            </div>
          </Fragment>
        ))}
      </div>
    </>
  );
}
