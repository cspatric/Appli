/** The API client: credentials, the CSRF header, and how failures arrive. */
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, api } from '../api/client';

/**
 * The options fetch was called with, checked rather than asserted away.
 *
 * `noUncheckedIndexedAccess` is on, and it is right: reaching into a spy's call
 * list is exactly where a test quietly passes because the call never happened.
 */
function firstCallInit(spy: ReturnType<typeof vi.fn>): RequestInit & { headers: Record<string, string> } {
  const call = spy.mock.calls[0];
  if (!call) throw new Error('fetch was never called');

  return call[1] as RequestInit & { headers: Record<string, string> };
}

function mockFetch(body: unknown, init: { ok?: boolean; status?: number } = {}) {
  const spy = vi.fn().mockResolvedValue({
    ok: init.ok ?? true,
    status: init.status ?? 200,
    json: async () => body,
  });
  vi.stubGlobal('fetch', spy);

  return spy;
}

describe('the API client', () => {
  beforeEach(() => {
    document.cookie = 'XSRF-TOKEN=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
  });

  it('sends the session cookie', async () => {
    const fetchSpy = mockFetch({ enabled: false, authenticated: false });

    await api.session();

    expect(firstCallInit(fetchSpy)).toMatchObject({ credentials: 'same-origin' });
  });

  it('reads the CSRF token from the cookie and sends it back in a header', () => {
    document.cookie = 'XSRF-TOKEN=token-from-cookie; path=/';
    const fetchSpy = mockFetch({ id: 1, status: 'ready' });

    void api.generate({ job_posting: 'x'.repeat(60), language: 'en', notes: null });

    expect(firstCallInit(fetchSpy).headers['X-CSRF-Token']).toBe('token-from-cookie');
  });

  it('sends an empty token rather than a stale one when there is no cookie', () => {
    const fetchSpy = mockFetch({});

    void api.history();

    expect(firstCallInit(fetchSpy).headers['X-CSRF-Token']).toBe('');
  });

  it('turns the error body into a message a person can read', async () => {
    mockFetch({ error: 'job_posting: String should have at least 40 characters' },
      { ok: false, status: 422 });

    await expect(api.generate({ job_posting: 'short', language: 'en', notes: null })).rejects.toThrow(
      'at least 40 characters',
    );
  });

  it('reports a 401 as such, so the caller can show the gate', async () => {
    mockFetch({ error: 'Sign in to use this.' }, { ok: false, status: 401 });

    await api.history().catch((failure: unknown) => {
      expect(failure).toBeInstanceOf(ApiError);
      expect((failure as ApiError).isUnauthenticated).toBe(true);
    });

    expect.assertions(2);
  });

  it('falls back to the status when the body is not the JSON it promised', async () => {
    // A proxy or a crash answered, not the application.
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 502,
      json: async () => {
        throw new Error('not json');
      },
    }));

    await expect(api.history()).rejects.toThrow('Request failed (502)');
  });

  it('builds the PDF URL rather than fetching it', () => {
    // The browser downloads it, and the cookie goes with the navigation.
    expect(api.pdfUrl(7)).toBe('/api/resumes/7.pdf');
  });
});
