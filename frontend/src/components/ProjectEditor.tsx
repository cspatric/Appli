/** Projects: the only records that carry a link and a list of technologies. */
import type { ProfileProject } from '../api/client';
import type { Editor } from '../hooks/useProfileEditor';
import { SaveBar } from './SaveBar';

const BLANK: ProfileProject = {
  id: null,
  title: '',
  description: '',
  technologies: [],
  date: '',
  link: '',
};

export function ProjectEditor({ editor }: { editor: Editor<ProfileProject[]> }) {
  const { draft, set } = editor;

  const update = (index: number, patch: Partial<ProfileProject>) =>
    set(draft.map((project, position) => (position === index ? { ...project, ...patch } : project)));

  return (
    <section className="card">
      <div className="card-head">
        <h2>Meus projetos</h2>
        <button type="button" className="ghost small" onClick={() => set([...draft, { ...BLANK }])}>
          Adicionar projeto
        </button>
      </div>

      {draft.length === 0 && <p className="empty">Nenhum projeto ainda.</p>}

      <div className="editor-list">
        {draft.map((project, index) => (
          <fieldset className="editor-row" key={project.id ?? `new-${index}`}>
            <legend className="faint">
              {project.title || 'Novo projeto'}
              <span className="row-tools">
                <button
                  type="button"
                  className="icon danger"
                  onClick={() => set(draft.filter((_, position) => position !== index))}
                  aria-label={`Remover ${project.title || 'projeto'}`}
                >
                  ×
                </button>
              </span>
            </legend>

            <div className="field-grid">
              <label>
                Nome
                <input
                  type="text"
                  value={project.title}
                  onChange={(event) => update(index, { title: event.target.value })}
                />
              </label>
              <label>
                Data
                <input
                  type="text"
                  value={project.date}
                  placeholder="Jun 2025"
                  onChange={(event) => update(index, { date: event.target.value })}
                />
              </label>
              <label className="wide">
                Link
                <input
                  type="text"
                  value={project.link}
                  placeholder="https://github.com/voce/projeto"
                  onChange={(event) => update(index, { link: event.target.value })}
                />
              </label>
              <label className="wide">
                Tecnologias <span className="faint">(separadas por vírgula)</span>
                <input
                  type="text"
                  value={(project.technologies ?? []).join(', ')}
                  onChange={(event) =>
                    update(index, {
                      technologies: event.target.value
                        .split(',')
                        .map((item) => item.trim())
                        .filter(Boolean),
                    })
                  }
                />
              </label>
            </div>

            <label className="wide">
              Descrição
              <textarea
                rows={3}
                value={project.description}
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
