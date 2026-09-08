/** The fixed navigation, and who is signed in. */
import type { Section } from '../sections';
import { SECTIONS } from '../sections';
import { LogoIcon } from './icons';

interface Props {
  current: Section;
  onNavigate: (section: Section) => void;
  ownerName: string;
  ownerRole: string;
  signedInAs: string | null;
  onSignOut: () => void;
}

export function Sidebar({
  current,
  onNavigate,
  ownerName,
  ownerRole,
  signedInAs,
  onSignOut,
}: Props) {
  const initials = ownerName
    .split(' ')
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0])
    .join('')
    .toUpperCase();

  return (
    <aside className="sidebar">
      <div className="brand">
        <span className="brand-mark">
          <LogoIcon />
        </span>
        <span className="brand-name">Currículo</span>
      </div>

      <nav className="nav" aria-label="Seções">
        {SECTIONS.map(({ id, label, Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => onNavigate(id)}
            aria-current={current === id ? 'page' : undefined}
          >
            <Icon />
            {label}
          </button>
        ))}
      </nav>

      <div className="sidebar-foot">
        <div className="owner-card">
          <span className="avatar">{initials || '·'}</span>
          <div style={{ minWidth: 0 }}>
            <div className="owner-name">{ownerName}</div>
            <div className="faint">{ownerRole}</div>
          </div>
        </div>
        {signedInAs && (
          <button type="button" className="ghost small" onClick={onSignOut}>
            Sair
          </button>
        )}
      </div>
    </aside>
  );
}
