/**
 * The skill families.
 *
 * Technologies stay one comma-separated string per family, which is how the
 * profile stores them and how the prompt reads them. Splitting them into rows
 * here would mean joining them back on every save for no gain a reader can see.
 */
import type { SkillFamily } from '../api/client';
import type { Editor } from '../hooks/useProfileEditor';
import { SaveBar } from './SaveBar';

export function SkillEditor({ editor }: { editor: Editor<SkillFamily[]> }) {
  const { draft, set } = editor;

  const update = (index: number, patch: Partial<SkillFamily>) =>
    set(draft.map((family, position) => (position === index ? { ...family, ...patch } : family)));

  return (
    <section className="card">
      <div className="card-head">
        <h2>Famílias de habilidade</h2>
        <button
          type="button"
          className="ghost small"
          onClick={() => set([...draft, { label: '', technologies: '' }])}
        >
          Adicionar família
        </button>
      </div>

      <p className="faint" style={{ marginBottom: 14 }}>
        O modelo escolhe daqui e não pode acrescentar nada que não esteja nesta lista.
      </p>

      <div className="editor-list">
        {draft.map((family, index) => (
          <fieldset className="editor-row" key={index}>
            <legend className="faint">
              {family.label || 'Nova família'}
              <span className="row-tools">
                <button
                  type="button"
                  className="icon danger"
                  onClick={() => set(draft.filter((_, position) => position !== index))}
                  aria-label={`Remover ${family.label || 'família'}`}
                >
                  ×
                </button>
              </span>
            </legend>

            <div className="field-grid">
              <label>
                Família
                <input
                  type="text"
                  value={family.label}
                  placeholder="Backend"
                  onChange={(event) => update(index, { label: event.target.value })}
                />
              </label>
              <label className="wide">
                Tecnologias <span className="faint">(separadas por vírgula)</span>
                <input
                  type="text"
                  value={family.technologies}
                  placeholder="Python (FastAPI), Go"
                  onChange={(event) => update(index, { technologies: event.target.value })}
                />
              </label>
            </div>
          </fieldset>
        ))}
      </div>

      <SaveBar editor={editor} />
    </section>
  );
}
