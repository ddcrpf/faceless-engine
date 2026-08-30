"""FastAPI application. Wraps the engine behind HTTP.

Run locally:
  uvicorn api.app:app --reload

In production the React frontend is served from frontend/dist via StaticFiles.
"""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api import auth
from api.routes import (
    assets,
    board,
    brief_references,
    brief_starts,
    briefs,
    calendar,
    channel_credentials,
    channels,
    comments,
    costs,
    gates,
    metrics,
    ops,
    pipeline,
    production_authorization,
    profiles,
    projects,
    publication_ops,
    system_health,
)
from api.upload_boundary import ReferenceUploadBoundaryMiddleware

app = FastAPI(title="Faceless Engine API")
auth.validate_auth_configuration()

# Sessions are cookie-borne, so the origin list must stay explicit. Wildcard
# origins with credentials is rejected by browsers and would be a session-theft
# hole if it were not.
_origins = [
    origin.strip()
    for origin in os.environ.get("FRONTEND_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]

app.add_middleware(ReferenceUploadBoundaryMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api/auth")
app.include_router(projects.router, prefix="/api")
app.include_router(briefs.router, prefix="/api")
app.include_router(brief_references.router, prefix="/api")
app.include_router(brief_starts.router, prefix="/api")
app.include_router(production_authorization.router, prefix="/api")
app.include_router(profiles.router, prefix="/api")
app.include_router(board.router, prefix="/api")
app.include_router(pipeline.router, prefix="/api")
app.include_router(costs.router, prefix="/api")
app.include_router(calendar.router, prefix="/api")
app.include_router(gates.router, prefix="/api")
app.include_router(assets.router, prefix="/api")
app.include_router(channels.router, prefix="/api")
app.include_router(channel_credentials.router, prefix="/api")
app.include_router(comments.router, prefix="/api")
app.include_router(metrics.router, prefix="/api")
app.include_router(publication_ops.router, prefix="/api")
app.include_router(ops.router, prefix="/api")
app.include_router(system_health.router, prefix="/api")


# Deliberately unauthenticated, and deliberately declared before the SPA
# catch-all below (which would otherwise swallow it and return index.html).
#
# The container healthcheck used to probe /api/board, which sits behind
# require_current_user: the moment authentication was required the probe got a 401, the
# container was marked unhealthy, and the orchestrator restart-looped it. A
# healthcheck must not depend on being logged in.
@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}


# Serve the built React frontend in production.
_dist = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
if os.path.isdir(_dist):
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    # Serve JS/CSS/image chunks under /assets (Vite output dir)
    _assets = os.path.join(_dist, "assets")
    if os.path.isdir(_assets):
        app.mount("/assets", StaticFiles(directory=_assets), name="assets")

    # Catch-all: any non-/api path gets the SPA shell so React Router takes over
    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        return FileResponse(os.path.join(_dist, "index.html"))
