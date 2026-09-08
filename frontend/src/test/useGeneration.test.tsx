/** The waiting: polling, settling, and stopping when the component goes away. */
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../api/client';
import { POLL_INTERVAL_MS, useGeneration } from '../hooks/useGeneration';
import { resume } from './factories';

const payload = { job_posting: 'x'.repeat(60), language: 'en' as const, notes: null };

describe('useGeneration', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('settles immediately when the server generated synchronously', async () => {
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());
    const state = vi.spyOn(api, 'state');

    const { result } = renderHook(() => useGeneration());
    await act(() => result.current.generate(payload));

    expect(result.current.phase).toBe('done');
    expect(state).not.toHaveBeenCalled();
  });

  it('polls while the work is running and stops when it is ready', async () => {
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'running', error: null });
    const state = vi
      .spyOn(api, 'state')
      .mockResolvedValueOnce({ id: 1, status: 'running', title: 'T', error: null, latex: null, content: null })
      .mockResolvedValue({ id: 1, status: 'ready', title: 'T', error: null, latex: '%', content: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());

    const { result } = renderHook(() => useGeneration());

    // The call itself starts inside act: it sets state before the first await,
    // and React counts that as an update the test caused.
    await act(async () => {
      const running = result.current.generate(payload);
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3);
      await running;
    });

    expect(state).toHaveBeenCalledTimes(2);
    expect(result.current.phase).toBe('done');
  });

  it('reports a failed generation with the reason the server gave', async () => {
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'running', error: null });
    vi.spyOn(api, 'state').mockResolvedValue({
      id: 1, status: 'failed', title: 'T', error: 'No model answered.', latex: null, content: null,
    });

    const { result } = renderHook(() => useGeneration());

    await act(async () => {
      const running = result.current.generate(payload);
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
      await running;
    });

    expect(result.current.phase).toBe('error');
    expect(result.current.error).toBe('No model answered.');
  });

  it('stops polling once the component is gone', async () => {
    // Otherwise a page navigated away from keeps hitting the endpoint every
    // couple of seconds, forever.
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'running', error: null });
    const state = vi.spyOn(api, 'state').mockResolvedValue({
      id: 1, status: 'running', title: 'T', error: null, latex: null, content: null,
    });

    const { result, unmount } = renderHook(() => useGeneration());

    await act(async () => {
      void result.current.generate(payload);
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    });
    const callsBefore = state.mock.calls.length;

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    });

    expect(state.mock.calls.length).toBe(callsBefore);
  });

  it('says plainly when nothing is out of the profile', async () => {
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());

    const { result } = renderHook(() => useGeneration());
    await act(() => result.current.generate(payload));

    expect(result.current.message).toBe('Done. Nothing outside the profile.');
  });

  it('counts what does not line up, and says how many', async () => {
    const flagged = resume();
    flagged.content.findings = [
      { field: 'skills[0].technologies', value: 'Kubernetes', reason: 'not in the profile.' },
    ];
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(flagged);

    const { result } = renderHook(() => useGeneration());
    await act(() => result.current.generate(payload));

    expect(result.current.message).toContain('1 claim does not line up');
  });

  it('refuses to open a resume that never finished', async () => {
    vi.spyOn(api, 'resume').mockResolvedValue(
      resume({ status: 'failed', error: 'The generation was interrupted.' }),
    );

    const { result } = renderHook(() => useGeneration());
    await act(() => result.current.open(3));

    expect(result.current.phase).toBe('error');
    expect(result.current.error).toContain('interrupted');
  });

  it('tells the page to refresh its history when one finishes', async () => {
    const onFinished = vi.fn();
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());

    const { result } = renderHook(() => useGeneration(onFinished));
    await act(() => result.current.generate(payload));

    await waitFor(() => expect(onFinished).toHaveBeenCalledOnce());
  });
});
