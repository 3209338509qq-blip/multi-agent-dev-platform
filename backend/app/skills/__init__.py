"""Bundled Agent Skills. Project input selects IDs from this catalog."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from app.models import AgentRole

SKILL_ROLES = {
    "acceptance-plan": (AgentRole.PM, AgentRole.ARCHITECT),
    "webapp-testing": (AgentRole.BACKEND, AgentRole.FRONTEND),
    "verification-before-completion": (AgentRole.REVIEW,),
}
MAX_HEADER_BYTES = 4_096
MAX_INSTRUCTION_BYTES = 16_384
ROOT = Path(__file__).parent


@dataclass(frozen=True)
class AgentSkill:
    name: str
    title: str
    description: str
    roles: tuple[AgentRole, ...]
    source: str
    body_offset: int

    @property
    def instructions(self) -> str:
        return _instructions(self.name, self.body_offset)


@lru_cache(maxsize=len(SKILL_ROLES))
def _instructions(name: str, offset: int) -> str:
    with (ROOT / name / "SKILL.md").open("rb") as file:
        file.seek(offset)
        body = file.read(MAX_INSTRUCTION_BYTES + 1)
    if len(body) > MAX_INSTRUCTION_BYTES or not body.strip():
        raise ValueError(f"Invalid skill instruction size: {name}")
    return body.decode("utf-8").strip()


def _metadata(name: str) -> tuple[dict, int]:
    with (ROOT / name / "SKILL.md").open("rb") as file:
        if file.readline(6).rstrip(b"\r\n") != b"---":
            raise ValueError(f"Missing skill frontmatter: {name}")
        header = bytearray()
        while line := file.readline(MAX_HEADER_BYTES - len(header) + 1):
            if line.rstrip(b"\r\n") == b"---":
                return yaml.safe_load(header.decode("utf-8")), file.tell()
            header.extend(line)
            if len(header) > MAX_HEADER_BYTES:
                break
    raise ValueError(f"Missing or oversized skill frontmatter: {name}")


@lru_cache(maxsize=1)
def catalog() -> tuple[AgentSkill, ...]:
    skills = []
    for name, roles in SKILL_ROLES.items():
        metadata, offset = _metadata(name)
        description = metadata.get("description") if isinstance(metadata, dict) else None
        if (not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024
                or metadata.get("name") != name):
            raise ValueError(f"Invalid skill metadata: {name}")
        extra = metadata.get("metadata", {})
        skills.append(AgentSkill(name, extra["title"], description, roles, extra["source"], offset))
    return tuple(skills)


def validate_skill_ids(value: object) -> None:
    if not isinstance(value, list) or len(value) > len(SKILL_ROLES):
        raise ValueError("技能须从已安装目录中选择")
    if not all(isinstance(name, str) and name in SKILL_ROLES for name in value):
        raise ValueError("存在未安装的技能")
    if len(set(value)) != len(value):
        raise ValueError("技能不能重复选择")


def active_skills(value: object, role: AgentRole) -> tuple[AgentSkill, ...]:
    # Old rows may predate validation or refer to a removed skill.
    if not isinstance(value, list) or not value:
        return ()
    return tuple(skill for skill in catalog() if skill.name in value and role in skill.roles)
