"""Tests for ElevenLabs STT/TTS and Ollama voice explain endpoints."""

from __future__ import annotations

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.elevenlabs import ElevenLabsClient, truncate_for_speech
from app.providers.ollama import OllamaClient


def _make_voice_settings(
    *,
    api_key: str = "test-elevenlabs-key",
    voice_id: str = "test-voice-id",
    ollama_model: str = "test-model",
) -> Settings:
    return Settings(
        _env_file=None,
        dice_llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model=ollama_model,
        ollama_max_retries=0,
        dice_research_engine_mode="mock",
        elevenlabs_api_key=api_key,
        elevenlabs_voice_id=voice_id,
        elevenlabs_stt_model="scribe_v3",
        elevenlabs_tts_model="eleven_flash_v2_5",
    )


def test_truncate_for_speech_keeps_responses_short():
    short = "  Hello   world.  "
    assert truncate_for_speech(short) == "Hello world."

    long_text = (
        "First sentence is clear. Second sentence adds detail. "
        + ("Extra filler words " * 30)
    )
    truncated = truncate_for_speech(long_text, max_chars=80)
    assert len(truncated) <= 83
    assert truncated.startswith("First sentence is clear.")


def test_voice_status_never_exposes_credentials():
    cfg_unconfigured = _make_voice_settings(api_key="", voice_id="")
    app_unconfigured = create_app(settings=cfg_unconfigured)
    with TestClient(app_unconfigured) as client:
        resp = client.get("/api/voice/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "configured": False,
            "sttConfigured": False,
            "ttsConfigured": False,
            "sttModel": "scribe_v3",
            "ttsModel": "eleven_flash_v2_5",
        }

    cfg_configured = _make_voice_settings(api_key="secret-key-123", voice_id="voice-abc")
    app_configured = create_app(settings=cfg_configured)
    with TestClient(app_configured) as client:
        resp = client.get("/api/voice/status")
        assert resp.status_code == 200
        raw = resp.text
        assert "secret-key-123" not in raw
        assert "voice-abc" not in raw
        assert resp.json()["configured"] is True


def test_missing_credentials_returns_voice_not_configured():
    cfg = _make_voice_settings(api_key="", voice_id="")
    app = create_app(settings=cfg)

    with TestClient(app) as client:
        stt_resp = client.post(
            "/api/voice/transcribe",
            content=b"fake-audio-bytes",
            headers={"Content-Type": "audio/webm"},
        )
        assert stt_resp.status_code == 503
        assert stt_resp.json()["code"] == "VOICE_NOT_CONFIGURED"

        tts_resp = client.post("/api/voice/speak", json={"text": "Hello DICE"})
        assert tts_resp.status_code == 503
        assert tts_resp.json()["code"] == "VOICE_NOT_CONFIGURED"


def test_missing_voice_id_only_returns_voice_not_configured_on_speak():
    cfg = _make_voice_settings(api_key="secret-key-123", voice_id="")
    app = create_app(settings=cfg)

    with TestClient(app) as client:
        tts_resp = client.post("/api/voice/speak", json={"text": "Hello DICE"})
        assert tts_resp.status_code == 503
        assert tts_resp.json()["code"] == "VOICE_NOT_CONFIGURED"


@respx.mock
def test_transcribe_calls_elevenlabs_scribe_v3_and_returns_text():
    cfg = _make_voice_settings(api_key="el-secret-key", voice_id="voice-1")
    route = respx.post("https://api.elevenlabs.io/v1/speech-to-text").mock(
        return_value=httpx.Response(200, json={"text": "  Research quantum computing  "})
    )

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/transcribe",
            content=b"webm-audio-payload",
            headers={"Content-Type": "audio/webm", "X-Audio-Filename": "recording.webm"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"text": "Research quantum computing", "model": "scribe_v3"}
    assert route.called
    sent_request = route.calls[0].request
    assert sent_request.headers["xi-api-key"] == "el-secret-key"
    assert b"scribe_v3" in sent_request.content
    assert b"webm-audio-payload" in sent_request.content


def test_transcribe_empty_audio_returns_400():
    cfg = _make_voice_settings()
    app = create_app(settings=cfg)

    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/transcribe",
            content=b"",
            headers={"Content-Type": "audio/webm"},
        )

    assert resp.status_code == 400
    assert resp.json()["code"] == "EMPTY_AUDIO"


@respx.mock
def test_transcribe_upstream_error_maps_to_502():
    cfg = _make_voice_settings()
    respx.post("https://api.elevenlabs.io/v1/speech-to-text").mock(
        return_value=httpx.Response(500, json={"detail": {"message": "Upstream STT error"}})
    )

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/transcribe",
            content=b"audio-data",
            headers={"Content-Type": "audio/webm"},
        )

    assert resp.status_code == 502
    assert resp.json()["code"] == "STT_FAILED"
    assert "Upstream STT error" in resp.json()["message"]


