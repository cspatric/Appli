/**
 * Who is signed in, and where to send them if nobody is.
 *
 * `enabled` and `authenticated` are two different questions and the UI needs
 * both: a deployment with no OAuth client configured is open to everybody, and
 * showing it a "Sign in" button that leads nowhere would be worse than showing
 * nothing.
 */
import { useCallback, useEffect, useState } from 'react';

import { api, type AuthProviderList, type SessionResponse } from '../api/client';

export interface Session {
  loading: boolean;
  enabled: boolean;
  authenticated: boolean;
  email: string | null;
  name: string | null;
  providers: AuthProviderList['providers'];
  signOut: () => Promise<void>;
}

export function useSession(): Session {
  const [session, setSession] = useState<SessionResponse | null>(null);
  const [providers, setProviders] = useState<AuthProviderList['providers']>([]);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      const current = await api.session().catch(() => null);
      if (cancelled) return;
      setSession(current ?? { enabled: true, authenticated: false, email: null, name: null });

      if (current && !current.authenticated && current.enabled) {
        const available = await api.providers().catch(() => null);
        if (!cancelled && available) setProviders(available.providers);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const signOut = useCallback(async () => {
    await api.signOut().catch(() => undefined);
    window.location.assign('/');
  }, []);

  return {
    loading: session === null,
    enabled: session?.enabled ?? true,
    authenticated: session?.authenticated ?? false,
    email: session?.email ?? null,
    name: session?.name ?? null,
    providers,
    signOut,
  };
}
