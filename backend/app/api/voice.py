"""Voice API endpoints for ElevenLabs STT/TTS and Ollama explanation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.sessions import _origin_forbidden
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


_MAX_AUDIO_BYTES = 10 * 1024 * 1024


class SpeakRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class ExplainRequest(BaseModel):
    prompt: str = Field("Explain this", max_length=1000)
    requestId: str | None = Field(None, max_length=2000)
    sessionId: str | None = Field(None, max_length=2000)
    activeSourceTitle: str | None = Field(None, max_length=2000)
    activeSourceUrl: str | None = Field(None, max_length=2000)
    latestHighlight: str | None = Field(None, max_length=2000)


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
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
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
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
    settings = request.app.state.settings
    elevenlabs = request.app.state.elevenlabs_client

    audio_bytes = await request.body()
    if len(audio_bytes) > _MAX_AUDIO_BYTES:
        return JSONResponse(
            status_code=413,
            content={
                "code": "PAYLOAD_TOO_LARGE",
                "message": "Audio payload exceeds 10 MiB limit.",
            },
        )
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
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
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
    blocked = _origin_forbidden(request)
    if blocked is not None:
        return blocked
    settings = request.app.state.settings
    llm_client = getattr(request.app.state, "llm_client", None)
    ollama = request.app.state.voice_ollama_client
    job_manager = request.app.state.job_manager

    context_parts: list[str] = []
    target_id = payload.requestId or payload.sessionId
    snapshot = (
        job_manager.get_state_snapshot(target_id, user_id=user.user_id)
        if target_id
        else job_manager.get_state_snapshot(user_id=user.user_id)
    )
    snap_payload = snapshot.get("payload", {}) if isinstance(snapshot, dict) else {}

    query = snap_payload.get("query")
    if isinstance(query, str) and query.strip():
        context_parts.append(f"Research topic: {query.strip()}")

    source_title = payload.activeSourceTitle
    source_url = payload.activeSourceUrl
    source_snippet: str | None = None
    active_source_id = snap_payload.get("activeSourceId")
    sources = snap_payload.get("sources") or []
    other_titles: list[str] = []
    if isinstance(sources, list):
        for src in sources:
            if not isinstance(src, dict):
                continue
            if active_source_id and src.get("id") == active_source_id:
                source_title = source_title or src.get("title")
                source_url = source_url or src.get("url")
                raw_snippet = src.get("snippet") or src.get("extractedSnippet") or src.get("extractedText")
                if isinstance(raw_snippet, str) and raw_snippet.strip():
                    source_snippet = raw_snippet.strip()[:600]
            elif len(other_titles) < 5:
                t = src.get("title")
                if isinstance(t, str) and t.strip():
                    other_titles.append(t.strip())

    if source_title:
        context_parts.append(f"Active source: {source_title}")
    if source_url:
        context_parts.append(f"Source URL: {source_url}")
    if source_snippet:
        context_parts.append(f"Active source excerpt: {source_snippet}")
    if other_titles:
        context_parts.append("Other session sources: " + "; ".join(other_titles))

    highlights = snap_payload.get("highlights") or []
    highlight_lines: list[str] = []
    if isinstance(highlights, list):
        for hl in highlights[-5:]:
            if isinstance(hl, dict):
                passage = hl.get("passage")
                if isinstance(passage, str) and passage.strip():
                    src_ref = hl.get("sourceTitle")
                    prefix = f"[{src_ref}] " if isinstance(src_ref, str) and src_ref.strip() else ""
                    highlight_lines.append(f"{prefix}{passage.strip()[:300]}")
    if highlight_lines:
        context_parts.append("Saved highlights:\n" + "\n".join(f"- {h}" for h in highlight_lines))
    elif payload.latestHighlight:
        context_parts.append(f"Latest highlight: {payload.latestHighlight}")

    notes = snap_payload.get("notes") or []
    note_lines: list[str] = []
    if isinstance(notes, list):
        for note in notes[-5:]:
            if isinstance(note, dict):
                text = note.get("text")
                if isinstance(text, str) and text.strip():
                    note_lines.append(text.strip()[:250])
    if note_lines:
        context_parts.append("User notes:\n" + "\n".join(f"- {n}" for n in note_lines))

    user_prompt = payload.prompt.strip() or "Explain this"
    if context_parts:
        user_prompt = f"{user_prompt}\n\nContext:\n" + "\n".join(context_parts)

    system_prompt = (
        "You are DICE, a concise conversational desktop research assistant. "
        "Answer in 3 to 5 clear, source-grounded sentences suitable for spoken audio, "
        "referencing the active source, saved highlights, user notes, or research topic when relevant. "
        "Do not use markdown formatting or bullet points."
    )

    provider = getattr(settings, "dice_llm_provider", "ollama")
    if provider == "gemini" and not isinstance(llm_client, GeminiClient):
        return JSONResponse(
            status_code=503,
            content={
                "code": "GEMINI_UNAVAILABLE",
                "message": "Gemini client is not configured.",
                "available": False,
            },
        )
    use_gemini = provider == "gemini" and isinstance(llm_client, GeminiClient)
    active_client = llm_client if use_gemini else ollama

    try:
        answer = await active_client.chat_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )
    except OllamaError:
        return JSONResponse(
            status_code=503,
            content={
                "code": "GEMINI_UNAVAILABLE" if use_gemini else "OLLAMA_UNAVAILABLE",
                "message": "Gemini request failed." if use_gemini else "Ollama request failed.",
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
