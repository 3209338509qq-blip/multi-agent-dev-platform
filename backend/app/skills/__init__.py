"""Bundled and user-defined Agent Skills. Project input selects IDs from this catalog."""
from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock

import yaml

from app.config import get_settings
from app.models import AgentRole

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
ROOT = Path(__file__).parent
_catalog_lock = RLock()


@dataclass(frozen=True)
class AgentSkill:
    name: str
    title: str
    description: str
    roles: tuple[AgentRole, ...]
    source: str
    body_offset: int
    file_path: Path
    builtin: bool = True
    _body: str | None = field(default=None, repr=False)

    @property
    def instructions(self) -> str:
        if self._body is not None:
            return self._body
        return _read_instructions(self.file_path, self.body_offset, self.name)


def _read_instructions(file_path: Path, offset: int, name: str) -> str:
    with file_path.open("rb") as file:
        file.seek(offset)
        # Older custom files wrap the instructions in two line breaks (LF or CRLF).
        raw = file.read(MAX_INSTRUCTION_BYTES + 5)
    body = raw.strip()
    if len(raw) > MAX_INSTRUCTION_BYTES + 4 or len(body) > MAX_INSTRUCTION_BYTES or not body:
        raise ValueError(f"Invalid skill instruction size: {name}")
    return body.decode("utf-8").strip()


def _metadata_from_file(file_path: Path, name: str) -> tuple[dict, int]:
    with file_path.open("rb") as file:
        if file.readline(6).rstrip(b"\r\n") != b"---":
            raise ValueError(f"Missing skill frontmatter: {name}")
        header = bytearray()
        while line := file.readline(MAX_HEADER_BYTES - len(header) + 5):
            if line.rstrip(b"\r\n") == b"---":
                return yaml.safe_load(header.decode("utf-8")), file.tell()
            header.extend(line)
            if len(header) > MAX_HEADER_BYTES:
                break
    raise ValueError(f"Missing or oversized skill frontmatter: {name}")


@lru_cache(maxsize=1)
def _bundled_catalog() -> tuple[AgentSkill, ...]:
    skills = []
    for name, roles in SKILL_ROLES.items():
        fpath = ROOT / name / "SKILL.md"
        metadata, offset = _metadata_from_file(fpath, name)
        description = metadata.get("description") if isinstance(metadata, dict) else None
        if (not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024
                or metadata.get("name") != name):
            raise ValueError(f"Invalid skill metadata: {name}")
        extra = metadata.get("metadata", {})
        skills.append(AgentSkill(name, extra["title"], description, roles, extra["source"], offset, fpath, True))
    return tuple(skills)


def custom_skills_dir() -> Path:
    return Path(get_settings().workspace_root).resolve() / ".skills"


def _custom_catalog() -> tuple[AgentSkill, ...]:
    base = custom_skills_dir()
    if base.is_symlink() or not base.is_dir():
        return ()
    skills: list[AgentSkill] = []
    for entry in sorted(base.iterdir()):
        if entry.is_symlink() or not entry.is_dir() or not SKILL_SLUG_RE.fullmatch(entry.name):
            continue
        if entry.name in SKILL_ROLES:
            continue
        fpath = entry / "SKILL.md"
        if fpath.is_symlink() or not fpath.is_file():
            continue
        try:
            metadata, offset = _metadata_from_file(fpath, entry.name)
            if not isinstance(metadata, dict) or metadata.get("name") != entry.name:
                continue
            description = metadata.get("description")
            if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
                continue
            extra = metadata.get("metadata") or {}
            title = str(extra.get("title") or entry.name).strip()
            raw_roles = extra.get("roles") or []
            roles = tuple(
                AgentRole(r) for r in raw_roles
                if isinstance(r, str) and r in {role.value for role in ALLOWED_SKILL_ROLES}
            )
            if not roles:
                continue
            # An in-flight Agent keeps the selected version if the file is later deleted.
            body = _read_instructions(fpath, offset, entry.name)
            skills.append(AgentSkill(
                entry.name, title, description.strip(), roles, "custom", offset, fpath, False, body,
            ))
        except Exception:
            continue
    return tuple(skills)


def catalog() -> tuple[AgentSkill, ...]:
    with _catalog_lock:
        return _bundled_catalog() + _custom_catalog()


def get_skill(name: str) -> AgentSkill | None:
    return next((s for s in catalog() if s.name == name), None)