@respx.mock
def test_speak_streams_audio_from_elevenlabs_flash_v2_5():
    cfg = _make_voice_settings(api_key="el-secret-key", voice_id="voice-xyz")
    route = respx.post("https://api.elevenlabs.io/v1/text-to-speech/voice-xyz/stream").mock(
        return_value=httpx.Response(
            200,
            content=b"ID3-fake-mp3-bytes",
            headers={"Content-Type": "audio/mpeg"},
        )
    )

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        resp = client.post("/api/voice/speak", json={"text": "Opening next source."})

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("audio/mpeg")
    assert resp.content == b"ID3-fake-mp3-bytes"
    assert route.called
    sent_request = route.calls[0].request
    assert sent_request.headers["xi-api-key"] == "el-secret-key"
    assert b'"model_id":"eleven_flash_v2_5"' in sent_request.content
    assert b'"text":"Opening next source."' in sent_request.content


@respx.mock
def test_speak_upstream_error_returns_json_error():
    cfg = _make_voice_settings(api_key="el-secret-key", voice_id="voice-xyz")
    respx.post("https://api.elevenlabs.io/v1/text-to-speech/voice-xyz/stream").mock(
        return_value=httpx.Response(500, json={"detail": "Internal upstream error"})
    )

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        resp = client.post("/api/voice/speak", json={"text": "Hello"})

    assert resp.status_code == 502
    assert resp.json()["code"] == "TTS_FAILED"
    assert "Internal upstream error" in resp.json()["message"]


@respx.mock
def test_explain_uses_ollama_and_handles_unavailable():
    cfg = _make_voice_settings(ollama_model="qwen3:8b")
    respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {
                    "content": "This passage explains how Tauri windows communicate via IPC."
                }
            },
        )
    )

    ollama_client = OllamaClient(cfg)
    app = create_app(settings=cfg, ollama_client=ollama_client)
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/explain",
            json={
                "prompt": "Explain this",
                "activeSourceTitle": "Tauri Docs",
                "activeSourceUrl": "https://v2.tauri.app",
            },
        )

    assert resp.status_code == 200
    assert resp.json() == {
        "text": "This passage explains how Tauri windows communicate via IPC.",
        "available": True,
    }


@respx.mock
def test_explain_returns_503_when_ollama_unreachable():
    cfg = _make_voice_settings(ollama_model="qwen3:8b")
    respx.post("http://127.0.0.1:11434/api/chat").mock(
        side_effect=httpx.ConnectError("Connection refused")
    )

    ollama_client = OllamaClient(cfg)
    app = create_app(settings=cfg, ollama_client=ollama_client)
    with TestClient(app) as client:
        resp = client.post("/api/voice/explain", json={"prompt": "Explain this"})

    assert resp.status_code == 503
    assert resp.json()["code"] == "OLLAMA_UNAVAILABLE"
    assert resp.json()["available"] is False


@respx.mock
def test_explain_includes_full_session_context(tmp_path: Path):
    import json

    from app.models.jobs import JobRecord
    from app.models.research import HighlightItem, NoteItem, SourceItem
    from app.storage.session_store import SessionStore

    captured_body: dict = {}

    def _capture(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={"message": {"content": "Grounded explanation."}})

    respx.post("http://127.0.0.1:11434/api/chat").mock(side_effect=_capture)

    store = SessionStore(tmp_path / "sessions")
    store.save_job(
        JobRecord(
            request_id="req-rich-explain",
            query="quantum error correction",
            user_id="local",
            state="reviewing",
            active_source_id="src-1",
            sources=[
                SourceItem(
                    id="src-1",
                    url="https://qec.example.org/1",
                    title="Surface Codes Overview",
                    domain="qec.example.org",
                    order=1,
                    status="reviewing",
                ),
                SourceItem(
                    id="src-2",
                    url="https://qec.example.org/2",
                    title="Fault Tolerant Thresholds",
                    domain="qec.example.org",
                    order=2,
                    status="queued",
                ),
            ],
            highlights=[
                HighlightItem(
                    id="hl-1",
                    requestId="req-rich-explain",
                    sourceId="src-1",
                    sourceTitle="Surface Codes Overview",
                    sourceUrl="https://qec.example.org/1",
                    passage="Surface codes achieve a threshold near 1 percent.",
                    capturedAt="2026-12-01T00:00:00Z",
                )
            ],
            notes=[
                NoteItem(
                    id="note-1",
                    requestId="req-rich-explain",
                    sourceId="src-1",
                    text="Compare with LDPC codes later.",
                    createdAt="2026-12-01T00:00:01Z",
                )
            ],
        ),
        user_id="local",
    )

    cfg = _make_voice_settings(ollama_model="qwen3:8b").model_copy(
        update={
            "dice_sessions_dir": str(tmp_path / "sessions"),
            "dice_logbook_path": str(tmp_path / "logbook.jsonl"),
        }
    )
    app = create_app(settings=cfg, ollama_client=OllamaClient(cfg), session_store=store)
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/explain",
            json={"prompt": "Summarize what we found", "sessionId": "req-rich-explain"},
        )

    assert resp.status_code == 200
    assert resp.json()["text"] == "Grounded explanation."
    user_msg = next(m["content"] for m in captured_body["messages"] if m["role"] == "user")
    assert "quantum error correction" in user_msg
    assert "Surface Codes Overview" in user_msg
    assert "Fault Tolerant Thresholds" in user_msg
    assert "Surface codes achieve a threshold near 1 percent." in user_msg
    assert "Compare with LDPC codes later." in user_msg


