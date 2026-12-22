"""Bundled and user-defined Agent Skills. Project input selects IDs from this catalog."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

import yaml

from app.config import get_settings
from app.models import AgentRole
from app.services.workspace_files import FileChanged, regular_file, write_bytes

SKILL_ROLES = {
    "acceptance-plan": (AgentRole.PM, AgentRole.ARCHITECT),
    "webapp-testing": (AgentRole.BACKEND, AgentRole.FRONTEND),
    "verification-before-completion": (AgentRole.REVIEW,),
}
ALLOWED_SKILL_ROLES = {
    AgentRole.PM, AgentRole.ARCHITECT, AgentRole.BACKEND, AgentRole.FRONTEND, AgentRole.REVIEW,
}
SKILL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,48}$")
MAX_HEADER_BYTES = 4_096
MAX_INSTRUCTION_BYTES = 16_384
# Two frontmatter delimiters plus two line breaks around the body, including CRLF.
MAX_DOCUMENT_BYTES = MAX_HEADER_BYTES + MAX_INSTRUCTION_BYTES + 14
ROOT = Path(__file__).parent
_catalog_lock = RLock()


class SkillProtected(PermissionError):
    """A policy restriction whose explanation may be shown to the user."""


@dataclass(frozen=True)
class AgentSkill:
    name: str
    title: str
    description: str
    roles: tuple[AgentRole, ...]
    source: str
    file_path: Path
    builtin: bool
    instructions: str = field(repr=False)
    revision: str


def _parse_skill(path: Path, data: bytes, *, builtin: bool = False) -> AgentSkill:
    """Read metadata, prompt and revision from one bounded, immutable snapshot."""
    name = path.parent.name
    file = BytesIO(data)
    if file.readline().rstrip(b"\r\n") != b"---":
        raise ValueError(f"Missing skill frontmatter: {name}")
    header = bytearray()
    for line in file:
        if line.rstrip(b"\r\n") == b"---":
            break
        header.extend(line)
        if len(header) > MAX_HEADER_BYTES:
            raise ValueError(f"Oversized skill frontmatter: {name}")
    else:
        raise ValueError(f"Missing skill frontmatter: {name}")
    metadata = yaml.safe_load(header.decode("utf-8"))
    if not isinstance(metadata, dict) or metadata.get("name") != name:
        raise ValueError(f"Invalid skill name: {name}")
    description = metadata.get("description")
    extra = metadata.get("metadata")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024 or not isinstance(extra, dict):
        raise ValueError(f"Invalid skill metadata: {name}")
    title = extra.get("title") or name
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"Invalid skill title: {name}")
    if builtin:
        roles = SKILL_ROLES[name]
    else:
        values = extra.get("roles")
        if not isinstance(values, list):
            raise ValueError(f"Invalid skill roles: {name}")
        roles = tuple(dict.fromkeys(AgentRole(r) for r in values if isinstance(r, str) and r in ALLOWED_SKILL_ROLES))
        if not roles:
            raise ValueError(f"Missing skill roles: {name}")
    raw = file.read()
    instructions = raw.decode("utf-8").strip()
    if not instructions or len(raw) > MAX_INSTRUCTION_BYTES + 4 or len(raw.strip()) > MAX_INSTRUCTION_BYTES:
        raise ValueError(f"Invalid skill instruction size: {name}")
    return AgentSkill(
        name=name, title=title.strip(), description=description.strip(),
        roles=roles, source=extra["source"] if builtin else "custom", file_path=path, builtin=builtin,
        instructions=instructions, revision=sha256(data).hexdigest(),
    )


def _read_skill(root: Path, name: str, *, builtin: bool = False) -> AgentSkill:
    relative = Path(name) / "SKILL.md"
    # Package managers may hard-link trusted bundled resources into an environment.
    with ((root / relative).open("rb") if builtin else regular_file(root, relative)) as stream:
        data = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"Oversized skill document: {name}")
    return _parse_skill(root / relative, data, builtin=builtin)


@lru_cache(maxsize=1)
def _bundled_catalog() -> tuple[AgentSkill, ...]:
    return tuple(_read_skill(ROOT, name, builtin=True) for name in SKILL_ROLES)


def custom_skills_dir() -> Path:
    return Path(get_settings().workspace_root).resolve() / ".skills"


def _catalog(names: set[str] | None = None) -> tuple[AgentSkill, ...]:
    """Enumerate the directory only for the list view. Preserve catalog order in prompts."""
    skills = [skill for skill in _bundled_catalog() if names is None or skill.name in names]
    if names is not None and names.issubset(SKILL_ROLES):
        return tuple(skills)
    base = custom_skills_dir()
    with _catalog_lock:
        if base.is_symlink() or not base.is_dir():
            return tuple(skills)
        candidates = names if names is not None else {entry.name for entry in base.iterdir()}
        for name in sorted(candidates):
            if name in SKILL_ROLES or not SKILL_SLUG_RE.fullmatch(name):
                continue
            try:
                skills.append(_read_skill(base, name))
            except (OSError, ValueError, yaml.YAMLError, RecursionError, OverflowError):
                # Missing, malformed or linked files cannot participate in prompts.
                continue
    return tuple(skills)


def catalog() -> tuple[AgentSkill, ...]:
    return _catalog()


def get_skill(name: str) -> AgentSkill | None:
    return next(iter(_catalog({name})), None)


def _render_skill(
    path: Path, title: str, description: str, roles: list[str], instructions: str,
) -> tuple[AgentSkill, bytes]:
    title, description, instructions = title.strip(), description.strip(), instructions.strip()
    if not title or len(title) > 80:
        raise ValueError("技能标题长度须在 1-80 字符之间")
    if not description or len(description) > 1024:
        raise ValueError("技能简介长度须在 1-1024 字符之间")
    if not instructions or len(instructions.encode("utf-8")) > MAX_INSTRUCTION_BYTES:
        raise ValueError("技能指令不能为空且不能超过 16 KiB")
    dedup_roles = list(dict.fromkeys(roles))
    if not dedup_roles or any(r not in ALLOWED_SKILL_ROLES for r in dedup_roles):
        raise ValueError("请至少选择一个合法的适用 Agent 角色")
    frontmatter = yaml.safe_dump(
        {
            "name": path.parent.name,
            "description": description,
            "metadata": {"title": title, "roles": dedup_roles, "source": "custom"},
        },
        allow_unicode=True,
        sort_keys=False,
    )
    if len(frontmatter.encode()) > MAX_HEADER_BYTES:
        raise ValueError("技能元数据超过 4 KiB，请缩短简介")
    data = f"---\n{frontmatter}---\n\n{instructions}\n".encode()
    return _parse_skill(path, data), data


def create_custom_skill(
    name: str, title: str, description: str, roles: list[str], instructions: str,
) -> AgentSkill:
    slug = name.strip().lower()
    if not SKILL_SLUG_RE.fullmatch(slug):
        raise ValueError("技能标识仅支持小写字母、数字和连字符（2-49 位，以字母或数字开头）")
    if slug in SKILL_ROLES:
        raise ValueError("不能覆盖系统内置技能")
    base = custom_skills_dir()
    target_dir = base / slug
    skill, data = _render_skill(target_dir / "SKILL.md", title, description, roles, instructions)
    with _catalog_lock:
        if base.is_symlink():
            raise ValueError("自定义技能目录不能是符号链接")
        base.mkdir(parents=True, exist_ok=True)
        if target_dir.exists() or target_dir.is_symlink():
            raise ValueError(f"自定义技能 {slug} 已存在")
        with TemporaryDirectory(prefix=".staging-", dir=base) as staging:
            staged = Path(staging) / slug
            staged.mkdir()
            (staged / "SKILL.md").write_bytes(data)
            staged.rename(target_dir)
    return skill


def _editable_path(name: str, expected_revision: str | None) -> Path:
    slug = name.strip().lower()
    if slug in SKILL_ROLES:
        raise SkillProtected("系统内置技能不可修改或删除")
    if not SKILL_SLUG_RE.fullmatch(slug):
        raise FileNotFoundError("技能不存在")
    base = custom_skills_dir()
    path = base / slug / "SKILL.md"
    if base.is_symlink() or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        if expected_revision is not None:
            raise FileChanged()
        raise FileNotFoundError("技能不存在")
    return path


def update_custom_skill(
    name: str, title: str, description: str, roles: list[str], instructions: str,
    expected_revision: str | None = None,
) -> AgentSkill:
    with _catalog_lock:
        path = _editable_path(name, expected_revision)
        skill, data = _render_skill(path, title, description, roles, instructions)
        base = path.parent.parent
        write_bytes(base, path.relative_to(base), data, create=False, expected_revision=expected_revision)
        return skill


def delete_custom_skill(name: str, expected_revision: str | None = None) -> None:
    with _catalog_lock:
        path = _editable_path(name, expected_revision)
        if any(child != path for child in path.parent.iterdir()):
            raise SkillProtected("技能目录包含其他文件，请先移走后再删除")
        if expected_revision is not None:
            base = path.parent.parent
            with regular_file(base, path.relative_to(base)) as stream:
                if sha256(stream.read(MAX_DOCUMENT_BYTES + 1)).hexdigest() != expected_revision:
                    raise FileChanged()
        path.unlink()
        path.parent.rmdir()


def validate_skill_ids(value: object) -> None:
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ValueError("技能须从已安装目录中选择")
    names = set(value)
    if len(names) != len(value):
        raise ValueError("技能不能重复选择")
    if len(_catalog(names)) != len(names):
        raise ValueError("存在未安装的技能")


def active_skills(value: object, role: AgentRole) -> tuple[AgentSkill, ...]:
    # Old rows may predate validation or refer to a removed skill.
    if not isinstance(value, list) or not value:
        return ()
    names = {name for name in value if isinstance(name, str)}
    return tuple(skill for skill in _catalog(names) if role in skill.roles)
