"""Pydantic 请求/响应模型与 Agent 产物契约。

所有 API 输入输出都通过此处的 schema 校验，确保类型安全与 OpenAPI 文档自动生成。
"""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Annotated, Any, Literal
from pydantic import BaseModel, Field, AfterValidator, ConfigDict, model_validator

from app.models import AgentRole, ProjectStatus, RunStatus, TaskStatus


def _utc(value: datetime) -> datetime:
    # SQLite drops timezone information. A naive JSON timestamp would be read as
    # browser-local time, even though the database value is UTC.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


Timestamp = Annotated[datetime, AfterValidator(_utc)]


class ProjectFork(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., min_length=1, max_length=255)
    requirement: str = Field(..., min_length=1)


class ProjectCreate(ProjectFork):
    model_config = ConfigDict(extra="ignore")
    description: str = Field(default="")
    config: dict[str, Any] = Field(default_factory=dict)


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    agent_role: AgentRole
    title: str
    description: str
    status: TaskStatus
    priority: int
    retry_count: int
    max_retries: int
    input_data: dict[str, Any] | None = None
    output_data: dict[str, Any] | None = None
    error: str | None = None
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None
    created_at: Timestamp
    dependency_ids: list[str] = Field(default_factory=list)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    description: str
    status: ProjectStatus
    requirement: str
    workspace_path: str
    config: dict[str, Any]
    created_at: Timestamp
    updated_at: Timestamp


class ProjectDetailOut(ProjectOut):
    tasks: list[TaskOut] = Field(default_factory=list)


class ProjectSearch(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    query: str = Field("", max_length=255, pattern=r"^[^\x00]*$")
    include_match: bool = Field(False, strict=True)
    scope: Literal["all", "name"] = "all"
    category: Literal["all", "active", "planning", "completed", "failed", "cancelled"] = "all"
    stage: AgentRole | None = None
    sort: Literal["updated", "created", "name"] = "updated"
    page: int = Field(1, ge=1, strict=True)
    limit: int = Field(12, ge=1, le=50, strict=True)

    @model_validator(mode="after")
    def check_stage(self):
        if self.stage and self.category not in ("active", "failed"):
            raise ValueError("只能按执行中或失败的环节筛选")
        return self


class ProjectStage(BaseModel):
    role: AgentRole
    status: Literal["running", "retrying", "failed"]
    count: int


class ProjectSummary(BaseModel):
    id: str
    name: str
    status: ProjectStatus
    requirement: str
    match_excerpt: str | None = None
    created_at: Timestamp
    updated_at: Timestamp
    task_count: int
    completed_tasks: int
    stages: list[ProjectStage]
    blocked_tasks: int


class ProjectPage(BaseModel):
    total: int
    active: int
    failed: int
    completed: int
    matched: int
    page: int
    items: list[ProjectSummary]


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    task_id: str
    agent_role: AgentRole
    status: RunStatus
    model: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int = 0
    estimated_tokens: int | None = None
    duration_ms: int
    error: str | None
    started_at: Timestamp
    finished_at: Timestamp | None


class AgentRunPage(BaseModel):
    total: int
    items: list[AgentRunOut]


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    seq: int
    type: str
    task_id: str | None = None
    run_id: str | None = None
    payload: dict[str, Any] | None = None
    ts: Timestamp


class ProjectIterateRequest(BaseModel):
    feedback: str = Field(..., min_length=1, max_length=4000)


class GitHubPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_account: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_-]*$")
    repo_name: str = Field(..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")
    private: bool = Field(default=True, strict=True)
    description: str = Field(default="", max_length=350)


class ProjectMetricsOut(BaseModel):
    project_id: str
    total_runs: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_tokens: int
    estimated_tokens: int = Field(default=0, description="已结束运行中未上报部分的本地估算，不计入 total_tokens")
    total_duration_ms: int
    runs: list[AgentRunOut] = Field(default_factory=list)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    requirement: str | None = Field(default=None, min_length=1)
    skill_ids: list[str] | None = None


class ArtifactUpdateRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=512)
    content: str = Field(..., max_length=262144)
    expected_revision: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class RestoreFileRequest(BaseModel):
    expected_revision: str | None = Field(None, pattern=r"^(missing|[0-9a-f]{64})$")
    path: str = Field(..., min_length=1, max_length=512)
