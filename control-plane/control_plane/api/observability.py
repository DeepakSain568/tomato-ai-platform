"""Traces and dashboard API (Phase 4). Data comes from the `traces` table written by the trace worker."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from .. import traces as tr
from .deps import admin, cp

router = APIRouter(prefix="/api", dependencies=[Depends(admin)])


@router.get("/traces")
async def list_traces(team_id: Optional[str] = None, status: Optional[str] = None, provider: Optional[str] = None,
                      model: Optional[str] = None, cache_hit: Optional[bool] = None, source: Optional[str] = None,
                      shadow_of: Optional[str] = None, prompt_name: Optional[str] = None, since: Optional[str] = None,
                      before: Optional[str] = None, limit: int = Query(50, ge=1, le=200), svc=Depends(cp)):
    """Newest first. Page with `before=<ts of the last row>`."""
    try:
        f = {"team_id": team_id or None, "status": status or None, "provider": provider or None,
             "model": model or None, "cache_hit": cache_hit, "source": source or None,
             "shadow_of": shadow_of or None, "prompt_name": prompt_name or None, "since": tr.parse_ts(since),
             "before": tr.parse_ts(before)}
    except ValueError:
        raise HTTPException(422, "since/before must be epoch seconds or ISO-8601") from None
    rows = await svc.repo.list_traces(f, limit)
    return {"traces": rows, "next_before": rows[-1]["ts"] if len(rows) == limit else None}


@router.get("/traces/{trace_id}")
async def get_trace(trace_id: str, svc=Depends(cp)):
    row = await svc.repo.get_trace(trace_id)
    if row is None:
        raise HTTPException(404, "Trace not found (the worker may not have written it yet)")
    return row


@router.get("/stats")
async def stats(window: str = "24h", team_id: Optional[str] = None, svc=Depends(cp)):
    return await svc.stats(window, team_id or None)


@router.get("/shadow")
async def shadow(window: str = "24h", team_id: Optional[str] = None, svc=Depends(cp)):
    """Shadow traffic report (Phase 6): primary vs shadow model per pair."""
    return await svc.shadow(window, team_id or None)


@router.get("/pipeline")
async def pipeline(svc=Depends(cp)):
    return await svc.pipeline()


@router.post("/teams/{team_id}/cache/purge")
async def purge_cache(team_id: str, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.purge_cache(team_id, actor)