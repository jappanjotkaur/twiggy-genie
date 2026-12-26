import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from app import config
from app.agent.routes import router as chat_router
from app.api import router as api_router
from app.db import session_scope
from app.errors import DomainError
from app.events import bus
from app.mcp_server import build_mcp_asgi
from app.seed import seed
from app.services import orders

log = logging.getLogger("twiggy")
WEB_DIR = config.ROOT / "web"

mcp_asgi, mcp_session_manager = build_mcp_asgi()


def _tick_once() -> None:
    with session_scope() as s:
        orders.tick(s)


async def run_simulator() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick_once)
        except Exception:
            log.exception("order simulator tick failed")
        await asyncio.sleep(config.SIM_TICK_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await asyncio.to_thread(seed)
    bus.bind_loop(asyncio.get_running_loop())
    simulator = asyncio.create_task(run_simulator())
    async with mcp_session_manager.run():
        yield
    simulator.cancel()


app = FastAPI(title="Twiggy Commerce API + MCP + Genie", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id", "WWW-Authenticate"],
)


@app.exception_handler(DomainError)
async def domain_error_handler(_: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse({"error": exc.to_dict()}, status_code=exc.status_code)


app.include_router(api_router)
app.include_router(chat_router)
app.router.routes.append(Route("/mcp", endpoint=mcp_asgi, methods=["GET", "POST", "DELETE"]))


@app.get("/health")
def health() -> dict:
    return {"ok": True, "mcp": f"{config.PUBLIC_BASE_URL}/mcp", "model": config.LLM_MODEL,
            "llm_configured": bool(config.LLM_API_KEY)}


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/group/{code}", include_in_schema=False)
def group_page(code: str) -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")
