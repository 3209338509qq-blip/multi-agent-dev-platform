import type { Task } from "../api";

export const TASK_STATUS: Record<string, string> = {
  pending: "等待", running: "执行中", success: "成功", failed: "失败",
  retrying: "重试中", blocked: "阻塞", cancelled: "已取消",
};

export const ROLES: Record<string, { name: string; code: string }> = {
  pm: { name: "需求分析", code: "PM" }, architect: { name: "架构设计", code: "AR" },
  backend: { name: "后端开发", code: "BE" }, frontend: { name: "前端开发", code: "FE" },
  test: { name: "自动测试", code: "QA" }, review: { name: "代码审查", code: "CR" },
  debug: { name: "问题修复", code: "DB" }, git: { name: "Git 交付", code: "GT" },
};

// Compute once per task snapshot. Selection only changes highlighting, never stage order.
export function buildTaskGraph(tasks: Task[]) {
  const byId = new Map(tasks.map(task => [task.id, task]));
  const pending = new Map<string, number>();
  const children = new Map<string, Set<string>>();
  for (const task of tasks) {
    const parents = new Set(task.dependency_ids);
    pending.set(task.id, parents.size);
    for (const parent of parents) {
      if (!children.has(parent)) children.set(parent, new Set());
      children.get(parent)!.add(task.id);
    }
  }

  const layers: Task[][] = [];
  let ready = tasks.filter(task => !pending.get(task.id));
  while (ready.length) {
    layers.push(ready);
    const next: Task[] = [];
    for (const task of ready) {
      pending.delete(task.id);
      for (const child of children.get(task.id) ?? []) {
        const remaining = pending.get(child)! - 1;
        pending.set(child, remaining);
        if (remaining === 0) next.push(byId.get(child)!);
      }
    }
    ready = next;
  }

  // Keep damaged historical data inspectable without inventing a valid stage.
  const unresolved = tasks.filter(task => pending.has(task.id));
  return { layers, byId, children, unresolved, ordered: [...layers.flat(), ...unresolved] };
}
