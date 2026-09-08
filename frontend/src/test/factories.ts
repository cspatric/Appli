/**
 * Sample payloads, shaped by the generated types.
 *
 * They are typed as the API's own responses, so a field the server renames stops
 * compiling here — the fixtures cannot drift away from the contract the way
 * hand-written JSON blobs do.
 */
import type {
  CreditBalance,
  PlanList,
  ProfileOverview,
  ResumeDetail,
  SessionResponse,
} from '../api/client';

export const session = (overrides: Partial<SessionResponse> = {}): SessionResponse => ({
  enabled: false,
  authenticated: false,
  email: null,
  name: null,
  ...overrides,
});

export const profile = (overrides: Partial<ProfileOverview> = {}): ProfileOverview => ({
  header: {
    name: 'Test Person',
    title: 'Software Engineer',
    website: 'www.example.dev',
    github: 'github.com/test',
    email: 'test@example.com',
  },
  skills: { Backend: 'Python (FastAPI), PHP (Laravel)' },
  experience: [
    {
      id: 1,
      title: 'Back-End Engineer',
      organization: 'Acme',
      period: 'Mar 2025 – Present',
      description: 'Built services in Python.',
      tags: ['Python'],
    },
  ],
  education: [],
  courses: [],
  certificates: [],
  projects: [
    {
      id: 1,
      title: 'Orbit',
      description: 'Multi-tenant scheduling.',
      technologies: ['Python'],
      date: 'Jun 2025',
      link: 'https://github.com/test/orbit',
    },
  ],
  compiler_available: true,
  ...overrides,
});

export const resume = (overrides: Partial<ResumeDetail> = {}): ResumeDetail => ({
  id: 1,
  status: 'ready',
  title: 'Backend Engineer | Python',
  language: 'en',
  job_posting: 'x'.repeat(60),
  notes: null,
  latex: '\\documentclass{article}',
  error: null,
  content: {
    title: 'Backend Engineer | Python',
    summary: 'A summary.',
    skills: [{ label: 'Backend', technologies: 'Python (FastAPI)' }],
    experience: [{ role: 'Acme | Engineer', period: 'Mar 2025', bullets: ['Built it.'] }],
    projects: [],
    education: [],
    certificates: [],
    rationale: 'Prioritised Python.',
    provider: 'claude',
    findings: [],
  },
  ...overrides,
});

export const plans = (): PlanList => ({
  credits_per_resume: 1,
  currency: 'BRL',
  plans: [
    { code: 'free', name: 'Teste', credits: 3, price_cents: 0, price_per_resume_cents: 0,
      blurb: 'Três currículos.', recurring: false, highlighted: false },
    { code: 'search', name: 'Busca ativa', credits: 50, price_cents: 5990,
      price_per_resume_cents: 119.8, blurb: 'Uma busca inteira.', recurring: false, highlighted: true },
  ],
});

export const credits = (overrides: Partial<CreditBalance> = {}): CreditBalance => ({
  enabled: true,
  balance: 3,
  credits_per_resume: 1,
  history: [
    { id: 1, amount: 3, reason: 'welcome', note: 'Créditos de boas-vindas',
      resume_id: null, created_at: '2026-09-07T10:00:00+00:00' },
  ],
  ...overrides,
});
