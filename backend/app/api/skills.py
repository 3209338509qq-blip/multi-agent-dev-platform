"""Agent Skills 目录与自定义技能管理 API。"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.workspace_files import FileChanged
from app.skills import (
    AgentSkill, SkillProtected, catalog, create_custom_skill, delete_custom_skill, get_skill, update_custom_skill,
)

router = APIRouter(prefix="/api/skills", tags=["skills"])
Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class SkillFields(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    description: str = Field(..., min_length=1, max_length=1024)
    roles: list[str] = Field(..., min_length=1)
    instructions: str = Field(..., min_length=1, max_length=16384)


class SkillCreateRequest(SkillFields):
    name: str = Field(..., min_length=2, max_length=49)


class SkillUpdateRequest(SkillFields):
    expected_revision: Revision | None = None


def _public(skill: AgentSkill, *, detail: bool = False) -> dict:
    result = {
        "name": skill.name, "title": skill.title, "description": skill.description,
        "roles": skill.roles, "source": skill.source, "builtin": skill.builtin,
    }
    if not skill.builtin:
        result["revision"] = skill.revision
    if detail:
        result["instructions"] = skill.instructions
    return result


@contextmanager
def _mutation():
    try:
        yield
    except FileChanged as exc:
        raise HTTPException(409, "技能已被修改或删除，请核对最新版本后再操作") from exc
    except SkillProtected as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "技能不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError:
        raise HTTPException(500, "无法修改技能，请检查工作区权限和磁盘空间") from None


@router.get("")
def list_skills():
    return [_public(skill) for skill in catalog()]


@router.get("/{name}")
def get_skill_detail(name: str):
    skill = get_skill(name)
    if not skill:
        raise HTTPException(404, "技能不存在")
    return _public(skill, detail=True)


@router.post("", status_code=201)
def create_skill(body: SkillCreateRequest):
    with _mutation():
        return _public(create_custom_skill(**body.model_dump()), detail=True)


@router.put("/{name}")
def edit_skill(name: str, body: SkillUpdateRequest):
    with _mutation():
        return _public(update_custom_skill(name, **body.model_dump()), detail=True)


@router.delete("/{name}")
def remove_skill(name: str, expected_revision: Revision | None = None):
    with _mutation():
        delete_custom_skill(name, expected_revision)
    return {"status": "deleted", "name": name}