@respx.mock
def test_stt_and_tts_429_map_to_voice_rate_limited():
    cfg = _make_voice_settings(api_key="el-secret-key", voice_id="voice-xyz")
    respx.post("https://api.elevenlabs.io/v1/speech-to-text").mock(
        return_value=httpx.Response(429, json={"detail": "Rate limit"})
    )
    respx.post("https://api.elevenlabs.io/v1/text-to-speech/voice-xyz/stream").mock(
        return_value=httpx.Response(429, json={"detail": "Rate limit"})
    )

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        stt_resp = client.post(
            "/api/voice/transcribe",
            content=b"RIFF....WAVE",
            headers={"Content-Type": "audio/wav"},
        )
        tts_resp = client.post("/api/voice/speak", json={"text": "Hello"})

    assert stt_resp.status_code == 429
    assert stt_resp.json()["code"] == "VOICE_RATE_LIMITED"
    assert tts_resp.status_code == 429
    assert tts_resp.json()["code"] == "VOICE_RATE_LIMITED"


def test_voice_endpoints_reject_disallowed_origin():
    cfg = _make_voice_settings(api_key="el-secret-key")
    app = create_app(settings=cfg)
    headers = {"Origin": "https://evil.example"}
    with TestClient(app) as client:
        assert client.get("/api/voice/status", headers=headers).status_code == 403
        assert client.get("/api/voice/status", headers=headers).json()["code"] == "ORIGIN_NOT_ALLOWED"
        assert client.post("/api/voice/transcribe", content=b"123", headers=headers).status_code == 403
        assert client.post("/api/voice/speak", json={"text": "hi"}, headers=headers).status_code == 403
        assert client.post("/api/voice/explain", json={"prompt": "hi"}, headers=headers).status_code == 403


def test_transcribe_payload_too_large_returns_413():
    cfg = _make_voice_settings(api_key="el-secret-key")
    app = create_app(settings=cfg)
    oversized = b"x" * (10 * 1024 * 1024 + 1)
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/transcribe",
            content=oversized,
            headers={"Content-Type": "audio/wav"},
        )
    assert resp.status_code == 413
    assert resp.json()["code"] == "PAYLOAD_TOO_LARGE"


def test_voice_request_field_length_bounds():
    cfg = _make_voice_settings(api_key="el-secret-key")
    app = create_app(settings=cfg)
    with TestClient(app) as client:
        assert client.post("/api/voice/speak", json={"text": ""}).status_code == 422
        assert client.post("/api/voice/speak", json={"text": "a" * 2001}).status_code == 422
        assert client.post("/api/voice/explain", json={"prompt": "a" * 1001}).status_code == 422
        assert client.post("/api/voice/explain", json={"latestHighlight": "a" * 2001}).status_code == 422


@pytest.mark.asyncio
async def test_tts_iter_chunks_propagates_http_error():
    from app.providers.elevenlabs import ElevenLabsClient

    class _BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"chunk1"
            raise httpx.ReadError("stream interrupted")

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, stream=_BrokenStream())
    )
    cfg = _make_voice_settings(api_key="el-secret-key", voice_id="voice-xyz")
    client = ElevenLabsClient(cfg, http_client=httpx.AsyncClient(transport=transport))
    chunks = await client.open_tts_stream("Hello")
    collected = []
    with pytest.raises(httpx.ReadError):
        async for c in chunks:
            collected.append(c)
    assert collected == [b"chunk1"]


