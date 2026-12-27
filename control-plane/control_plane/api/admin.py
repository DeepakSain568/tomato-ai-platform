"""Admin API used by the admin UI. Every route requires the admin token."""
from fastapi import APIRouter, Depends

from ..models import KeyCreate, ModelUpsert, TeamCreate, TeamUpdate
from ..service import public_key
from .deps import admin, cp

router = APIRouter(prefix="/api", dependencies=[Depends(admin)])


@router.get("/me")
async def me(actor: str = Depends(admin)):
    return {"actor": actor}


@router.get("/overview")
async def overview(svc=Depends(cp)):
    teams = await svc.repo.list_teams()
    rows = []
    for t in teams:
        keys = await svc.repo.list_keys(t["id"], active_only=True)
        rows.append({**t, "active_keys": len(keys), "usage": await svc.usage(t)})
    return {"teams": rows, "providers": await svc.provider_status(),
            "total_spent_inr": round(sum(r["usage"]["spent_inr"] for r in rows), 4)}


@router.get("/teams")
async def list_teams(svc=Depends(cp)):
    return await svc.repo.list_teams()


@router.post("/teams", status_code=201)
async def create_team(body: TeamCreate, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.create_team(body.model_dump(), actor)


@router.get("/teams/{team_id}")
async def get_team(team_id: str, svc=Depends(cp)):
    team = await svc.get_team(team_id)
    keys = [public_key(k) for k in await svc.repo.list_keys(team_id)]
    return {"team": team, "keys": keys, "usage": await svc.usage(team)}


@router.patch("/teams/{team_id}")
async def update_team(team_id: str, body: TeamUpdate, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.update_team(team_id, body.model_dump(exclude_unset=True), actor)


@router.post("/teams/{team_id}/keys", status_code=201)
async def create_key(team_id: str, body: KeyCreate | None = None, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.create_key(team_id, (body or KeyCreate()).model_dump(), actor)


@router.post("/keys/{key_id}/revoke")
async def revoke_key(key_id: str, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.revoke_key(key_id, actor)


@router.get("/models")
async def list_models(svc=Depends(cp)):
    return await svc.repo.list_models()


@router.put("/models/{name:path}")
async def upsert_model(name: str, body: ModelUpsert, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.upsert_model(name, body.model_dump(), actor)


@router.delete("/models/{name:path}", status_code=204)
async def delete_model(name: str, svc=Depends(cp), actor: str = Depends(admin)):
    await svc.delete_model(name, actor)


@router.get("/providers")
async def providers(svc=Depends(cp)):
    return await svc.provider_status()


@router.get("/audit")
async def audit(limit: int = 100, svc=Depends(cp)):
    return await svc.repo.list_audit(min(max(limit, 1), 500))


@router.post("/admin/resync")
async def resync(svc=Depends(cp), actor: str = Depends(admin)):
    result = await svc.proj.resync(svc.repo)
    await svc.repo.add_audit(actor, "resync", "projection", "*", result)
    return result