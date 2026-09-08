/**
 * Everything the profile holds, and the forms that change it.
 *
 * Editing lives on the same page as reading rather than behind a separate
 * screen: this is the material every generated resume is checked against, and
 * the moment somebody notices it is out of date is the moment they are looking
 * at it.
 */
import { useCallback, useMemo } from 'react';

import type { ProfileEntry, ProfileOverview, ProfileProject, SkillFamily } from '../api/client';
import { useProfileEditor } from '../hooks/useProfileEditor';
import { EntryEditor, type EntryLabels } from './EntryEditor';
import { HeaderEditor } from './HeaderEditor';
import { ProjectEditor } from './ProjectEditor';
import { SkillEditor } from './SkillEditor';

const LABELS: Record<string, EntryLabels> = {
  experience: {
    title: 'Minhas experiências',
    organization: 'Empresa',
    add: 'Adicionar experiência',
    empty: 'Nenhuma experiência ainda.',
  },
  education: {
    title: 'Minhas formações',
    organization: 'Instituição',
    add: 'Adicionar formação',
    empty: 'Nenhuma formação ainda.',
  },
  courses: {
    title: 'Meus cursos',
    organization: 'Onde',
    add: 'Adicionar curso',
    empty: 'Nenhum curso ainda.',
  },
  certificates: {
    title: 'Meus certificados',
    organization: 'Emissor',
    add: 'Adicionar certificado',
    empty: 'Nenhum certificado ainda.',
  },
};

interface Props {
  profile: ProfileOverview;
  language: string;
  onSaved: () => void;
}

export function AboutMe({ profile, language, onSaved }: Props) {
  const refresh = useCallback(() => onSaved(), [onSaved]);

  const skillsAsList = useMemo<SkillFamily[]>(
    () => Object.entries(profile.skills).map(([label, technologies]) => ({ label, technologies })),
    [profile.skills],
  );

  const header = useProfileEditor<Record<string, string>>(
    'header', profile.header, (draft) => ({ header: draft }), refresh, language,
  );
  const skills = useProfileEditor<SkillFamily[]>(
    'skills', skillsAsList, (draft) => ({ skills: draft }), refresh, language,
  );
  const experience = useProfileEditor<ProfileEntry[]>(
    'experience', profile.experience ?? [], (draft) => ({ entries: draft }), refresh, language,
  );
  const education = useProfileEditor<ProfileEntry[]>(
    'education', profile.education ?? [], (draft) => ({ entries: draft }), refresh, language,
  );
  const courses = useProfileEditor<ProfileEntry[]>(
    'courses', profile.courses ?? [], (draft) => ({ entries: draft }), refresh, language,
  );
  const certificates = useProfileEditor<ProfileEntry[]>(
    'certificates', profile.certificates ?? [], (draft) => ({ entries: draft }), refresh, language,
  );
  const projects = useProfileEditor<ProfileProject[]>(
    'projects', profile.projects ?? [], (draft) => ({ projects: draft }), refresh, language,
  );

  const name = header.draft.name ?? '';
  const initials = name.split(' ').filter(Boolean).slice(0, 2).map((part) => part[0]).join('');

  return (
    <div className="grid">
      <section className="card hero">
        <span className="avatar">{initials.toUpperCase() || '·'}</span>
        <div style={{ minWidth: 0 }}>
          <h1>{name || 'Sem nome'}</h1>
          <p className="role">{header.draft.title}</p>
          <div className="hero-links">
            {header.draft.website && <span>{header.draft.website}</span>}
            {header.draft.linkedin && <span>{header.draft.linkedin}</span>}
            {header.draft.github && <span>{header.draft.github}</span>}
            {header.draft.email && <span>{header.draft.email}</span>}
          </div>
        </div>
      </section>

      <HeaderEditor editor={header} />
      <EntryEditor labels={LABELS.experience!} editor={experience} />
      <EntryEditor labels={LABELS.education!} editor={education} />
      <EntryEditor labels={LABELS.courses!} editor={courses} />
      <EntryEditor labels={LABELS.certificates!} editor={certificates} />
      <ProjectEditor editor={projects} />
      <SkillEditor editor={skills} />
    </div>
  );
}
