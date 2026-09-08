/**
 * Paying for a plan.
 *
 * A Pix stays on the page: the charge comes back as an image and a string, and
 * this polls until the provider says the money arrived. A card leaves the page,
 * because taking a card number here would put the server in PCI scope to sell a
 * PDF.
 *
 * The polling stops on unmount. Without that, closing the checkout leaves a
 * timer asking about a purchase nobody is looking at, every four seconds,
 * forever.
 */
import { useCallback, useEffect, useRef, useState } from 'react';

import { api, type CheckoutRequest, type CheckoutResponse } from '../api/client';

export const POLL_INTERVAL_MS = 4000;

/** Fifteen minutes, which outlasts the Pix window the provider gives. */
export const MAX_POLLS = 225;

export type Stage = 'idle' | 'opening' | 'pix' | 'paid' | 'error';

export interface CheckoutFlow {
  stage: Stage;
  charge: CheckoutResponse | null;
  error: string | null;
  open: (body: Partial<CheckoutRequest>) => Promise<void>;
  cancel: () => void;
}

export function useCheckout(onPaid: () => void): CheckoutFlow {
  const [stage, setStage] = useState<Stage>('idle');
  const [charge, setCharge] = useState<CheckoutResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;

    return () => {
      alive.current = false;
    };
  }, []);

  const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

  const follow = useCallback(
    async (purchaseId: number) => {
      for (let attempt = 0; attempt < MAX_POLLS; attempt += 1) {
        await wait(POLL_INTERVAL_MS);
        if (!alive.current) return;

        const state = await api.checkoutStatus(purchaseId).catch(() => null);

        if (state?.status === 'paid') {
          setStage('paid');
          onPaid();

          return;
        }
      }
    },
    [onPaid],
  );

  const open = useCallback(
    async (body: Partial<CheckoutRequest>) => {
      setStage('opening');
      setError(null);

      try {
        const answer = await api.checkout(body);

        if (!alive.current) return;

        if (answer.status === 'redirect' && answer.checkout_url) {
          window.location.assign(answer.checkout_url);

          return;
        }

        if (answer.status === 'fulfilled') {
          setCharge(answer);
          setStage('paid');
          onPaid();

          return;
        }

        setCharge(answer);
        setStage('pix');
        void follow(answer.purchase_id);
      } catch (failure) {
        if (!alive.current) return;
        setStage('error');
        setError(failure instanceof Error ? failure.message : 'Não consegui abrir o pagamento.');
      }
    },
    [follow, onPaid],
  );

  const cancel = useCallback(() => {
    setStage('idle');
    setCharge(null);
    setError(null);
  }, []);

  return { stage, charge, error, open, cancel };
}
