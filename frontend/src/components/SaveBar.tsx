/** Save, discard, and an honest word about what happened. */
import type { Editor } from '../hooks/useProfileEditor';

const MESSAGES: Record<string, string> = {
  saving: 'Salvando…',
  saved: 'Salvo.',
};

export function SaveBar<T>({ editor }: { editor: Editor<T> }) {
  const { dirty, state, error, save, reset } = editor;

  return (
    <div className="save-bar">
      <button
        type="button"
        className="primary small"
        onClick={() => void save()}
        disabled={!dirty || state === 'saving'}
      >
        {state === 'saving' ? 'Salvando…' : 'Salvar'}
      </button>
      {dirty && state !== 'saving' && (
        <button type="button" className="ghost small" onClick={reset}>
          Descartar
        </button>
      )}
      <span className={`faint ${state === 'error' ? 'save-error' : ''}`}>
        {error ?? MESSAGES[state] ?? (dirty ? 'Alterações não salvas.' : '')}
      </span>
    </div>
  );
}
