"""Voice API endpoints for ElevenLabs STT/TTS and Ollama explanation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.auth.jwt import AuthenticatedUser, get_current_user
from app.providers.elevenlabs import ElevenLabsError, truncate_for_speech
from app.providers.gemini import GeminiClient
from app.providers.ollama import OllamaError

router = APIRouter(prefix="/api/voice", tags=["voice"])

_CONTENT_TYPE_TO_FILENAME = {
    "audio/webm": "recording.webm",
    "audio/ogg": "recording.ogg",
    "audio/wav": "recording.wav",
    "audio/wave": "recording.wav",
    "audio/x-wav": "recording.wav",
    "audio/mp4": "recording.m4a",
    "audio/mpeg": "recording.mp3",
    "audio/mp3": "recording.mp3",
}


class SpeakRequest(BaseModel):
    text: str


class ExplainRequest(BaseModel):
    prompt: str = "Explain this"
    requestId: str | None = None
    activeSourceTitle: str | None = None
    activeSourceUrl: str | None = None
    latestHighlight: str | None = None


def _voice_error_response(exc: ElevenLabsError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


@router.get("/status")
async def voice_status(
    request: Request,
    _user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    settings = request.app.state.settings
    elevenlabs = request.app.state.elevenlabs_client
    stt_configured = elevenlabs.is_stt_configured()
    tts_configured = elevenlabs.is_tts_configured()
    return JSONResponse(
        status_code=200,
        content={
            "configured": stt_configured and tts_configured,
            "sttConfigured": stt_configured,
            "ttsConfigured": tts_configured,
            "sttModel": settings.elevenlabs_stt_model,
            "ttsModel": settings.elevenlabs_tts_model,
        },
    )


@router.post("/transcribe")
async def transcribe_audio(
    request: Request,
    _user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    settings = request.app.state.settings
    elevenlabs = request.app.state.elevenlabs_client

    audio_bytes = await request.body()
    raw_content_type = request.headers.get("content-type", "audio/webm")
    content_type = raw_content_type.split(";")[0].strip().lower() or "audio/webm"
    filename = (
        request.headers.get("x-audio-filename", "").strip()
        or _CONTENT_TYPE_TO_FILENAME.get(content_type, "recording.webm")
    )

    try:
        text = await elevenlabs.transcribe(
            audio_bytes,
            content_type=content_type,
            filename=filename,
        )
    except ElevenLabsError as exc:
        return _voice_error_response(exc)

    return JSONResponse(
        status_code=200,
        content={
            "text": text,
            "model": settings.elevenlabs_stt_model,
        },
    )


@router.post("/speak")
async def speak_text(
    request: Request,
    payload: SpeakRequest,
    _user: AuthenticatedUser = Depends(get_current_user),
):
    elevenlabs = request.app.state.elevenlabs_client

    try:
        stream_iter = await elevenlabs.open_tts_stream(payload.text)
    except ElevenLabsError as exc:
        return _voice_error_response(exc)

    return StreamingResponse(stream_iter, media_type="audio/mpeg")


@router.post("/explain")
async def explain_with_ollama(
    request: Request,
    payload: ExplainRequest,
    user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    settings = request.app.state.settings
    llm_client = getattr(request.app.state, "llm_client", None)
    ollama = request.app.state.voice_ollama_client
    job_manager = request.app.state.job_manager

    context_parts: list[str] = []
    snapshot = (
        job_manager.get_state_snapshot(payload.requestId, user_id=user.user_id)
        if payload.requestId
        else job_manager.get_state_snapshot(user_id=user.user_id)
    )
    snap_payload = snapshot.get("payload", {}) if isinstance(snapshot, dict) else {}

    query = snap_payload.get("query")
    if isinstance(query, str) and query.strip():
        context_parts.append(f"Research topic: {query.strip()}")

    source_title = payload.activeSourceTitle
    source_url = payload.activeSourceUrl
    active_source_id = snap_payload.get("activeSourceId")
    sources = snap_payload.get("sources") or []
    if (not source_title or not source_url) and active_source_id and isinstance(sources, list):
        for src in sources:
            if isinstance(src, dict) and src.get("id") == active_source_id:
                source_title = source_title or src.get("title")
                source_url = source_url or src.get("url")
                break

    if source_title:
        context_parts.append(f"Active source: {source_title}")
    if source_url:
        context_parts.append(f"Source URL: {source_url}")

    highlight = payload.latestHighlight
    if not highlight:
        highlights = snap_payload.get("highlights") or []
        if isinstance(highlights, list) and highlights:
            last_hl = highlights[-1]
            if isinstance(last_hl, dict):
                highlight = last_hl.get("passage")
    if highlight:
        context_parts.append(f"Latest highlight: {highlight}")

    user_prompt = payload.prompt.strip() or "Explain this"
    if context_parts:
        user_prompt = f"{user_prompt}\n\nContext:\n" + "\n".join(context_parts)

    system_prompt = (
        "You are DICE, a concise desktop research assistant. "
        "Answer in 2 to 3 short, clear sentences suitable for spoken audio. "
        "Do not use markdown formatting or bullet points."
    )

    use_gemini = (
        getattr(settings, "dice_llm_provider", "ollama") == "gemini"
        and isinstance(llm_client, GeminiClient)
    )
    active_client = llm_client if use_gemini else ollama

    try:
        answer = await active_client.chat_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
    except OllamaError as exc:
        return JSONResponse(
            status_code=503,
            content={
                "code": "GEMINI_UNAVAILABLE" if use_gemini else "OLLAMA_UNAVAILABLE",
                "message": str(exc),
                "available": False,
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "text": truncate_for_speech(answer),
            "available": True,
        },
    )
