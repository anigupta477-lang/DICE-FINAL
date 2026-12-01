export const DEFAULT_BACKEND_HTTP_URL = 'http://127.0.0.1:8000';
export const DEFAULT_BACKEND_WS_URL = 'ws://127.0.0.1:8000/ws/research';
const DEFAULT_STORAGE_KEY = 'dice.supabase.session';
const REFRESH_LEEWAY_SECONDS = 60;

export interface AuthUser {
  id: string;
  email?: string;
  role?: string;
}

export interface AuthSession {
  accessToken: string;
  refreshToken: string;
  expiresAt: number;
  tokenType: string;
  user: AuthUser | null;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface AuthClientOptions {
  supabaseUrl?: string;
  supabaseAnonKey?: string;
  fetchImpl?: typeof fetch;
  storage?: StorageLike | null;
  storageKey?: string;
  nowSeconds?: () => number;
}

export class AuthClientError extends Error {
  public readonly code: string;
  public readonly status: number;

  constructor(code: string, message: string, status = 400) {
    super(message);
    this.name = 'AuthClientError';
    this.code = code;
    this.status = status;
  }
}

function readViteEnv(name: string): string {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  return (env?.[name] ?? '').trim();
}

function getDefaultStorage(): StorageLike | null {
  try {
    if (typeof localStorage !== 'undefined') {
      return localStorage;
    }
  } catch {
    // Ignore restricted storage environments.
  }
  return null;
}

export function resolveBackendHttpUrl(override?: string): string {
  const raw = (override ?? readViteEnv('VITE_BACKEND_URL')).trim();
  if (!raw) {
    return DEFAULT_BACKEND_HTTP_URL;
  }
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === 'ws:') {
      parsed.protocol = 'http:';
    } else if (parsed.protocol === 'wss:') {
      parsed.protocol = 'https:';
    } else if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return DEFAULT_BACKEND_HTTP_URL;
    }
    let path = parsed.pathname.replace(/\/+$/, '');
    if (path.endsWith('/ws/research')) {
      path = path.slice(0, -'/ws/research'.length);
    }
    return `${parsed.protocol}//${parsed.host}${path}`;
  } catch {
    return DEFAULT_BACKEND_HTTP_URL;
  }
}

export function resolveBackendWsUrl(override?: string): string {
  const raw = (override ?? readViteEnv('VITE_BACKEND_URL')).trim();
  if (!raw) {
    return DEFAULT_BACKEND_WS_URL;
  }
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === 'https:') {
      parsed.protocol = 'wss:';
    } else if (parsed.protocol === 'http:') {
      parsed.protocol = 'ws:';
    } else if (parsed.protocol !== 'ws:' && parsed.protocol !== 'wss:') {
      return DEFAULT_BACKEND_WS_URL;
    }
    const cleanPath = parsed.pathname.replace(/\/+$/, '');
    parsed.pathname = cleanPath.endsWith('/ws/research') ? cleanPath : `${cleanPath}/ws/research`;
    return parsed.toString();
  } catch {
    return DEFAULT_BACKEND_WS_URL;
  }
}

interface SupabaseTokenResponse {
  access_token?: unknown;
  refresh_token?: unknown;
  expires_in?: unknown;
  expires_at?: unknown;
  token_type?: unknown;
  user?: {
    id?: unknown;
    email?: unknown;
    role?: unknown;
  } | null;
  error?: unknown;
  error_code?: unknown;
  error_description?: unknown;
  msg?: unknown;
  message?: unknown;
}

export class AuthClient {
  private readonly supabaseUrl: string;
  private readonly supabaseAnonKey: string;
  private readonly fetchImpl: typeof fetch;
  private readonly storage: StorageLike | null;
  private readonly storageKey: string;
  private readonly nowSeconds: () => number;

  private memorySession: AuthSession | null = null;
  private refreshPromise: Promise<AuthSession | null> | null = null;

