"""Available skill metadata. Instructions are loaded only into applicable Agent prompts."""

from fastapi import APIRouter

from app.skills import catalog

router = APIRouter(prefix="/api/skills", tags=["skills"])


@router.get("")
def list_skills():
    return [
        {"name": skill.name, "title": skill.title, "description": skill.description,
         "roles": skill.roles, "source": skill.source}
        for skill in catalog()
    ]
