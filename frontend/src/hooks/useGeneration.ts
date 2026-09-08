/**
 * Asking for a resume, and waiting for one.
 *
 * The POST does not return a resume, it returns an id: the model takes 15 to 90
 * seconds and the compilation adds to that, so the request is not held open.
 * This hook owns the waiting — it polls the state endpoint until the record
 * settles, and it stops polling when the component goes away, which is the bug
 * this would otherwise have: a page navigated away from, still hammering an
 * endpoint every two and a half seconds.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { ApiError, api, type GenerationRequest, type ResumeDetail } from '../api/client';

export const POLL_INTERVAL_MS = 2500;

/** Eleven minutes, the point at which the server gives a record up for lost. */
export const MAX_POLLS = 264;

export type Phase = 'idle' | 'working' | 'done' | 'error';

export interface Generation {
  phase: Phase;
  message: string;
  resume: ResumeDetail | null;
  error: string | null;
  generate: (payload: GenerationRequest) => Promise<void>;
  open: (id: number) => Promise<void>;
  reset: () => void;
}

export function useGeneration(onFinished?: () => void): Generation {
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState('');
  const [resume, setResume] = useState<ResumeDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

  const follow = useCallback(async (id: number) => {
    for (let attempt = 0; attempt < MAX_POLLS; attempt += 1) {
      await wait(POLL_INTERVAL_MS);
      if (!alive.current) return null;

      const state = await api.state(id);

      if (state.status === 'failed') throw new ApiError(500, state.error ?? 'The generation failed.');
      if (state.status === 'ready') return state;
    }

    throw new ApiError(504, 'The generation took longer than expected.');
  }, []);

  const settle = useCallback(
    (detail: ResumeDetail) => {
      const findings = detail.content.findings ?? [];
      setResume(detail);
      setPhase('done');
      setMessage(
        findings.length === 0
          ? 'Done. Nothing outside the profile.'
          : `Done, but ${findings.length} ${findings.length === 1 ? 'claim does' : 'claims do'} not line up with the profile.`,
      );
      onFinished?.();
    },
    [onFinished],
  );

  const generate = useCallback(
    async (payload: GenerationRequest) => {
      setPhase('working');
      setError(null);
      setMessage('Reading the posting and choosing what goes in…');

      try {
        const accepted = await api.generate(payload);

        // Synchronous mode settles inside the request; background mode reports
        // later. Both end at the same place.
        if (accepted.status === 'running') await follow(accepted.id);
        if (!alive.current) return;

        settle(await api.resume(accepted.id));
      } catch (failure) {
        if (!alive.current) return;
        setPhase('error');
        setError(failure instanceof Error ? failure.message : 'Something went wrong.');
      }
    },
    [follow, settle],
  );

  const open = useCallback(
    async (id: number) => {
      try {
        const detail = await api.resume(id);

        if (detail.status !== 'ready') {
          setPhase('error');
          setError(detail.error ?? 'This resume never finished.');
          return;
        }

        setResume(detail);
        setPhase('done');
        setMessage('');
      } catch (failure) {
        setPhase('error');
        setError(failure instanceof Error ? failure.message : 'Could not open it.');
      }
    },
    [],
  );

  const reset = useCallback(() => {
    setPhase('idle');
    setMessage('');
    setError(null);
    setResume(null);
  }, []);

  return { phase, message, resume, error, generate, open, reset };
}
