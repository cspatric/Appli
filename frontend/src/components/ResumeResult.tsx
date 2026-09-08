/**
 * The finished resume: what the model chose, and the PDF itself.
 *
 * The PDF is shown in place rather than behind a link. Reading it is the point
 * of the whole application, and a resume you have to open in another tab to
 * judge is a resume you judge less often.
 */
import { useState } from 'react';

import { api, type ResumeDetail } from '../api/client';
import { DownloadIcon } from './icons';

function Block({ heading, aside, lines }: { heading: string; aside?: string; lines: string[] }) {
  return (
    <div className="entry">
      <div className="entry-head">
        <span className="entry-title">{heading}</span>
        {aside && <span className="entry-period">{aside}</span>}
      </div>
      {lines.length > 0 && (
        <ul style={{ margin: '8px 0 0', paddingLeft: 18, color: 'var(--ink-soft)', fontSize: 13 }}>
          {lines.filter(Boolean).map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ResumeResult({ resume }: { resume: ResumeDetail }) {
  const [copied, setCopied] = useState(false);
  const { content } = resume;
  const findings = content.findings ?? [];

  const copyLatex = async () => {
    await navigator.clipboard.writeText(resume.latex);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="grid side">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>{content.title || 'Currículo'}</h2>
            <p className="faint">
              {content.provider ? `montado por ${content.provider}` : 'pronto'}
            </p>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <a className="button ghost small" href={api.pdfUrl(resume.id)} download>
              <DownloadIcon />
              Baixar
            </a>
            <button type="button" className="ghost small" onClick={copyLatex}>
              {copied ? 'Copiado' : 'Copiar .tex'}
            </button>
          </div>
        </div>

        <div className="viewer">
          {/* Same origin, so the frame is allowed and the session cookie goes
              with it. `#view=FitH` opens fitted to the width instead of at
              whatever zoom the browser remembers. */}
          <iframe src={`${api.pdfUrl(resume.id)}#view=FitH`} title={`PDF de ${content.title}`} />
        </div>
      </section>

      <div className="grid">
        {findings.length > 0 && (
          <section className="card">
            <h2>Confira antes de enviar</h2>
            <p className="faint" style={{ margin: '4px 0 12px' }}>
              O que o perfil não sustenta. Não bloqueia o PDF — a decisão é sua.
            </p>
            <ul className="findings">
              {findings.map((finding) => (
                <li key={`${finding.field}:${finding.value}`}>
                  <code>{finding.value || '(vazio)'}</code> {finding.reason}
                  <div className="faint" style={{ marginTop: 3 }}>
                    em {finding.field}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}

        <section className="card">
          <h2>Por que estas escolhas</h2>
          <p className="muted" style={{ marginTop: 8, fontSize: 13 }}>
            {content.rationale}
          </p>
        </section>

        <section className="card">
          <h2>O que entrou</h2>
          <div style={{ marginTop: 8 }}>
            {content.summary && <Block heading="Resumo" lines={[content.summary]} />}
            {(content.skills ?? []).map((group) => (
              <Block
                key={String(group.label)}
                heading={String(group.label)}
                lines={[String(group.technologies)]}
              />
            ))}
            {(content.experience ?? []).map((entry) => (
              <Block
                key={String(entry.role)}
                heading={String(entry.role)}
                aside={String(entry.period)}
                lines={(entry.bullets ?? []) as string[]}
              />
            ))}
            {(content.projects ?? []).map((entry) => (
              <Block
                key={String(entry.name)}
                heading={String(entry.name)}
                aside={String(entry.period)}
                lines={(entry.bullets ?? []) as string[]}
              />
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
