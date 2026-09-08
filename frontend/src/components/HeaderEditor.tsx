/** The contact details at the top of every resume. */
import type { Editor } from '../hooks/useProfileEditor';
import { SaveBar } from './SaveBar';

const FIELDS: { key: string; label: string; placeholder?: string }[] = [
  { key: 'name', label: 'Nome' },
  { key: 'title', label: 'Cargo', placeholder: 'Software Engineer | Generative AI' },
  { key: 'email', label: 'E-mail' },
  { key: 'phone', label: 'Telefone' },
  { key: 'website', label: 'Site', placeholder: 'www.exemplo.dev' },
  { key: 'linkedin', label: 'LinkedIn', placeholder: 'linkedin.com/in/voce' },
  { key: 'github', label: 'GitHub', placeholder: 'github.com/voce' },
];

export function HeaderEditor({ editor }: { editor: Editor<Record<string, string>> }) {
  const { draft, set } = editor;

  return (
    <section className="card">
      <div className="card-head">
        <h2>Minhas informações</h2>
        <span className="faint">Aparecem no topo de todo currículo</span>
      </div>

      <div className="field-grid">
        {FIELDS.map((field) => (
          <label key={field.key}>
            {field.label}
            <input
              type="text"
              value={draft[field.key] ?? ''}
              placeholder={field.placeholder}
              onChange={(event) => set({ ...draft, [field.key]: event.target.value })}
            />
          </label>
        ))}
      </div>

      <SaveBar editor={editor} />
    </section>
  );
}
