import { getSidecarStatus, isTauriRuntime, type SidecarStatusPayload } from './desktop';

export const DEFAULT_SIDECAR_URL = 'http://127.0.0.1:8765';

export interface SidecarOpenResult {
  requestedUrl: string;
  finalUrl: string;
  title: string;
  statusCode: number | null;
}

export interface SidecarCaptureResult {
  passage: string;
  startOffset: number | null;
  endOffset: number | null;
  headingPath: string[];
}

export interface SidecarCloseResult {
  closed: boolean;
}

export interface SidecarHealthResult {
  status: string;
  service: string;
  browserActive: boolean;
}

export class SidecarClientError extends Error {
  public readonly code: string;
  public readonly status: number;

  constructor(code: string, message: string, status = 500) {
    super(message);
    this.name = 'SidecarClientError';
    this.code = code;
    this.status = status;
  }
}

export interface SidecarClientOptions {
  baseUrl?: string;
  token?: string;
  fetchImpl?: typeof fetch;
  getStatus?: () => Promise<SidecarStatusPayload>;
}

function readViteEnv(name: string): string {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  return (env?.[name] ?? '').trim();
}

async function parseSidecarError(response: Response, fallbackCode: string): Promise<SidecarClientError> {
  try {
    const raw = (await response.json()) as {
      code?: unknown;
      message?: unknown;
      detail?: { code?: unknown; message?: unknown } | string;
    };
    const detail = raw.detail && typeof raw.detail === 'object' ? raw.detail : null;
    const code =
      typeof raw.code === 'string' && raw.code
        ? raw.code
        : typeof detail?.code === 'string' && detail.code
          ? detail.code
          : fallbackCode;
    const message =
      typeof raw.message === 'string' && raw.message
        ? raw.message
        : typeof detail?.message === 'string' && detail.message
          ? detail.message
          : typeof raw.detail === 'string' && raw.detail
            ? raw.detail
            : `Sidecar request failed with status ${response.status}.`;
    return new SidecarClientError(code, message, response.status);
  } catch {
    return new SidecarClientError(
      fallbackCode,
      `Sidecar request failed with status ${response.status}.`,
      response.status,
    );
  }
}

export class SidecarClient {
  private readonly explicitBaseUrl?: string;
  private readonly explicitToken?: string;
  private readonly fetchImpl: typeof fetch;
  private readonly getStatusImpl?: () => Promise<SidecarStatusPayload>;

  constructor(options: SidecarClientOptions = {}) {
    this.explicitBaseUrl = options.baseUrl?.trim().replace(/\/+$/, '');
    this.explicitToken = options.token;
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
    this.getStatusImpl = options.getStatus;
  }

  private async resolveConfig(): Promise<{ baseUrl: string; token: string }> {
    let baseUrl = this.explicitBaseUrl || readViteEnv('VITE_SIDECAR_URL') || DEFAULT_SIDECAR_URL;
    let token = this.explicitToken ?? readViteEnv('VITE_SIDECAR_TOKEN');

    if (this.getStatusImpl || (isTauriRuntime() && (!this.explicitBaseUrl || this.explicitToken === undefined))) {
      try {
        const status = await (this.getStatusImpl ? this.getStatusImpl() : getSidecarStatus());
        if (!this.explicitBaseUrl && status.url) {
          baseUrl = status.url;
        }
        if (this.explicitToken === undefined && status.token) {
          token = status.token;
        }
      } catch {
        // Fall back to env/default values.
      }
    }

    return {
      baseUrl: baseUrl.replace(/\/+$/, ''),
      token: token.trim(),
    };
  }

  private async requestJson<T>(
    path: string,
    init: { method: 'GET' | 'POST'; body?: Record<string, unknown> },
    fallbackErrorCode: string,
  ): Promise<T> {
    const { baseUrl, token } = await this.resolveConfig();
    const headers: Record<string, string> = {};
    if (init.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (token) {
      headers['X-Sidecar-Token'] = token;
    }

    let response: Response;
    try {
      response = await this.fetchImpl(`${baseUrl}${path}`, {
        method: init.method,
        headers,
        body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
      });
    } catch (err) {
      throw new SidecarClientError(
        'SIDECAR_UNAVAILABLE',
        err instanceof Error ? err.message : 'Local browser sidecar is unreachable.',
        503,
      );
    }

    if (!response.ok) {
      throw await parseSidecarError(response, fallbackErrorCode);
    }

    return (await response.json()) as T;
  }

  checkHealth(): Promise<SidecarHealthResult> {
    return this.requestJson<SidecarHealthResult>('/health', { method: 'GET' }, 'SIDECAR_UNHEALTHY');
  }

  openSource(url: string): Promise<SidecarOpenResult> {
    return this.requestJson<SidecarOpenResult>(
      '/browser/open',
      { method: 'POST', body: { url } },
      'SOURCE_OPEN_FAILED',
    );
  }

  captureSelection(): Promise<SidecarCaptureResult> {
    return this.requestJson<SidecarCaptureResult>(
      '/browser/capture-selection',
      { method: 'POST' },
      'CAPTURE_SELECTION_FAILED',
    );
  }

  closeBrowser(): Promise<SidecarCloseResult> {
    return this.requestJson<SidecarCloseResult>(
      '/browser/close',
      { method: 'POST' },
      'BROWSER_CLOSE_FAILED',
    );
  }
}
