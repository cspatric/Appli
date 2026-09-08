/**
 * The shell: a sidebar, four sections, and whatever the current one draws.
 *
 * Routing is the URL hash rather than a router library. There are four
 * destinations, no parameters and no nesting; a hash gives back the two things
 * that actually matter — a link somebody can send, and a back button that works.
 */
import { useCallback, useEffect, useState } from 'react';

import { ApiError, api, type Plan, type ProfileOverview, type ResumeSummary } from './api/client';
import { AboutMe } from './components/AboutMe';
import { JobPostingForm } from './components/JobPostingForm';
import { JobPostings } from './components/JobPostings';
import { Plans } from './components/Plans';
import { ResumeResult } from './components/ResumeResult';
import { Sidebar } from './components/Sidebar';
import { TopBar } from './components/TopBar';
import { SignInGate } from './components/SignInGate';
import { Skills } from './components/Skills';
import { useCheckout } from './hooks/useCheckout';
import { useCredits } from './hooks/useCredits';
import { useGeneration } from './hooks/useGeneration';
import { useSession } from './hooks/useSession';
import { SECTIONS, type Section, sectionFromHash } from './sections';

export function App() {
  const session = useSession();
  const [section, setSection] = useState<Section>(() => sectionFromHash(window.location.hash));
  const [profile, setProfile] = useState<ProfileOverview | null>(null);
  const [history, setHistory] = useState<ResumeSummary[]>([]);

  // The hash is the source of truth, so the back button and a pasted link both
  // land where they should.
  useEffect(() => {
    const follow = () => setSection(sectionFromHash(window.location.hash));
    window.addEventListener('hashchange', follow);

    return () => window.removeEventListener('hashchange', follow);
  }, []);

  const navigate = useCallback((next: Section) => {
    window.location.hash = `#/${next}`;
    setSection(next);
  }, []);

  const reloadProfile = useCallback(() => {
    // Re-read after a save: the server assigns ids to new records, and a draft
    // that keeps its `null` would create a duplicate on the next save instead of
    // updating what it just wrote.
    void api
      .profile('pt')
      .then(setProfile)
      .catch(() => undefined);
  }, []);

  const refreshHistory = useCallback(() => {
    void api
      .history()
      .then((listing) => setHistory(listing.resumes))
      .catch(() => undefined);
  }, []);

  const signedInNow = !session.enabled || session.authenticated;
  const credits = useCredits(signedInNow);

  // A finished generation spent a credit, or a failed one gave it back. Either
  // way the number in the sidebar is stale until this runs.
  const afterGeneration = useCallback(() => {
    refreshHistory();
    credits.refresh();
  }, [refreshHistory, credits]);

  const generation = useGeneration(afterGeneration);
  const [chosenPlan, setChosenPlan] = useState<Plan | null>(null);
  const checkout = useCheckout(credits.refresh);
  const { open } = generation;
  const signedIn = signedInNow;

  useEffect(() => {
    if (!signedIn) return;

    void api
      .profile('pt')
      .then(setProfile)
      .catch((failure: unknown) => {
        if (!(failure instanceof ApiError && failure.isUnauthenticated)) setProfile(null);
      });
    refreshHistory();
  }, [signedIn, refreshHistory]);

  const openResume = useCallback(
    (id: number) => {
      void open(id);
      navigate('gerar');
    },
    [open, navigate],
  );

  if (session.loading) return <p className="loading">Carregando…</p>;
  if (!signedIn) return <SignInGate providers={session.providers} />;

  const definition = SECTIONS.find((entry) => entry.id === section) ?? SECTIONS[0]!;
  const findings = generation.resume?.content.findings ?? [];
  const statusTone =
    generation.phase === 'error' ? 'danger' : findings.length > 0 ? 'working' : 'ready';

  return (
    <div className="shell">
      <Sidebar
        current={section}
        onNavigate={navigate}
        ownerName={profile?.header.name ?? 'Perfil'}
        ownerRole={profile?.header.title ?? ''}
        signedInAs={session.authenticated ? session.email : null}
        onSignOut={() => void session.signOut()}
      />

      <div className="main-column">
        <TopBar
          section={definition}
          credits={credits.enabled ? (credits.balance ?? 0) : null}
          onBuy={() => navigate('planos')}
          signedInAs={session.authenticated ? session.email : null}
        />

        <main className="main">
          <header className="page-head">
            <div>
              <h1>{definition.title}</h1>
              <p className="muted">{definition.blurb}</p>
            </div>
          </header>

        {profile && !profile.compiler_available && (
          <p className="notice">
            Não há LaTeX no servidor. O conteúdo é escolhido e o <code>.tex</code> guardado, mas o
            PDF não sai.
          </p>
        )}

        {section === 'sobre-mim' && profile && (
          <AboutMe profile={profile} language="pt" onSaved={reloadProfile} />
        )}
        {section === 'habilidades' && profile && <Skills profile={profile} />}
        {section === 'vagas' && <JobPostings resumes={history} onOpen={openResume} />}
        {section === 'planos' && (
          <Plans
            credits={credits}
            flow={checkout}
            chosen={chosenPlan}
            onChoose={setChosenPlan}
            buyerName={session.name ?? profile?.header.name ?? ''}
            buyerEmail={session.email ?? ''}
          />
        )}

        {section === 'gerar' && (
          <div className="grid">
            {credits.enabled && credits.balance === 0 && (
              <p className="status danger">
                Sem créditos. <button type="button" className="link" onClick={() => navigate('planos')}>
                  Escolha um plano
                </button>{' '}
                para continuar gerando.
              </p>
            )}

            <JobPostingForm
              busy={generation.phase === 'working'}
              initial={
                generation.resume
                  ? {
                      job_posting: generation.resume.job_posting,
                      language: generation.resume.language,
                      notes: generation.resume.notes,
                    }
                  : undefined
              }
              onSubmit={(payload) => void generation.generate(payload)}
            />

            {(generation.message || generation.error) && (
              <p className={`status ${statusTone}`} role="status">
                {generation.error ?? generation.message}
              </p>
            )}

            {generation.resume && generation.phase === 'done' ? (
              <ResumeResult resume={generation.resume} />
            ) : (
              generation.phase !== 'working' && (
                <section className="card">
                  <div className="viewer">
                    <div className="viewer-empty">
                      O PDF aparece aqui, nesta página, assim que o currículo ficar pronto.
                    </div>
                  </div>
                </section>
              )
            )}
          </div>
        )}
        </main>
      </div>
    </div>
  );
}