  constructor(options: AuthClientOptions = {}) {
    this.supabaseUrl = (options.supabaseUrl ?? readViteEnv('VITE_SUPABASE_URL')).replace(/\/+$/, '');
    this.supabaseAnonKey = (options.supabaseAnonKey ?? readViteEnv('VITE_SUPABASE_ANON_KEY')).trim();
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
    this.storage = options.storage === undefined ? getDefaultStorage() : options.storage;
    this.storageKey = options.storageKey ?? DEFAULT_STORAGE_KEY;
    this.nowSeconds = options.nowSeconds ?? (() => Math.floor(Date.now() / 1000));
    this.memorySession = this.readStoredSession();
  }

  isConfigured(): boolean {
    return Boolean(this.supabaseUrl && this.supabaseAnonKey);
  }

  getSession(): AuthSession | null {
    if (!this.isConfigured()) {
      return null;
    }
    if (!this.memorySession) {
      this.memorySession = this.readStoredSession();
    }
    return this.memorySession;
  }

  async signInWithPassword(email: string, password: string): Promise<AuthSession | null> {
    if (!this.isConfigured()) {
      return null;
    }
    const data = await this.postAuth('/auth/v1/token?grant_type=password', { email, password });
    const session = this.parseSession(data);
    this.persistSession(session);
    return session;
  }

  async signUp(email: string, password: string): Promise<AuthSession | null> {
    if (!this.isConfigured()) {
      return null;
    }
    const data = await this.postAuth('/auth/v1/signup', { email, password });
    if (typeof data.access_token === 'string' && data.access_token) {
      const session = this.parseSession(data);
      this.persistSession(session);
      return session;
    }
    // Email confirmation enabled: signup succeeded without an active session yet.
    return null;
  }

  async refreshSession(refreshToken?: string): Promise<AuthSession | null> {
    if (!this.isConfigured()) {
      return null;
    }
    const token = refreshToken ?? this.getSession()?.refreshToken;
    if (!token) {
      return null;
    }
    if (this.refreshPromise && !refreshToken) {
      return this.refreshPromise;
    }
    const run = (async () => {
      try {
        const data = await this.postAuth('/auth/v1/token?grant_type=refresh_token', {
          refresh_token: token,
        });
        const session = this.parseSession(data);
        this.persistSession(session);
        return session;
      } catch (err) {
        if (err instanceof AuthClientError && (err.status === 400 || err.status === 401)) {
          this.persistSession(null);
        }
        throw err;
      } finally {
        if (!refreshToken) {
          this.refreshPromise = null;
        }
      }
    })();

    if (!refreshToken) {
      this.refreshPromise = run;
    }
    return run;
  }

  async signOut(): Promise<void> {
    const session = this.getSession();
    this.persistSession(null);
    if (!this.isConfigured() || !session?.accessToken) {
      return;
    }
    try {
      await this.fetchImpl(`${this.supabaseUrl}/auth/v1/logout`, {
        method: 'POST',
        headers: {
          apikey: this.supabaseAnonKey,
          Authorization: `Bearer ${session.accessToken}`,
        },
      });
    } catch {
      // Local session is already cleared; ignore network errors on signOut.
    }
  }

  async getAccessToken(): Promise<string | null> {
    if (!this.isConfigured()) {
      return null;
    }
    const session = this.getSession();
    if (!session) {
      return null;
    }
    if (session.expiresAt > this.nowSeconds() + REFRESH_LEEWAY_SECONDS) {
      return session.accessToken;
    }
    if (!session.refreshToken) {
      this.persistSession(null);
      return null;
    }
    try {
      const refreshed = await this.refreshSession();
      return refreshed?.accessToken ?? null;
    } catch {
      return null;
    }
  }