def _validate_and_render_skill(
    slug: str, title: str, description: str, roles: list[str], instructions: str,
) -> tuple[str, str, str, list[str], str, str]:
    clean_title = title.strip()
    clean_desc = description.strip()
    clean_body = instructions.strip()
    if not clean_title or len(clean_title) > 80:
        raise ValueError("技能标题长度须在 1-80 字符之间")
    if not clean_desc or len(clean_desc) > 1024:
        raise ValueError("技能简介长度须在 1-1024 字符之间")
    if not clean_body or len(clean_body.encode("utf-8")) > MAX_INSTRUCTION_BYTES:
        raise ValueError("技能指令不能为空且不能超过 16 KiB")
    valid_role_values = {r.value for r in ALLOWED_SKILL_ROLES}
    dedup_roles = list(dict.fromkeys(roles))
    if not dedup_roles or any(r not in valid_role_values for r in dedup_roles):
        raise ValueError("请至少选择一个合法的适用 Agent 角色")
    frontmatter = yaml.safe_dump(
        {
            "name": slug,
            "description": clean_desc,
            "metadata": {"title": clean_title, "roles": dedup_roles, "source": "custom"},
        },
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    if len(f"{frontmatter}\n".encode()) > MAX_HEADER_BYTES:
        raise ValueError("技能元数据超过 4 KiB，请缩短简介")
    header = f"---\n{frontmatter}\n---\n"
    return clean_title, clean_desc, clean_body, dedup_roles, header, f"{header}\n{clean_body}\n"


def create_custom_skill(
    name: str, title: str, description: str, roles: list[str], instructions: str,
) -> AgentSkill:
    slug = name.strip().lower()
    if not SKILL_SLUG_RE.fullmatch(slug):
        raise ValueError("技能标识仅支持小写字母、数字和连字符（2-49 位，以字母或数字开头）")
    if slug in SKILL_ROLES:
        raise ValueError("不能覆盖系统内置技能")
    clean_title, clean_desc, clean_body, dedup_roles, header, content = _validate_and_render_skill(
        slug, title, description, roles, instructions,
    )

    base = custom_skills_dir()
    target_dir = base / slug
    fpath = target_dir / "SKILL.md"
    with _catalog_lock:
        if base.is_symlink():
            raise ValueError("自定义技能目录不能是符号链接")
        base.mkdir(parents=True, exist_ok=True)
        if target_dir.exists() or target_dir.is_symlink():
            raise ValueError(f"自定义技能 {slug} 已存在")
        with TemporaryDirectory(prefix=".staging-", dir=base) as staging:
            staged = Path(staging) / slug
            staged.mkdir()
            (staged / "SKILL.md").write_text(content, encoding="utf-8")
            staged.rename(target_dir)
    return AgentSkill(
        slug, clean_title, clean_desc, tuple(AgentRole(role) for role in dedup_roles),
        "custom", len(header.encode()), fpath, False, clean_body,
    )


def update_custom_skill(
    name: str, title: str, description: str, roles: list[str], instructions: str,
) -> AgentSkill:
    slug = name.strip().lower()
    if slug in SKILL_ROLES:
        raise PermissionError("系统内置技能不可修改")
    if not SKILL_SLUG_RE.fullmatch(slug):
        raise FileNotFoundError("技能不存在")
    clean_title, clean_desc, clean_body, dedup_roles, header, content = _validate_and_render_skill(
        slug, title, description, roles, instructions,
    )

    base = custom_skills_dir()
    target_dir = base / slug
    fpath = target_dir / "SKILL.md"
    with _catalog_lock:
        if base.is_symlink() or not base.is_dir() or target_dir.is_symlink() or not target_dir.is_dir():
            raise FileNotFoundError("技能不存在")
        if fpath.is_symlink() or not fpath.is_file():
            raise FileNotFoundError("技能不存在")
        fd, tmp_name = tempfile.mkstemp(prefix=".skill-", suffix=".tmp", dir=str(target_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(content)
            os.replace(tmp_name, fpath)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    return AgentSkill(
        slug, clean_title, clean_desc, tuple(AgentRole(role) for role in dedup_roles),
        "custom", len(header.encode()), fpath, False, clean_body,
    )


def delete_custom_skill(name: str) -> None:
    slug = name.strip().lower()
    if slug in SKILL_ROLES:
        raise PermissionError("系统内置技能不可删除")
    if not SKILL_SLUG_RE.fullmatch(slug):
        raise FileNotFoundError("技能不存在")
    base = custom_skills_dir()
    target_dir = base / slug
    with _catalog_lock:
        if base.is_symlink() or target_dir.is_symlink() or not target_dir.is_dir():
            raise FileNotFoundError("技能不存在")
        fpath = target_dir / "SKILL.md"
        if fpath.is_symlink() or not fpath.is_file():
            raise FileNotFoundError("技能不存在")
        if any(child != fpath for child in target_dir.iterdir()):
            raise PermissionError("技能目录包含其他文件，请先移走后再删除")
        fpath.unlink()
        target_dir.rmdir()


def validate_skill_ids(value: object) -> None:
    available = {s.name for s in catalog()}
    if not isinstance(value, list) or len(value) > len(available):
        raise ValueError("技能须从已安装目录中选择")
    if not all(isinstance(name, str) and name in available for name in value):
        raise ValueError("存在未安装的技能")
    if len(set(value)) != len(value):
        raise ValueError("技能不能重复选择")


def active_skills(value: object, role: AgentRole) -> tuple[AgentSkill, ...]:
    # Old rows may predate validation or refer to a removed skill.
    if not isinstance(value, list) or not value:
        return ()
    return tuple(skill for skill in catalog() if skill.name in value and role in skill.roles)
