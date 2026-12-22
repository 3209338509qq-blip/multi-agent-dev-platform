"""校验 PM 任务计划；当前计划使用唯一角色名引用依赖。"""
from graphlib import CycleError, TopologicalSorter

REQUIRED_DEPENDENCIES = {
    "architect": set(),
    "backend": {"architect"},
    "frontend": {"architect"},
    "test": {"backend", "frontend"},
    "review": {"test"},
    "git": {"review"},
}


def validate_task_plan(tasks: list[dict], *, legacy: bool = False) -> list[dict]:
    """校验任务计划，返回包含实际 PM 依赖的计划。"""
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("PM 未生成有效任务列表")
    graph: dict[str, set[str]] = {"pm": set()}
    plan = []
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("任务必须是 JSON 对象")
        role = task.get("role")
        if not isinstance(role, str) or role not in {*REQUIRED_DEPENDENCIES, "debug"}:
            raise ValueError("未知任务角色")
        if role == "debug" and not legacy:
            raise ValueError("debug 由测试失败自动触发，不允许作为独立任务")
        if role in graph:
            raise ValueError(f"任务角色重复：{role}；当前每个角色只支持一个任务")
        # The PM result and all downstream tasks share a database transaction.
        # Reject unpersistable fields here, while the PM attempt can still retry.
        title = task.get("title", f"{role} task")
        description = task.get("description", "")
        if not isinstance(title, str) or not title.strip() or len(title) > 512 or "\x00" in title:
            raise ValueError(f"{role} 的 title 应为 1 至 512 个字符的有效文本")
        if not isinstance(description, str) or "\x00" in description:
            raise ValueError(f"{role} 的 description 应为有效文本")
        deps = task.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
            raise ValueError(f"{role} 的 depends_on 必须是角色名列表")
        if legacy:
            deps = [dep.removesuffix("_task_id_placeholder") for dep in deps]
        if role == "architect":
            deps = [*deps, "pm"]
        graph[role] = set(deps)
        plan.append({**task, "depends_on": list(dict.fromkeys(deps))})
    for role, deps in graph.items():
        unknown = deps - graph.keys()
        if unknown:
            raise ValueError(f"{role} 依赖不存在的角色")
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError("任务依赖存在环") from exc
    if legacy:
        return plan
    missing = REQUIRED_DEPENDENCIES.keys() - graph.keys()
    if missing:
        raise ValueError(f"计划缺少必需角色：{', '.join(sorted(missing))}")
    if tasks[0]["role"] != "architect":
        raise ValueError("第一个任务必须是 architect")
    for role, required in REQUIRED_DEPENDENCIES.items():
        if not required <= graph[role]:
            raise ValueError(f"{role} 必须依赖：{', '.join(sorted(required))}")
    return plan
