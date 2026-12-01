export const DEFAULT_BACKEND_HTTP_URL = 'http://127.0.0.1:8000';

export class VoiceClientError extends Error {
  public readonly code: string;
  public readonly status: number;

  constructor(code: string, message: string, status = 500) {
    super(message);
    this.name = 'VoiceClientError';
    this.code = code;
    this.status = status;
  }
}

export interface VoiceBackendStatus {
  configured: boolean;
  sttConfigured: boolean;
  ttsConfigured: boolean;
  sttModel: string;
  ttsModel: string;
}

export interface TranscribeResult {
  text: string;
  model: string;
}

export interface ExplainPayload {
  prompt: string;
  requestId?: string | null;
  activeSourceTitle?: string;
  activeSourceUrl?: string;
  latestHighlight?: string;
}

export interface ExplainResult {
  text: string;
  available: boolean;
}

export interface VoiceClientOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
}

export function deriveHttpUrlFromWs(wsUrl?: string): string {
  if (!wsUrl) {
    return DEFAULT_BACKEND_HTTP_URL;
  }
  try {
    const parsed = new URL(wsUrl);
    const protocol = parsed.protocol === 'wss:' ? 'https:' : 'http:';
    return `${protocol}//${parsed.host}`;
  } catch {
    return DEFAULT_BACKEND_HTTP_URL;
  }
}

function extensionForMime(mimeType: string): string {
  const clean = mimeType.split(';')[0].trim().toLowerCase();
  switch (clean) {
    case 'audio/ogg':
      return 'recording.ogg';
    case 'audio/wav':
    case 'audio/wave':
    case 'audio/x-wav':
      return 'recording.wav';
    case 'audio/mp4':
      return 'recording.m4a';
    case 'audio/mpeg':
    case 'audio/mp3':
      return 'recording.mp3';
    default:
      return 'recording.webm';
  }
}

async function parseErrorResponse(response: Response, fallbackCode: string): Promise<VoiceClientError> {
  try {
    const data = (await response.json()) as { code?: unknown; message?: unknown };
    const code = typeof data.code === 'string' && data.code ? data.code : fallbackCode;
    const message =
      typeof data.message === 'string' && data.message
        ? data.message
        : `Request failed with status ${response.status}.`;
    return new VoiceClientError(code, message, response.status);
  } catch {
    return new VoiceClientError(
      fallbackCode,
      `Request failed with status ${response.status}.`,
      response.status,
    );
  }
}

export class VoiceClient {
  private readonly baseUrl: string;
  private readonly fetchImpl: typeof fetch;

  constructor(options: VoiceClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? DEFAULT_BACKEND_HTTP_URL).replace(/\/+$/, '');
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
  }

  async getStatus(): Promise<VoiceBackendStatus> {
    const response = await this.fetchImpl(`${this.baseUrl}/api/voice/status`);
    if (!response.ok) {
      throw await parseErrorResponse(response, 'VOICE_STATUS_ERROR');
    }
    return (await response.json()) as VoiceBackendStatus;
  }

  async transcribeAudio(audio: Blob, mimeType?: string): Promise<TranscribeResult> {
    const resolvedMime = (mimeType || audio.type || 'audio/webm').split(';')[0].trim() || 'audio/webm';
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/transcribe`, {
        method: 'POST',
        headers: {
          'Content-Type': resolvedMime,
          'X-Audio-Filename': extensionForMime(resolvedMime),
        },
        body: audio,
      });
    } catch (err) {
      throw new VoiceClientError(
        'BACKEND_UNREACHABLE',
        err instanceof Error ? err.message : 'Backend voice service unreachable.',
        503,
      );
    }

    if (!response.ok) {
      throw await parseErrorResponse(response, 'STT_FAILED');
    }
    return (await response.json()) as TranscribeResult;
  }

  async synthesizeSpeech(text: string, signal?: AbortSignal): Promise<Blob> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/speak`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text }),
        signal,
      });
    } catch (err) {
      if (err instanceof Error && err.name === 'AbortError') {
        throw new VoiceClientError('TTS_ABORTED', 'Speech synthesis cancelled.', 499);
      }
      throw new VoiceClientError(
        'BACKEND_UNREACHABLE',
        err instanceof Error ? err.message : 'Backend voice service unreachable.',
        503,
      );
    }

    if (!response.ok) {
      throw await parseErrorResponse(response, 'TTS_FAILED');
    }
    return await response.blob();
  }

  async explain(payload: ExplainPayload): Promise<ExplainResult> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/explain`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
    } catch (err) {
      throw new VoiceClientError(
        'BACKEND_UNREACHABLE',
        err instanceof Error ? err.message : 'Backend explain service unreachable.',
        503,
      );
    }

    if (!response.ok) {
      throw await parseErrorResponse(response, 'OLLAMA_UNAVAILABLE');
    }
    return (await response.json()) as ExplainResult;
  }
}
