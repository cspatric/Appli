/** Paste the advert, pick a language, ask for the resume. */
import { useState } from 'react';

import type { GenerationRequest } from '../api/client';

const LANGUAGES = [
  { value: 'en', label: 'Inglês' },
  { value: 'pt', label: 'Português' },
  { value: 'es', label: 'Espanhol' },
] as const;

/** The server's own floor, mirrored so the button explains itself before a round trip. */
export const MIN_POSTING_LENGTH = 40;

interface Props {
  busy: boolean;
  initial?: Partial<GenerationRequest>;
  onSubmit: (payload: GenerationRequest) => void;
}

export function JobPostingForm({ busy, initial, onSubmit }: Props) {
  const [posting, setPosting] = useState(initial?.job_posting ?? '');
  const [language, setLanguage] = useState<GenerationRequest['language']>(initial?.language ?? 'en');
  const [notes, setNotes] = useState(initial?.notes ?? '');

  const short = posting.trim().length < MIN_POSTING_LENGTH;

  return (
    <form
      className="card"
      aria-label="Nova geração"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit({ job_posting: posting, language, notes: notes.trim() || null });
      }}
    >
      <label htmlFor="job-posting">Texto da vaga</label>
      <textarea
        id="job-posting"
        rows={16}
        value={posting}
        onChange={(event) => setPosting(event.target.value)}
        placeholder="Cole o anúncio inteiro aqui, com requisitos e responsabilidades."
      />

      <div className="pair">
        <div>
          <label htmlFor="language">Idioma do currículo</label>
          <select
            id="language"
            value={language}
            onChange={(event) => setLanguage(event.target.value as GenerationRequest['language'])}
          >
            {LANGUAGES.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor="notes">
            Pedido adicional <span className="faint">(opcional)</span>
          </label>
          <input
            id="notes"
            type="text"
            value={notes ?? ''}
            onChange={(event) => setNotes(event.target.value)}
            placeholder="ex.: dê ênfase à observabilidade"
          />
        </div>
      </div>

      <button type="submit" className="primary" disabled={busy || short} style={{ marginTop: 16 }}>
        {busy ? 'Montando…' : 'Gerar currículo'}
      </button>
      {short && posting.length > 0 && (
        <p className="faint" style={{ marginTop: 8 }}>
          O anúncio precisa de pelo menos {MIN_POSTING_LENGTH} caracteres.
        </p>
      )}
    </form>
  );
}
