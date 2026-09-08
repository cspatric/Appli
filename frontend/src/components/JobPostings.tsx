/**
 * The postings a resume has already been built for.
 *
 * Listed by the posting rather than by the resume, because that is what a person
 * recognises months later: the advert is the thing that explains why a resume
 * says what it says.
 */
import type { ResumeSummary } from '../api/client';

interface Props {
  resumes: ResumeSummary[];
  onOpen: (id: number) => void;
}

const STATUS_LABEL: Record<string, string> = {
  ready: 'pronto',
  running: 'gerando',
  failed: 'falhou',
};

export function JobPostings({ resumes, onOpen }: Props) {
  if (resumes.length === 0) {
    return (
      <section className="card">
        <p className="empty">
          Nenhuma vaga ainda. Cole um anúncio em <strong>Gerar currículo</strong> e ele aparece aqui.
        </p>
      </section>
    );
  }

  return (
    <div className="grid">
      <section className="card">
        <div className="stat-row">
          <div className="stat">
            <b>{resumes.length}</b>
            <span>vagas</span>
          </div>
          <div className="stat">
            <b>{resumes.filter((resume) => resume.status === 'ready').length}</b>
            <span>com PDF pronto</span>
          </div>
          <div className="stat">
            <b>{resumes.filter((resume) => resume.findings > 0).length}</b>
            <span>com algo a conferir</span>
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-head">
          <h2>Histórico</h2>
          <span className="faint">Da mais recente para a mais antiga</span>
        </div>
        <ul className="rows">
          {resumes.map((resume) => (
            <li key={resume.id}>
              <button type="button" onClick={() => onOpen(resume.id)}>
                <span className="row-top">
                  <span className="row-title">{resume.title}</span>
                  <span className={`pill ${resume.status}`}>
                    {STATUS_LABEL[resume.status] ?? resume.status}
                  </span>
                </span>
                <span className="faint">
                  {resume.language} · {resume.created_at}
                  {resume.findings > 0 && ` · ${resume.findings} a conferir`}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
