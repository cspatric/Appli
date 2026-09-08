/**
 * The bar above everything, and the credit count in it.
 *
 * The balance lives here rather than only on the plans page because the moment
 * it matters is the moment somebody is about to spend one — and that moment
 * happens on a different screen.
 */
import type { SectionDefinition } from '../sections';
import { CoinIcon } from './icons';

interface Props {
  section: SectionDefinition;
  credits: number | null;
  onBuy: () => void;
  signedInAs: string | null;
}

export function TopBar({ section, credits, onBuy, signedInAs }: Props) {
  return (
    <header className="topbar">
      <span className="topbar-title">{section.title}</span>

      <div className="topbar-right">
        {credits !== null && (
          <button
            type="button"
            className={`topbar-credits${credits === 0 ? ' empty' : ''}`}
            onClick={onBuy}
            aria-label={`${credits} créditos. Comprar mais.`}
          >
            <CoinIcon />
            <b>{credits}</b>
            <span>{credits === 1 ? 'crédito' : 'créditos'}</span>
          </button>
        )}
        {signedInAs && <span className="faint">{signedInAs}</span>}
        <a className="button ghost small" href="/docs" target="_blank" rel="noopener noreferrer">
          API
        </a>
      </div>
    </header>
  );
}
