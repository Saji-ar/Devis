"""Point d'entree FastAPI de l'appli Devis."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .db import init_db
from .security import require_auth, expected_token
from .routers import auth, clients, devis, factures
from . import mcp_server


def _mcp_token() -> str:
    """Jeton attendu pour /mcp : MCP_TOKEN dedie, sinon le jeton du mot de passe."""
    return settings.mcp_token or (expected_token() if settings.app_password else "")


class _BearerAuth:
    """Middleware ASGI : protege le sous-app MCP par un en-tete Authorization: Bearer."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            token = _mcp_token()
            headers = dict(scope.get("headers") or [])
            auth_h = headers.get(b"authorization", b"").decode()
            if not token or auth_h != f"Bearer {token}":
                await PlainTextResponse("Unauthorized", status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _McpTrailingSlash:
    """Reecrit /mcp -> /mcp/ avant le routage. claude.ai retire le slash final de l'URL
    du connecteur, or le sous-app MCP n'est servi qu'a /mcp/ (sinon 405)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
            if scope.get("raw_path") == b"/mcp":
                scope["raw_path"] = b"/mcp/"
        await self.app(scope, receive, send)


def _startup_scan() -> None:
    from .db import engine
    from sqlmodel import Session, select
    from . import scan_service, facture_service, registers
    from .models import Client
    try:
        with Session(engine) as s:
            scan_service.scan(s)
            facture_service.scan_factures(s)
            registers.export_clients(s.exec(select(Client).order_by(Client.nom)).all())
    except Exception:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Le transport streamable-http du MCP a besoin que son gestionnaire de session tourne.
    async with mcp_server.mcp.session_manager.run():
        _startup_scan()
        yield


app = FastAPI(title="Devis Traiteur", version="0.1.0", lifespan=lifespan)

# Serveur MCP (outils devis/factures pour Claude), protege par jeton Bearer.
app.mount("/mcp", _BearerAuth(mcp_server.mcp.streamable_http_app()))

app.add_middleware(_McpTrailingSlash)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routes ouvertes (auth) et routes protegees par mot de passe.
app.include_router(auth.router)
app.include_router(clients.router, dependencies=[Depends(require_auth)])
app.include_router(devis.router, dependencies=[Depends(require_auth)])
app.include_router(factures.router, dependencies=[Depends(require_auth)])


@app.get("/api/health")
def health():
    return {"status": "ok", "devis_dir": str(settings.devis_dir)}


# Sert le front React compile (frontend/dist) s'il existe. Un seul process sert l'API +
# l'interface. Un fallback renvoie index.html pour les routes cote client (SPA).
_frontend_dist = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if _frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=str(_frontend_dist / "assets")), name="assets")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str):
        candidate = _frontend_dist / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_frontend_dist / "index.html")
