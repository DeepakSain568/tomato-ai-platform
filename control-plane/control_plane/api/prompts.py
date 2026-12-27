"""Prompt registry API (Phase 5). Versions are immutable; labels point at versions and are projected to
Redis, so a label move reaches every gateway within one config poll (no deploy)."""
from typing import Optional

from fastapi import APIRouter, Depends, Path

from ..models import NAME_PATTERN, LabelSet, PromptCreate, PromptUpdate, PromptVersionIn, RenderIn
from .deps import admin, cp

router = APIRouter(prefix="/api/prompts", dependencies=[Depends(admin)])


@router.get("")
async def list_prompts(team_id: Optional[str] = None, svc=Depends(cp)):
    return [await svc.prompt_view(p) for p in await svc.repo.list_prompts(team_id or None)]


@router.post("", status_code=201)
async def create_prompt(body: PromptCreate, svc=Depends(cp), actor: str = Depends(admin)):
    data = body.model_dump(exclude_none=True)
    return await svc.create_prompt(data, actor)


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str, svc=Depends(cp)):
    return await svc.prompt_view(await svc.get_prompt(prompt_id), with_versions=True)


@router.patch("/{prompt_id}")
async def update_prompt(prompt_id: str, body: PromptUpdate, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.update_prompt(prompt_id, body.model_dump(exclude_unset=True), actor)


@router.post("/{prompt_id}/versions", status_code=201)
async def add_version(prompt_id: str, body: PromptVersionIn, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.add_prompt_version(prompt_id, body.model_dump(), actor)


@router.put("/{prompt_id}/labels/{label}")
async def set_label(prompt_id: str, body: LabelSet, label: str = Path(pattern=NAME_PATTERN), svc=Depends(cp),
                    actor: str = Depends(admin)):
    return await svc.set_label(prompt_id, label, body.version, body.force, actor)


@router.delete("/{prompt_id}/labels/{label}")
async def delete_label(prompt_id: str, label: str, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.delete_label(prompt_id, label, actor)


@router.post("/{prompt_id}/render")
async def render(prompt_id: str, body: RenderIn, svc=Depends(cp)):
    """Preview: the messages the gateway would send (before PII redaction)."""
    return await svc.render_prompt(prompt_id, body.version, body.variables)