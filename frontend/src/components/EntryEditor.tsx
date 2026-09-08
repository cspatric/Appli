/**
 * The editable list behind experience, education, courses and certificates.
 *
 * One component for the four because they are the same record with different
 * words on it — a title, an organisation, a period, a description — and four
 * copies of this form would be four places to fix the next thing.
 */
import type { ProfileEntry } from '../api/client';
import type { Editor } from '../hooks/useProfileEditor';
import { SaveBar } from './SaveBar';

export interface EntryLabels {
  title: string;
  organization: string;
  add: string;
  empty: string;
}

interface Props {
  labels: EntryLabels;
  editor: Editor<ProfileEntry[]>;
}

const BLANK: ProfileEntry = {
  id: null,
  title: '',
  organization: '',
  period: '',
  description: '',
  tags: [],
};

export function EntryEditor({ labels, editor }: Props) {
  const { draft, set } = editor;

  const update = (index: number, patch: Partial<ProfileEntry>) =>
    set(draft.map((entry, position) => (position === index ? { ...entry, ...patch } : entry)));

  const remove = (index: number) => set(draft.filter((_, position) => position !== index));

  const move = (index: number, by: number) => {
    const next = [...draft];
    const target = index + by;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target]!, next[index]!];
    set(next);
  };

  return (
    <section className="card">
      <div className="card-head">
        <h2>{labels.title}</h2>
        <button type="button" className="ghost small" onClick={() => set([...draft, { ...BLANK }])}>
          {labels.add}
        </button>
      </div>

      {draft.length === 0 && <p className="empty">{labels.empty}</p>}

      <div className="editor-list">
        {draft.map((entry, index) => (
          <fieldset className="editor-row" key={entry.id ?? `new-${index}`}>
            <legend className="faint">
              {entry.title || labels.add}
              <span className="row-tools">
                <button type="button" className="icon" onClick={() => move(index, -1)} aria-label="Subir">
                  ↑
                </button>
                <button type="button" className="icon" onClick={() => move(index, 1)} aria-label="Descer">
                  ↓
                </button>
                <button
                  type="button"
                  className="icon danger"
                  onClick={() => remove(index)}
                  aria-label={`Remover ${entry.title || 'registro'}`}
                >
                  ×
                </button>
              </span>
            </legend>

            <div className="field-grid">
              <label>
                Título
                <input
                  type="text"
                  value={entry.title}
                  onChange={(event) => update(index, { title: event.target.value })}
                />
              </label>
              <label>
                {labels.organization}
                <input
                  type="text"
                  value={entry.organization}
                  onChange={(event) => update(index, { organization: event.target.value })}
                />
              </label>
              <label>
                Período
                <input
                  type="text"
                  value={entry.period}
                  placeholder="mar 2025 – atual"
                  onChange={(event) => update(index, { period: event.target.value })}
                />
              </label>
              <label>
                Tecnologias <span className="faint">(separadas por vírgula)</span>
                <input
                  type="text"
                  value={(entry.tags ?? []).join(', ')}
                  onChange={(event) =>
                    update(index, {
                      tags: event.target.value.split(',').map((tag) => tag.trim()).filter(Boolean),
                    })
                  }
                />
              </label>
            </div>

            <label className="wide">
              Descrição
              <textarea
                rows={3}
                value={entry.description}
                onChange={(event) => update(index, { description: event.target.value })}
              />
            </label>
          </fieldset>
        ))}
      </div>

      <SaveBar editor={editor} />
    </section>
  );
}
