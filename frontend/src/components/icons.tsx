/**
 * The handful of icons this interface needs, drawn inline.
 *
 * No icon library: the CSP forbids external scripts and a dependency graph for
 * six shapes is a poor trade. They inherit `currentColor`, so a nav item that
 * changes colour changes its icon with it.
 */
const base = {
  width: 17,
  height: 17,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
};

export function PersonIcon() {
  return (
    <svg {...base} aria-hidden="true">
      <circle cx="12" cy="8" r="3.6" />
      <path d="M4.8 20a7.2 7.2 0 0 1 14.4 0" />
    </svg>
  );
}

export function SparkIcon() {
  return (
    <svg {...base} aria-hidden="true">
      <path d="M12 3.2 13.9 9l5.8 1.9-5.8 1.9L12 18.6 10.1 12.8 4.3 10.9 10.1 9z" />
    </svg>
  );
}

export function BriefcaseIcon() {
  return (
    <svg {...base} aria-hidden="true">
      <rect x="3.2" y="7.4" width="17.6" height="12.4" rx="2.4" />
      <path d="M8.8 7.4V5.8a1.8 1.8 0 0 1 1.8-1.8h2.8a1.8 1.8 0 0 1 1.8 1.8v1.6" />
    </svg>
  );
}

export function DocumentIcon() {
  return (
    <svg {...base} aria-hidden="true">
      <path d="M13.4 3.4H7a2 2 0 0 0-2 2v13.2a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9z" />
      <path d="M13.4 3.4V9H19" />
    </svg>
  );
}

export function LogoIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M6 4.5h8.5L19 9v10.5H6z"
        stroke="currentColor"
        strokeWidth="1.9"
        strokeLinejoin="round"
      />
      <path d="M9 12.5h7M9 16h5" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" />
    </svg>
  );
}

export function DownloadIcon() {
  return (
    <svg {...base} width="15" height="15" aria-hidden="true">
      <path d="M12 4.6v10.2M8.2 11.2 12 15l3.8-3.8" />
      <path d="M5 18.8h14" />
    </svg>
  );
}

export function CoinIcon() {
  return (
    <svg {...base} aria-hidden="true">
      <circle cx="12" cy="12" r="8.2" />
      <path d="M14.4 9.4a2.8 2.8 0 0 0-2.4-1.2c-1.4 0-2.4.8-2.4 1.9 0 2.4 5 1.2 5 3.7 0 1.1-1.1 2-2.6 2a2.9 2.9 0 0 1-2.5-1.3" />
      <path d="M12 6.6v10.8" />
    </svg>
  );
}
