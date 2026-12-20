"""Agent Skills 目录与自定义技能管理 API。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.skills import SKILL_ROLES, catalog, create_custom_skill, delete_custom_skill, get_skill, update_custom_skill

router = APIRouter(prefix="/api/skills", tags=["skills"])


class SkillCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=49)
    title: str = Field(..., min_length=1, max_length=80)
    description: str = Field(..., min_length=1, max_length=1024)
    roles: list[str] = Field(..., min_length=1)
    instructions: str = Field(..., min_length=1, max_length=16384)


class SkillUpdateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    description: str = Field(..., min_length=1, max_length=1024)
    roles: list[str] = Field(..., min_length=1)
    instructions: str = Field(..., min_length=1, max_length=16384)


@router.get("")
def list_skills():
    return [
        {
            "name": skill.name,
            "title": skill.title,
            "description": skill.description,
            "roles": skill.roles,
            "source": skill.source,
            "builtin": skill.builtin,
        }
        for skill in catalog()
    ]


@router.get("/{name}")
def get_skill_detail(name: str):
    skill = get_skill(name)
    if not skill:
        raise HTTPException(404, "Skill not found")
    return {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "roles": skill.roles,
        "source": skill.source,
        "builtin": skill.builtin,
        "instructions": skill.instructions,
    }


@router.post("", status_code=201)
def create_skill(body: SkillCreateRequest):
    try:
        skill = create_custom_skill(
            name=body.name,
            title=body.title,
            description=body.description,
            roles=body.roles,
            instructions=body.instructions,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError:
        raise HTTPException(500, "无法写入技能，请检查工作区权限和磁盘空间") from None
    return {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "roles": skill.roles,
        "source": skill.source,
        "builtin": skill.builtin,
        "instructions": skill.instructions,
    }


@router.put("/{name}")
def edit_skill(name: str, body: SkillUpdateRequest):
    try:
        skill = update_custom_skill(
            name=name,
            title=body.title,
            description=body.description,
            roles=body.roles,
            instructions=body.instructions,
        )
    except PermissionError as exc:
        if name.strip().lower() in SKILL_ROLES:
            raise HTTPException(403, str(exc)) from exc
        raise HTTPException(500, "无法更新技能，请检查工作区权限和磁盘空间") from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except OSError:
        raise HTTPException(500, "无法更新技能，请检查工作区权限和磁盘空间") from None
    return {
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "roles": skill.roles,
        "source": skill.source,
        "builtin": skill.builtin,
        "instructions": skill.instructions,
    }


@router.delete("/{name}")
def remove_skill(name: str):
    try:
        delete_custom_skill(name)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except OSError:
        raise HTTPException(500, "无法删除技能，请检查工作区权限") from None
    return {"status": "deleted", "name": name}
