"""FastAPI application factory and entrypoint for DICE backend."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.adapters.research_engine import ResearchEngineAdapter, build_research_engine_adapter
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.api.health import router as health_router
from app.api.observability import router as observability_router
from app.api.origins import get_allowed_origins
from app.api.sessions import router as sessions_router
from app.api.voice import router as voice_router
from app.api.websocket import router as websocket_router
from app.auth.jwt import AuthError, JWTVerifier
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.observability import ObservabilityCollector, ObservabilityMiddleware
from app.orchestration.coordinator import ResearchCoordinator
from app.orchestration.job_manager import JobManager
from app.orchestration.logbook import WorkflowLogbook
from app.providers.bedrock import BedrockClient
from app.providers.elevenlabs import ElevenLabsClient
from app.providers.gemini import GeminiClient
from app.providers.ollama import OllamaClient
from app.storage.base import SessionStoreProtocol
from app.storage.postgres_store import PostgresSessionStore
from app.storage.session_store import SessionStore

logger = logging.getLogger(__name__)


def _build_session_store(cfg: Settings) -> SessionStoreProtocol:
    if cfg.dice_storage_backend in ("postgres", "supabase"):
        if not cfg.database_url.strip():
            raise ValueError(
                f"DATABASE_URL is required when dice_storage_backend='{cfg.dice_storage_backend}'"
            )
        return PostgresSessionStore(cfg.database_url)
    return SessionStore(cfg.dice_sessions_dir)


def create_app(
    *,
    settings: Settings | None = None,
    ollama_client: OllamaClient | None = None,
    research_engine: ResearchEngineAdapter | None = None,
    elevenlabs_client: ElevenLabsClient | None = None,
    session_store: SessionStoreProtocol | None = None,
) -> FastAPI:
    """Create and wire the DICE FastAPI application."""
    cfg = settings or get_settings()
    configure_logging(cfg.dice_log_level)

    if ollama_client is not None:
        llm_client = ollama_client
    elif cfg.dice_llm_provider == "bedrock":
        llm_client = BedrockClient(cfg)
    elif cfg.dice_llm_provider == "gemini":
        llm_client = GeminiClient(cfg)
    else:
        llm_client = OllamaClient(cfg)

    voice_ollama_client = llm_client if isinstance(llm_client, (OllamaClient, GeminiClient)) else OllamaClient(cfg)
    elevenlabs = elevenlabs_client or ElevenLabsClient(cfg)
    engine = research_engine or build_research_engine_adapter(cfg)
    logbook = WorkflowLogbook(cfg.dice_logbook_path)
    store = session_store or _build_session_store(cfg)
    job_manager = JobManager(
        session_store=store,
        remote_browser_timeout_seconds=cfg.dice_remote_browser_timeout_seconds,
    )
    gatekeeper_agent = GatekeeperAgent(cfg, None)
    coordinator = ResearchCoordinator(
        settings=cfg,
        research_engine=engine,
        gatekeeper_agent=gatekeeper_agent,
        broadcast=job_manager.broadcast,
        session_store=store,
        logbook=logbook,
        remote_browser_factory=job_manager.create_remote_browser_session,
    )
    job_manager.set_coordinator(coordinator)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            await job_manager.recover_active_jobs()
        except Exception:
            logger.exception("Startup job recovery failed; continuing with empty active jobs")
        yield
        await job_manager.shutdown()
        store.close()
        await llm_client.close()
        if voice_ollama_client is not llm_client:
            await voice_ollama_client.close()
        await elevenlabs.close()

    application = FastAPI(
        title="DICE Backend",
        version="0.1.0",
        lifespan=lifespan,
    )

    @application.exception_handler(AuthError)
    async def _auth_error_handler(_request: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.message},
        )

    application.add_middleware(ObservabilityMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=get_allowed_origins(cfg),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.state.settings = cfg
    application.state.observability = ObservabilityCollector()
    application.state.jwt_verifier = JWTVerifier(cfg)
    application.state.llm_client = llm_client
    application.state.ollama_client = llm_client
    application.state.voice_ollama_client = voice_ollama_client
    application.state.elevenlabs_client = elevenlabs
    application.state.research_engine = engine
    application.state.logbook = logbook
    application.state.job_manager = job_manager
    application.state.session_store = store

    application.include_router(health_router)
    application.include_router(observability_router)
    application.include_router(voice_router)
    application.include_router(sessions_router)
    application.include_router(websocket_router)

    return application


app = create_app()
