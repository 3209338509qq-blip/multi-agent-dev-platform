"""项目交付报告生成器：汇总任务状态、测试统计、代码审查结论、运行指标与交付元信息（绝不包含密钥）。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence
import re

from app.models import Project, Task
from app.schemas import AgentRunOut

STATUS_LABELS = {
    "planning": "待启动",
    "architecting": "架构设计中",
    "coding": "编码中",
    "testing": "测试中",
    "reviewing": "审查中",
    "completed": "已交付",
    "failed": "失败",
    "cancelled": "已取消",
    "pending": "等待",
    "running": "执行中",
    "success": "成功",
    "retrying": "重试中",
    "blocked": "阻塞",
}

ROLE_LABELS = {
    "pm": "需求分析 (PM)",
    "architect": "架构设计 (Architect)",
    "backend": "后端开发 (Backend)",
    "frontend": "前端开发 (Frontend)",
    "test": "自动测试 (Test)",
    "review": "代码审查 (Review)",
    "debug": "自动修复 (Debug)",
    "git": "Git 交付 (Git)",
}

SEVERITY_LABELS = {"high": "高", "medium": "中", "low": "低"}


def _format_duration(ms: int) -> str:
    if ms < 1000:
        return f"{ms}ms"
    sec = ms / 1000
    if sec < 60:
        return f"{sec:.1f}s"
    minutes, seconds = divmod(round(sec), 60)
    return f"{minutes}m{seconds}s"


def _iso_utc(dt: datetime | None) -> str:
    if dt is None:
        return "—"
    aware = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _test_summary(data: Any) -> str:
    if not isinstance(data, dict):
        return "暂无记录"
    if data.get("status") in ("blocked", "pending"):
        return "未执行测试"
    if data.get("status") == "cancelled":
        return "测试已取消"
    if data.get("phase") in ("environment", "install"):
        return "环境创建失败" if data["phase"] == "environment" else "依赖安装失败"
    if data.get("smoke_only"):
        return "仅基础检查"
    if data.get("report_valid") is False:
        return "测试报告缺失或无效"
    counts = [data.get(key) for key in ("passed", "failed", "skipped", "total")]
    if (not data.get("report_valid") or not all(type(n) is int and n >= 0 for n in counts)
            or sum(counts[:3]) != counts[3]):
        return "暂无有效统计"
    passed, failed, skipped, total = counts
    text = f"通过 {passed}/{total}，失败 {failed}，跳过 {skipped}"
    if failed or not passed or data.get("status") == "failed" or data.get("exit_code"):
        text = "未通过 · " + text
    if type(data.get("exit_code")) is int and data["exit_code"]:
        text += f" · 退出码 {data['exit_code']}"
    return ("沿用上次结果 · " if data.get("reused") else "") + text


def _history_row(row: Any) -> str:
    delivery = row.payload.get("delivery") if isinstance(row.payload, dict) else None
    if not isinstance(delivery, dict):
        delivery = {}
    status = STATUS_LABELS.get(row.type.removeprefix("project_"), "未知")
    test = _test_summary(delivery.get("tests"))
    if delivery.get("retest_reason") == "source_changed":
        test = "源码已变化 · " + test
    elif delivery.get("retest_reason") == "environment_changed":
        test = "测试环境已变化或无法确认 · " + test
    elif delivery.get("retest_reason") == "missing_revision":
        test = "缺少源码版本 · " + test
    checks = delivery.get("tests")
    if isinstance(checks, dict) and checks.get("sandbox") == "docker":
        image = checks.get("image_id")
        test += " · Docker"
        if isinstance(image, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            test += f" `{image}`"
    elif isinstance(checks, dict) and checks.get("sandbox") == "local":
        test += " · 本地"
    verdict = {"APPROVE": "通过", "REQUEST_CHANGES": "要求修改",
               "FILES_CHECKED": "仅核对示例文件"}.get(str(delivery.get("verdict")), "—")
    if delivery.get("review_reused") and verdict != "—":
        verdict = "沿用上次结果 · " + verdict
    commit = delivery.get("commit")
    if (row.type != "project_completed" or not isinstance(commit, str)
            or not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", commit)):
        commit = "—"
    return f"| {row.id} | {_iso_utc(row.ts)} | {status} | {test} | {verdict} | {commit} |"


def build_project_report(
    project: Project, tasks: list[Task], runs: list[AgentRunOut], *,
    estimated: int, starts: int, loaded_skills: set[str] | None, history: Sequence[Any],
) -> str:
    status_val = project.status.value if hasattr(project.status, "value") else str(project.status)
    status_label = STATUS_LABELS.get(status_val, status_val)

    total_prompt = sum(r.prompt_tokens or 0 for r in runs)
    total_completion = sum(r.completion_tokens or 0 for r in runs)
    total_tokens = sum(r.total_tokens for r in runs)
    total_duration_ms = sum(r.duration_ms or 0 for r in runs)

    cfg: dict[str, Any] = project.config or {}
    github_url = cfg.get("github_url") if isinstance(cfg.get("github_url"), str) else ""
    skill_ids = cfg.get("skill_ids") if isinstance(cfg.get("skill_ids"), list) else []

    latest_skills = "暂无记录" if loaded_skills is None else "、".join(sorted(loaded_skills)) or "无"
    lines = [
        f"# {project.name} · 交付报告",
        "",
        f"- **项目 ID**：`{project.id}`",
        f"- **当前状态**：{status_label} (`{status_val}`)",
        f"- **创建时间**：{_iso_utc(project.created_at)}",
        f"- **更新时间**：{_iso_utc(project.updated_at)}",
        f"- **当前配置的技能**：{', '.join(str(s) for s in skill_ids) if skill_ids else '无'}",
        f"- **最近一次运行加载的技能**：{latest_skills}",
    ]
    if github_url:
        lines.append(f"- **GitHub 仓库**：{github_url}")

    lines.extend([
        "",
        "## 一、原始需求与迭代记录",
        "",
        project.requirement.strip() or "（无需求描述）",
        "",
        "## 二、运行指标汇总",
        "",
        "| 指标 | 数值 |",
        "| :--- | :--- |",
        f"| 项目启动次数 | {starts} |",
        f"| Agent 执行次数（含重试） | {len(runs)} |",
        f"| Agent 累计耗时（含并行任务） | {_format_duration(total_duration_ms)} |",
        f"| 服务商上报 Token（输入 / 输出 / 合计） | {total_prompt:,} / {total_completion:,} / {total_tokens:,} |",
        *([f"| 已结束运行中未上报部分（本地估算，仅用于预算） | {estimated:,} Token |"] if estimated else []),
        "",
        "## 三、任务流水线明细",
        "",
        "| 角色 | 任务标题 | 状态 | 重试 | 备注 / 错误 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ])

    for task in tasks:
        role_val = task.agent_role.value if hasattr(task.agent_role, "value") else str(task.agent_role)
        t_status = task.status.value if hasattr(task.status, "value") else str(task.status)
        role_label = ROLE_LABELS.get(role_val, role_val)
        st_label = STATUS_LABELS.get(t_status, t_status)
        note = (task.error or "").replace("\n", " ").replace("|", "\\|").strip()[:120] or "—"
        title = task.title.replace("|", "\\|")
        lines.append(f"| {role_label} | {title} | {st_label} | {task.retry_count}/{task.max_retries} | {note} |")

    # 自动测试摘要
    test_tasks = [t for t in tasks if (t.agent_role.value if hasattr(t.agent_role, "value") else str(t.agent_role)) == "test"]
    if test_tasks:
        lines.extend(["", "## 四、自动测试结果", ""])
        if any(getattr(t.agent_role, "value", t.agent_role) == "frontend" for t in tasks):
            lines.extend(["本节统计后端 pytest 用例。网页交互需另行验证，请用交付版本检查连续操作、错误恢复和刷新后的结果。", ""])
        for t in test_tasks:
            data = t.output_data or {}
            if all(isinstance(data.get(k), int) for k in ("passed", "failed", "skipped", "total")):
                lines.append(
                    f"- **用例统计**：通过 {data['passed']} / 失败 {data['failed']} / 跳过 {data['skipped']} / 共 {data['total']} 项"
                )
            if data.get("sandbox") in ("docker", "local"):
                lines.append(f"- **执行环境**：{'Docker 容器沙箱' if data['sandbox'] == 'docker' else '本地隔离虚拟环境'}")
            if data.get("smoke_only") is True:
                lines.append("- **提示**：仅执行了基础诊断检查，未运行项目业务测试。")
            if "exit_code" in data:
                lines.append(f"- **退出码**：`{data['exit_code']}`")

    # 代码审查摘要
    review_tasks = [t for t in tasks if (t.agent_role.value if hasattr(t.agent_role, "value") else str(t.agent_role)) == "review"]
    if review_tasks:
        lines.extend(["", "## 五、代码审查结论", ""])
        for t in review_tasks:
            data = t.output_data or {}
            verdict = data.get("verdict")
            verdict_text = {"APPROVE": "审查通过 (APPROVE)", "REQUEST_CHANGES": "需要修改 (REQUEST_CHANGES)",
                            "FILES_CHECKED": "仅核对示例文件"}.get(str(verdict), "暂无结论")
            lines.append(f"- **结论**：{verdict_text}")
            if isinstance(data.get("summary"), str) and data["summary"].strip():
                lines.append(f"- **总结**：{data['summary'].strip()}")
            issues = data.get("issues")
            if isinstance(issues, list) and issues:
                lines.append(f"- **发现问题（{len(issues)} 项）**：")
                for idx, raw in enumerate(issues, 1):
                    if isinstance(raw, dict):
                        sev = SEVERITY_LABELS.get(str(raw.get("severity", "")), str(raw.get("severity", "")))
                        loc = ":".join(str(x) for x in (raw.get("file", ""), raw.get("line", "")) if str(x).strip())
                        desc = str(raw.get("description", "")).strip() or "未提供描述"
                        prefix = f"[{sev}] " if sev else ""
                        loc_text = f"`{loc}` " if loc else ""
                        lines.append(f"  {idx}. {prefix}{loc_text}{desc}")
                    else:
                        lines.append(f"  {idx}. {str(raw).strip()}")

    # Git 交付记录
    git_tasks = [t for t in tasks if (t.agent_role.value if hasattr(t.agent_role, "value") else str(t.agent_role)) == "git"]
    commit_hash = next(
        (value for t in git_tasks if t.status.value == "success" for key in ("hash", "head")
         if isinstance(value := (t.output_data or {}).get(key), str) and value),
        None,
    )
    if commit_hash:
        lines.extend([
            "",
            "## 六、Git 交付记录",
            "",
            f"- **本地提交哈希**：`{commit_hash}`",
        ])

    if history:
        lines.extend([
            "", "## 历次运行结果", "",
            "按结束事件排序。历史记录反映运行结束时的结果，后续工作区修改不在验证范围内。", "",
            "| 事件编号 | 结束时间 | 状态 | 测试 | 审查 | 交付提交 |",
            "| --- | --- | --- | --- | --- | --- |",
            *(_history_row(row) for row in history),
        ])

    lines.extend([
        "",
        "---",
        f"*由 MADP (Multi-Agent Dev Platform) 自动生成 · {_iso_utc(datetime.now(timezone.utc))}*",
        "",
    ])
    return "\n".join(lines)
