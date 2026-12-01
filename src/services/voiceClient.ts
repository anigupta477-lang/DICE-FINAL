import {
  DEFAULT_BACKEND_HTTP_URL as AUTH_DEFAULT_BACKEND_HTTP_URL,
  getAccessToken,
  resolveBackendHttpUrl,
} from './authClient';

export const DEFAULT_BACKEND_HTTP_URL = AUTH_DEFAULT_BACKEND_HTTP_URL;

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

export interface VoiceTimeouts {
  transcribeMs: number;
  speakMs: number;
  explainMs: number;
}

const DEFAULT_TIMEOUTS: VoiceTimeouts = {
  transcribeMs: 20000,
  speakMs: 15000,
  explainMs: 20000,
};

export interface VoiceClientOptions {
  baseUrl?: string;
  fetchImpl?: typeof fetch;
  timeouts?: Partial<VoiceTimeouts>;
  getAccessToken?: () => Promise<string | null> | string | null;
}

/** Run a request that is aborted by the caller's signal and fails with VOICE_TIMEOUT when slow. */
function withDeadline<T>(
  timeoutMs: number,
  signal: AbortSignal | undefined,
  run: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  const controller = new AbortController();
  const forwardAbort = () => controller.abort();
  signal?.addEventListener('abort', forwardAbort, { once: true });
  if (signal?.aborted) forwardAbort();

  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(
        new VoiceClientError(
          'VOICE_TIMEOUT',
          'The voice service took too long to respond. Please try again.',
          504,
        ),
      );
      controller.abort();
    }, timeoutMs);
  });

  return Promise.race([run(controller.signal), deadline]).finally(() => {
    clearTimeout(timer);
    signal?.removeEventListener('abort', forwardAbort);
  });
}

export function deriveHttpUrlFromWs(wsUrl?: string): string {
  if (!wsUrl) {
    return resolveBackendHttpUrl();
  }
  try {
    const parsed = new URL(wsUrl);
    const protocol = parsed.protocol === 'wss:' ? 'https:' : 'http:';
    return `${protocol}//${parsed.host}`;
  } catch {
    return resolveBackendHttpUrl();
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
  private readonly timeouts: VoiceTimeouts;
  private readonly getAccessTokenFn: () => Promise<string | null> | string | null;

  constructor(options: VoiceClientOptions = {}) {
    this.baseUrl = (options.baseUrl ?? resolveBackendHttpUrl()).replace(/\/+$/, '');
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
    this.timeouts = { ...DEFAULT_TIMEOUTS, ...options.timeouts };
    this.getAccessTokenFn = options.getAccessToken ?? getAccessToken;
  }

  private async authHeaders(): Promise<Record<string, string>> {
    try {
      const token = await this.getAccessTokenFn();
      return token ? { Authorization: `Bearer ${token}` } : {};
    } catch {
      return {};
    }
  }

  async getStatus(): Promise<VoiceBackendStatus> {
    const headers = await this.authHeaders();
    const response = await this.fetchImpl(`${this.baseUrl}/api/voice/status`, { headers });
    if (!response.ok) {
      throw await parseErrorResponse(response, 'VOICE_STATUS_ERROR');
    }
    return (await response.json()) as VoiceBackendStatus;
  }

  transcribeAudio(audio: Blob, mimeType?: string, signal?: AbortSignal): Promise<TranscribeResult> {
    return withDeadline(this.timeouts.transcribeMs, signal, (requestSignal) =>
      this.requestTranscript(audio, mimeType, requestSignal),
    );
  }

  private async requestTranscript(
    audio: Blob,
    mimeType: string | undefined,
    signal: AbortSignal,
  ): Promise<TranscribeResult> {
    const resolvedMime = (mimeType || audio.type || 'audio/webm').split(';')[0].trim() || 'audio/webm';
    const auth = await this.authHeaders();
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/transcribe`, {
        method: 'POST',
        headers: {
          ...auth,
          'Content-Type': resolvedMime,
          'X-Audio-Filename': extensionForMime(resolvedMime),
        },
        body: audio,
        signal,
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

  synthesizeSpeech(text: string, signal?: AbortSignal): Promise<Blob> {
    return withDeadline(this.timeouts.speakMs, signal, (requestSignal) =>
      this.requestSpeech(text, requestSignal),
    );
  }

  private async requestSpeech(text: string, signal: AbortSignal): Promise<Blob> {
    const auth = await this.authHeaders();
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/speak`, {
        method: 'POST',
        headers: { ...auth, 'Content-Type': 'application/json' },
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

  explain(payload: ExplainPayload, signal?: AbortSignal): Promise<ExplainResult> {
    return withDeadline(this.timeouts.explainMs, signal, (requestSignal) =>
      this.requestExplanation(payload, requestSignal),
    );
  }

  private async requestExplanation(
    payload: ExplainPayload,
    signal: AbortSignal,
  ): Promise<ExplainResult> {
    const auth = await this.authHeaders();
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}/api/voice/explain`, {
        method: 'POST',
        headers: { ...auth, 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal,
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