  private async postAuth(path: string, body: Record<string, unknown>): Promise<SupabaseTokenResponse> {
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.supabaseUrl}${path}`, {
        method: 'POST',
        headers: {
          apikey: this.supabaseAnonKey,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
      });
    } catch (err) {
      throw new AuthClientError(
        'AUTH_NETWORK_ERROR',
        err instanceof Error ? err.message : 'Unable to reach auth service.',
        503,
      );
    }

    let data: SupabaseTokenResponse = {};
    try {
      data = (await response.json()) as SupabaseTokenResponse;
    } catch {
      // Keep empty object for fallback message.
    }

    if (!response.ok) {
      const code =
        typeof data.error_code === 'string'
          ? data.error_code
          : typeof data.error === 'string'
            ? data.error
            : 'AUTH_FAILED';
      const message =
        typeof data.error_description === 'string'
          ? data.error_description
          : typeof data.msg === 'string'
            ? data.msg
            : typeof data.message === 'string'
              ? data.message
              : `Auth request failed with status ${response.status}.`;
      throw new AuthClientError(code, message, response.status);
    }

    return data;
  }

  private parseSession(data: SupabaseTokenResponse): AuthSession {
    const accessToken = typeof data.access_token === 'string' ? data.access_token : '';
    if (!accessToken) {
      throw new AuthClientError('AUTH_BAD_RESPONSE', 'Missing access_token in auth response.', 502);
    }
    const refreshToken = typeof data.refresh_token === 'string' ? data.refresh_token : '';
    const expiresIn = typeof data.expires_in === 'number' ? data.expires_in : 3600;
    const expiresAt =
      typeof data.expires_at === 'number' ? data.expires_at : this.nowSeconds() + expiresIn;
    const tokenType = typeof data.token_type === 'string' ? data.token_type : 'bearer';
    const rawUser = data.user;
    const user: AuthUser | null =
      rawUser && typeof rawUser === 'object' && typeof rawUser.id === 'string'
        ? {
            id: rawUser.id,
            email: typeof rawUser.email === 'string' ? rawUser.email : undefined,
            role: typeof rawUser.role === 'string' ? rawUser.role : undefined,
          }
        : null;

    return { accessToken, refreshToken, expiresAt, tokenType, user };
  }

  private readStoredSession(): AuthSession | null {
    if (!this.storage) {
      return null;
    }
    try {
      const raw = this.storage.getItem(this.storageKey);
      if (!raw) {
        return null;
      }
      const parsed = JSON.parse(raw) as Partial<AuthSession>;
      if (
        typeof parsed?.accessToken !== 'string' ||
        typeof parsed?.refreshToken !== 'string' ||
        typeof parsed?.expiresAt !== 'number'
      ) {
        return null;
      }
      return {
        accessToken: parsed.accessToken,
        refreshToken: parsed.refreshToken,
        expiresAt: parsed.expiresAt,
        tokenType: typeof parsed.tokenType === 'string' ? parsed.tokenType : 'bearer',
        user: parsed.user ?? null,
      };
    } catch {
      return null;
    }
  }

  private persistSession(session: AuthSession | null): void {
    this.memorySession = session;
    if (!this.storage) {
      return;
    }
    try {
      if (session) {
        this.storage.setItem(this.storageKey, JSON.stringify(session));
      } else {
        this.storage.removeItem(this.storageKey);
      }
    } catch {
      // Ignore storage quota/access errors.
    }
  }
}

const defaultAuthClient = new AuthClient();

export function isAuthConfigured(): boolean {
  return defaultAuthClient.isConfigured();
}

export function getSession(): AuthSession | null {
  return defaultAuthClient.getSession();
}

export function signInWithPassword(email: string, password: string): Promise<AuthSession | null> {
  return defaultAuthClient.signInWithPassword(email, password);
}

export function signUp(email: string, password: string): Promise<AuthSession | null> {
  return defaultAuthClient.signUp(email, password);
}

export function refreshSession(refreshToken?: string): Promise<AuthSession | null> {
  return defaultAuthClient.refreshSession(refreshToken);
}

export function signOut(): Promise<void> {
  return defaultAuthClient.signOut();
}

export function getAccessToken(): Promise<string | null> {
  return defaultAuthClient.getAccessToken();
}
