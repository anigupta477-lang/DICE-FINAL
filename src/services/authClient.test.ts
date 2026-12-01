import { describe, expect, it, vi } from 'vitest';
import {
  AuthClient,
  AuthClientError,
  DEFAULT_BACKEND_HTTP_URL,
  DEFAULT_BACKEND_WS_URL,
  resolveBackendHttpUrl,
  resolveBackendWsUrl,
  type StorageLike,
} from './authClient';

function createMemoryStorage(): StorageLike {
  const store = new Map<string, string>();
  return {
    getItem: (key) => store.get(key) ?? null,
    setItem: (key, value) => {
      store.set(key, value);
    },
    removeItem: (key) => {
      store.delete(key);
    },
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('resolveBackendHttpUrl / resolveBackendWsUrl', () => {
  it('falls back to localhost defaults when unset', () => {
    expect(resolveBackendHttpUrl('')).toBe(DEFAULT_BACKEND_HTTP_URL);
    expect(resolveBackendWsUrl('')).toBe(DEFAULT_BACKEND_WS_URL);
  });

  it('derives https/wss and http/ws URLs cleanly', () => {
    expect(resolveBackendHttpUrl('https://dice-api.onrender.com/')).toBe(
      'https://dice-api.onrender.com',
    );
    expect(resolveBackendWsUrl('https://dice-api.onrender.com/')).toBe(
      'wss://dice-api.onrender.com/ws/research',
    );
    expect(resolveBackendWsUrl('http://localhost:9000')).toBe('ws://localhost:9000/ws/research');
    expect(resolveBackendHttpUrl('wss://dice-api.onrender.com/ws/research')).toBe(
      'https://dice-api.onrender.com',
    );
  });
});

describe('AuthClient', () => {
  it('returns null cleanly when Supabase env vars are unset (local dev mode)', async () => {
    const fetchImpl = vi.fn();
    const client = new AuthClient({
      supabaseUrl: '',
      supabaseAnonKey: '',
      fetchImpl: fetchImpl as never,
      storage: createMemoryStorage(),
    });

    expect(client.isConfigured()).toBe(false);
    expect(client.getSession()).toBeNull();
    await expect(client.getAccessToken()).resolves.toBeNull();
    await expect(client.signInWithPassword('a@b.com', 'secret')).resolves.toBeNull();
    await expect(client.signUp('a@b.com', 'secret')).resolves.toBeNull();
    await expect(client.refreshSession()).resolves.toBeNull();
    await expect(client.signOut()).resolves.toBeUndefined();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it('signs in, persists session, refreshes when near expiry, and signs out', async () => {
    let now = 1000;
    const storage = createMemoryStorage();
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.endsWith('/auth/v1/token?grant_type=password')) {
        return jsonResponse({
          access_token: 'tok-1',
          refresh_token: 'ref-1',
          expires_in: 300,
          token_type: 'bearer',
          user: { id: 'user-1', email: 'u@example.com', role: 'authenticated' },
        });
      }
      if (url.endsWith('/auth/v1/token?grant_type=refresh_token')) {
        return jsonResponse({
          access_token: 'tok-2',
          refresh_token: 'ref-2',
          expires_in: 3600,
          token_type: 'bearer',
          user: { id: 'user-1', email: 'u@example.com', role: 'authenticated' },
        });
      }
      if (url.endsWith('/auth/v1/logout')) {
        return new Response(null, { status: 204 });
      }
      return jsonResponse({}, 404);
    });

    const client = new AuthClient({
      supabaseUrl: 'https://proj.supabase.co',
      supabaseAnonKey: 'anon-key',
      fetchImpl: fetchImpl as never,
      storage,
      nowSeconds: () => now,
    });

    const session = await client.signInWithPassword('u@example.com', 'pw');
    expect(session?.accessToken).toBe('tok-1');
    expect(client.getSession()?.user?.id).toBe('user-1');
    await expect(client.getAccessToken()).resolves.toBe('tok-1');

    // Advance within refresh leeway (expiresAt = 1300, leeway = 60 -> refresh at >= 1240)
    now = 1250;
    await expect(client.getAccessToken()).resolves.toBe('tok-2');
    expect(client.getSession()?.refreshToken).toBe('ref-2');

    await client.signOut();
    expect(client.getSession()).toBeNull();
    await expect(client.getAccessToken()).resolves.toBeNull();
  });

  it('surfaces AuthClientError on failed sign-in', async () => {
    const fetchImpl = vi.fn(async () =>
      jsonResponse({ error_code: 'invalid_credentials', error_description: 'Bad login' }, 400),
    );
    const client = new AuthClient({
      supabaseUrl: 'https://proj.supabase.co',
      supabaseAnonKey: 'anon-key',
      fetchImpl: fetchImpl as never,
      storage: createMemoryStorage(),
    });

    await expect(client.signInWithPassword('u@example.com', 'wrong')).rejects.toMatchObject({
      name: 'AuthClientError',
      code: 'invalid_credentials',
      message: 'Bad login',
      status: 400,
    });
    expect(AuthClientError).toBeDefined();
  });
});
