/**
 * The balance, the catalogue, and buying.
 *
 * Held here rather than in the page because three separate places care: the
 * sidebar shows what is left, the generate form has to stop before spending what
 * is not there, and the plans page sells more.
 */
import { useCallback, useEffect, useState } from 'react';

import { api, type CreditBalance, type Plan } from '../api/client';

export interface Credits {
  enabled: boolean;
  balance: number | null;
  perResume: number;
  history: NonNullable<CreditBalance['history']>;
  plans: Plan[];
  buying: string | null;
  message: string | null;
  refresh: () => void;
  buy: (plan: string) => Promise<void>;
}

export function useCredits(signedIn: boolean): Credits {
  const [account, setAccount] = useState<CreditBalance | null>(null);
  const [plans, setPlans] = useState<Plan[]>([]);
  const [buying, setBuying] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const refresh = useCallback(() => {
    if (!signedIn) return;

    void api.credits().then(setAccount).catch(() => undefined);
  }, [signedIn]);

  useEffect(refresh, [refresh]);

  useEffect(() => {
    // The catalogue is public: somebody deciding whether to sign up has to be
    // able to see the price first.
    void api.plans().then((body) => setPlans(body.plans)).catch(() => undefined);
  }, []);

  const buy = useCallback(
    async (plan: string) => {
      setBuying(plan);
      setMessage(null);

      try {
        const result = await api.buy(plan);

        if (result.checkout_url) {
          // A hosted checkout: leave, pay, and come back. The credits arrive
          // when the provider confirms, not when the tab closes.
          window.location.assign(result.checkout_url);

          return;
        }

        setMessage(result.message || `Créditos liberados: ${result.credits}.`);
        refresh();
      } catch (failure) {
        setMessage(failure instanceof Error ? failure.message : 'Não consegui concluir a compra.');
      } finally {
        setBuying(null);
      }
    },
    [refresh],
  );

  return {
    enabled: account?.enabled ?? false,
    balance: account?.balance ?? null,
    perResume: account?.credits_per_resume ?? 1,
    history: account?.history ?? [],
    plans,
    buying,
    message,
    refresh,
    buy,
  };
}
