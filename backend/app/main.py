"""FastAPI application factory and entrypoint for DICE backend."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.research_engine import ResearchEngineAdapter, build_research_engine_adapter
from app.agents.gatekeeper.agent import GatekeeperAgent
from app.api.health import router as health_router
from app.api.origins import ALLOWED_ORIGINS
from app.api.sessions import router as sessions_router
from app.api.voice import router as voice_router
from app.api.websocket import router as websocket_router
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.orchestration.coordinator import ResearchCoordinator
from app.orchestration.job_manager import JobManager
from app.orchestration.logbook import WorkflowLogbook
from app.providers.bedrock import BedrockClient
from app.providers.elevenlabs import ElevenLabsClient
from app.providers.gemini import GeminiClient
from app.providers.ollama import OllamaClient
from app.storage.session_store import SessionStore


def create_app(
    *,
    settings: Settings | None = None,
    ollama_client: OllamaClient | None = None,
    research_engine: ResearchEngineAdapter | None = None,
    elevenlabs_client: ElevenLabsClient | None = None,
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

    voice_ollama_client = llm_client if isinstance(llm_client, OllamaClient) else OllamaClient(cfg)
    elevenlabs = elevenlabs_client or ElevenLabsClient(cfg)
    engine = research_engine or build_research_engine_adapter(cfg)
    logbook = WorkflowLogbook(cfg.dice_logbook_path)
    session_store = SessionStore(cfg.dice_sessions_dir)
    job_manager = JobManager(session_store=session_store)
    gatekeeper_agent = GatekeeperAgent(cfg, None)
    coordinator = ResearchCoordinator(
        settings=cfg,
        research_engine=engine,
        gatekeeper_agent=gatekeeper_agent,
        broadcast=job_manager.broadcast,
        session_store=session_store,
        logbook=logbook,
    )
    job_manager.set_coordinator(coordinator)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await job_manager.shutdown()
        await llm_client.close()
        if voice_ollama_client is not llm_client:
            await voice_ollama_client.close()
        await elevenlabs.close()

    application = FastAPI(
        title="DICE Backend",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.state.settings = cfg
    application.state.llm_client = llm_client
    application.state.ollama_client = llm_client
    application.state.voice_ollama_client = voice_ollama_client
    application.state.elevenlabs_client = elevenlabs
    application.state.research_engine = engine
    application.state.logbook = logbook
    application.state.job_manager = job_manager
    application.state.session_store = session_store

    application.include_router(health_router)
    application.include_router(voice_router)
    application.include_router(sessions_router)
    application.include_router(websocket_router)

    return application


app = create_app()
