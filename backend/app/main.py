"""签名网关 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import ROUTERS
from app.services import SERVICES
from app.store import store

app = FastAPI(title="签名网关", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


@app.get("/api/supplement/pending-review")
def supplement_pending_review() -> dict[str, object]:
    """补签待核清单：本轮补签尚未确认归档的时间戳。"""
    timestamp = SERVICES["timestamp"]
    items = timestamp.pending_review()
    return {"items": items, "total": len(items)}


@app.get("/api/supplement/claims/{credential}")
def supplement_claim(credential: str) -> dict[str, object]:
    """按补签认领凭据查回本轮受理记录与回执。"""
    timestamp = SERVICES["timestamp"]
    claim = timestamp.claim_for(credential)
    if claim is None:
        return {"ok": False, "message": f"补签认领凭据 {credential} 不存在"}
    return {"ok": True, "claim": claim}


@app.get("/api/supplement/seals/{seal}")
def supplement_claims_for_seal(seal: str) -> dict[str, object]:
    """列出同一签章的全部补签认领，用于核对“本轮只有一个有效凭据”。"""
    timestamp = SERVICES["timestamp"]
    claims = timestamp.claims_for_seal(seal)
    return {"items": claims, "total": len(claims)}


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for module in ROUTERS:
    app.include_router(module.router)
