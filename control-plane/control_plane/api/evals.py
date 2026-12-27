"""Eval datasets and runs (Phase 5)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from ..models import DatasetIn, DatasetUpdate, EvalRunIn
from .deps import admin, cp

router = APIRouter(prefix="/api/evals", dependencies=[Depends(admin)])


def _brief(d: dict) -> dict:
    return {**{k: v for k, v in d.items() if k != "cases"}, "case_count": len(d["cases"])}


@router.get("/datasets")
async def list_datasets(team_id: Optional[str] = None, svc=Depends(cp)):
    return [_brief(d) for d in await svc.repo.list_datasets(team_id or None)]


@router.post("/datasets", status_code=201)
async def create_dataset(body: DatasetIn, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.create_dataset(body.model_dump(exclude_none=True), actor)


@router.get("/datasets/{dataset_id}")
async def get_dataset(dataset_id: str, svc=Depends(cp)):
    return await svc.get_dataset(dataset_id)


@router.patch("/datasets/{dataset_id}")
async def update_dataset(dataset_id: str, body: DatasetUpdate, svc=Depends(cp), actor: str = Depends(admin)):
    changes = body.model_dump(exclude_unset=True)
    if "cases" in changes:
        changes["cases"] = [c.model_dump(exclude_none=True) for c in body.cases]
    return await svc.update_dataset(dataset_id, changes, actor)


@router.delete("/datasets/{dataset_id}", status_code=204)
async def delete_dataset(dataset_id: str, svc=Depends(cp), actor: str = Depends(admin)):
    await svc.delete_dataset(dataset_id, actor)


@router.get("/runs")
async def list_runs(team_id: Optional[str] = None, prompt_id: Optional[str] = None, dataset_id: Optional[str] = None,
                    limit: int = Query(50, ge=1, le=200), svc=Depends(cp)):
    return await svc.repo.list_runs({"team_id": team_id or None, "prompt_id": prompt_id or None,
                                     "dataset_id": dataset_id or None}, limit)


@router.post("/runs", status_code=202)
async def start_run(body: EvalRunIn, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.start_run(body.model_dump(), actor)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, svc=Depends(cp)):
    return await svc.run_detail(run_id)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, svc=Depends(cp), actor: str = Depends(admin)):
    return await svc.cancel_run(run_id, actor)


@router.get("/compare")
async def compare(a: str, b: str, svc=Depends(cp)):
    """a = baseline run, b = candidate run; cases matched by id."""
    return await svc.compare_runs(a, b)