@pytest.mark.asyncio
async def test_explain_with_gemini_client_and_unavailable_sanitized():
    from app.providers.gemini import GeminiClient
    from app.providers.ollama import OllamaError

    class _FakeGemini(GeminiClient):
        def __init__(self, should_fail: bool = False) -> None:
            self._should_fail = should_fail
            self._owns_client = False

        async def close(self) -> None:
            return None

        async def chat_text(self, *, system_prompt: str, user_prompt: str) -> str:
            if self._should_fail:
                raise OllamaError("secret-internal-gemini-error-details")
            return "Gemini grounded answer."

    cfg = _make_voice_settings().model_copy(update={"dice_llm_provider": "gemini"})

    app_ok = create_app(settings=cfg, ollama_client=_FakeGemini(should_fail=False))
    with TestClient(app_ok) as client:
        resp_ok = client.post("/api/voice/explain", json={"prompt": "Explain"})
    assert resp_ok.status_code == 200
    assert resp_ok.json()["text"] == "Gemini grounded answer."

    app_err = create_app(settings=cfg, ollama_client=_FakeGemini(should_fail=True))
    with TestClient(app_err) as client:
        resp_err = client.post("/api/voice/explain", json={"prompt": "Explain"})
    assert resp_err.status_code == 503
    assert resp_err.json()["code"] == "GEMINI_UNAVAILABLE"
    assert "secret-internal-gemini-error-details" not in resp_err.text


@pytest.mark.asyncio
async def test_explain_fetches_live_page_excerpt_for_active_source_url(monkeypatch):
    from app.api import voice as voice_mod
    from app.providers.gemini import GeminiClient

    seen_prompts: list[str] = []

    class _CapturingGemini(GeminiClient):
        def __init__(self) -> None:
            self._owns_client = False

        async def close(self) -> None:
            return None

        async def chat_text(self, *, system_prompt: str, user_prompt: str) -> str:
            seen_prompts.append(user_prompt)
            return "Focused tab analysis."

    async def _fake_fetch(url: str, *, max_chars: int = 4000) -> str | None:
        if url == "https://example.com/focused-tab":
            return "Key finding: Latency dropped by 42% in production."
        return None

    monkeypatch.setattr(voice_mod, "_fetch_page_excerpt", _fake_fetch)
    cfg = _make_voice_settings().model_copy(update={"dice_llm_provider": "gemini"})
    app = create_app(settings=cfg, ollama_client=_CapturingGemini())
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/explain",
            json={
                "prompt": "Analyse this tab",
                "activeSourceTitle": "Focused Tab",
                "activeSourceUrl": "https://example.com/focused-tab",
            },
        )
    assert resp.status_code == 200
    assert resp.json()["text"] == "Focused tab analysis."
    assert any("Latency dropped by 42% in production." in p for p in seen_prompts)

    async def _none_fetch(url: str, *, max_chars: int = 4000) -> str | None:
        return None

    monkeypatch.setattr(voice_mod, "_fetch_page_excerpt", _none_fetch)
    with TestClient(app) as client:
        resp2 = client.post(
            "/api/voice/explain",
            json={"prompt": "Analyse this tab", "activeSourceUrl": "https://example.com/empty"},
        )
    assert resp2.status_code == 200


@pytest.mark.asyncio
async def test_explain_standalone_tab_skips_unrelated_session_and_extracts_meta(monkeypatch):
    from app.api import voice as voice_mod
    from app.providers.gemini import GeminiClient

    seen_prompts: list[str] = []

    class _CapturingGemini(GeminiClient):
        def __init__(self) -> None:
            self._owns_client = False

        async def close(self) -> None:
            return None

        async def chat_text(self, *, system_prompt: str, user_prompt: str) -> str:
            seen_prompts.append(user_prompt)
            return "Weather summary."

    class _FakeResp:
        status_code = 200
        text = (
            "<html><head><title>Bengaluru Weather</title>"
            '<meta name="description" content="Partly cloudy, 24C with light winds.">'
            "</head><body><h1>Today</h1></body></html>"
        )

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str):
            return _FakeResp()

        async def aclose(self):
            return None

    monkeypatch.setattr(voice_mod, "validate_url", lambda url, allow_private=False: (True, "ok"))
    monkeypatch.setattr(voice_mod.httpx, "AsyncClient", _FakeAsyncClient)
    cfg = _make_voice_settings().model_copy(update={"dice_llm_provider": "gemini"})
    app = create_app(settings=cfg, ollama_client=_CapturingGemini())
    with TestClient(app) as client:
        resp = client.post(
            "/api/voice/explain",
            json={
                "prompt": "Analyse this browser tab.",
                "activeSourceTitle": "Bengaluru Weather",
                "activeSourceUrl": "https://weather.com/today",
            },
        )
    assert resp.status_code == 200
    assert seen_prompts
    assert "Research topic:" not in seen_prompts[0]
    assert "Partly cloudy, 24C with light winds." in seen_prompts[0]
