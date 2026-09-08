/**
 * The catalogue, the balance and the extract.
 *
 * Prices are per plan and per resume, because the second number is the one
 * people actually compare and working it out in their head is friction nobody
 * needs at the moment they are deciding to pay.
 */
import type { CreditEntry, Plan } from '../api/client';
import type { CheckoutFlow } from '../hooks/useCheckout';
import type { Credits } from '../hooks/useCredits';
import { Checkout } from './Checkout';

const REASONS: Record<string, string> = {
  welcome: 'Boas-vindas',
  purchase: 'Compra',
  generation: 'Currículo gerado',
  refund: 'Estorno',
  adjustment: 'Ajuste',
};

function money(cents: number): string {
  return (cents / 100).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
}

function PlanCard({ plan, onChoose }: { plan: Plan; onChoose: (plan: Plan) => void }) {
  const free = plan.price_cents === 0;

  return (
    <section className={`card plan${plan.highlighted ? ' plan-featured' : ''}`}>
      {plan.highlighted && <span className="plan-flag">Mais escolhido</span>}
      <h2>{plan.name}</h2>
      <p className="plan-price">
        {free ? 'Grátis' : money(plan.price_cents)}
        {plan.recurring && <span className="faint"> /mês</span>}
      </p>
      <p className="plan-unit">
        {plan.credits} currículos
        {!free && ` · ${money(plan.price_per_resume_cents)} cada`}
      </p>
      <p className="muted plan-blurb">{plan.blurb}</p>
      <button
        type="button"
        className={plan.highlighted ? 'primary' : 'ghost'}
        disabled={free}
        onClick={() => onChoose(plan)}
      >
        {free ? 'Já incluso' : plan.recurring ? 'Assinar' : 'Comprar'}
      </button>
    </section>
  );
}

function Entry({ entry }: { entry: CreditEntry }) {
  return (
    <li>
      <span className="row-top">
        <span className="row-title">{REASONS[entry.reason] ?? entry.reason}</span>
        <span className={`pill ${entry.amount > 0 ? 'ready' : 'running'}`}>
          {entry.amount > 0 ? `+${entry.amount}` : entry.amount}
        </span>
      </span>
      <span className="faint">
        {entry.created_at.replace('T', ' ').slice(0, 16)}
        {entry.note && ` · ${entry.note}`}
      </span>
    </li>
  );
}

interface Props {
  credits: Credits;
  flow: CheckoutFlow;
  chosen: Plan | null;
  onChoose: (plan: Plan | null) => void;
  buyerName: string;
  buyerEmail: string;
}

export function Plans({ credits, flow, chosen, onChoose, buyerName, buyerEmail }: Props) {
  if (chosen) {
    return (
      <Checkout
        plan={chosen}
        flow={flow}
        defaultName={buyerName}
        defaultEmail={buyerEmail}
        onClose={() => {
          flow.cancel();
          onChoose(null);
        }}
      />
    );
  }

  return (
    <div className="grid">
      {credits.enabled && (
        <section className="card">
          <div className="stat-row">
            <div className="stat">
              <b>{credits.balance ?? 0}</b>
              <span>créditos disponíveis</span>
            </div>
            <div className="stat">
              <b>{credits.perResume}</b>
              <span>crédito por currículo</span>
            </div>
          </div>
          <p className="faint" style={{ marginTop: 12 }}>
            Um currículo que falhar não é cobrado — o crédito volta sozinho.
          </p>
        </section>
      )}

      {credits.message && <p className="status ready">{credits.message}</p>}

      <div className="plan-grid">
        {credits.plans.map((plan) => (
          <PlanCard key={plan.code} plan={plan} onChoose={onChoose} />
        ))}
      </div>

      {credits.enabled && (
        <section className="card">
          <div className="card-head">
            <h2>Extrato</h2>
            <span className="faint">Tudo que entrou e saiu</span>
          </div>
          {credits.history.length === 0 ? (
            <p className="empty">Nada ainda.</p>
          ) : (
            <ul className="rows">
              {credits.history.map((entry) => (
                <Entry key={entry.id} entry={entry} />
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}
