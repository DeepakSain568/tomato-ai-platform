import time

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/healthz")
async def healthz(request: Request):
    st = request.app.state.tomato
    return {"status": "ok",
            "providers": {p: await st.breaker.state(p) for p in st.providers},
            "traces_dropped": st.tracer.dropped,
            "cache": st.cache.info(),
            "shadow": st.shadow.info()}


@router.get("/v1/models")
async def models(request: Request):
    now = int(time.time())
    data = [{"id": m.name, "object": "model", "created": now, "owned_by": m.provider}
            for m in request.app.state.tomato.catalog]
    data.append({"id": "auto", "object": "model", "created": now, "owned_by": "tomato"})
    return {"object": "list", "data": data}