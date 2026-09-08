/** The application, as somebody using it would meet it. */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '../App';
import { ApiError, api } from '../api/client';
import { credits, plans, profile, resume, session } from './factories';

function withApi(overrides: Partial<Record<keyof typeof api, unknown>> = {}) {
  vi.spyOn(api, 'session').mockResolvedValue(session());
  vi.spyOn(api, 'providers').mockResolvedValue({ enabled: false, providers: [] });
  vi.spyOn(api, 'profile').mockResolvedValue(profile());
  vi.spyOn(api, 'history').mockResolvedValue({ count: 0, resumes: [] });
  vi.spyOn(api, 'plans').mockResolvedValue(plans());
  vi.spyOn(api, 'credits').mockResolvedValue(credits({ enabled: false, balance: null }));

  for (const [name, value] of Object.entries(overrides)) {
    vi.spyOn(api, name as keyof typeof api).mockImplementation(value as never);
  }
}

/** Move to a section the way a person does: by clicking the sidebar. */
async function goTo(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(await screen.findByRole('button', { name: label }));
}

beforeEach(() => {
  window.location.hash = '';
});

describe('the navigation', () => {
  it('offers the four sections', async () => {
    withApi();

    render(<App />);

    const nav = await screen.findByRole('navigation', { name: 'Seções' });
    for (const label of ['Sobre mim', 'Minhas habilidades', 'Vagas', 'Gerar currículo']) {
      expect(within(nav).getByRole('button', { name: label })).toBeInTheDocument();
    }
  });

  it('opens on "sobre mim"', async () => {
    withApi();

    render(<App />);

    expect(await screen.findByRole('heading', { level: 1, name: 'Sobre mim' })).toBeInTheDocument();
  });

  it('marks the section you are on', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Vagas');

    expect(screen.getByRole('button', { name: 'Vagas' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('button', { name: 'Sobre mim' })).not.toHaveAttribute('aria-current');
  });

  it('puts the section in the URL, so a link can be sent', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Minhas habilidades');

    expect(window.location.hash).toBe('#/habilidades');
  });

  it('opens straight into the section a link names', async () => {
    withApi();
    window.location.hash = '#/vagas';

    render(<App />);

    expect(await screen.findByRole('heading', { level: 1, name: 'Vagas' })).toBeInTheDocument();
  });
});

describe('sobre mim', () => {
  it('shows who the profile belongs to', async () => {
    withApi();

    render(<App />);

    expect(await screen.findByRole('heading', { name: 'Test Person' })).toBeInTheDocument();
    expect(screen.getAllByText('Software Engineer').length).toBeGreaterThan(0);
  });

  it('offers a section for each kind of record', async () => {
    withApi();

    render(<App />);

    for (const heading of [
      'Minhas informações',
      'Minhas experiências',
      'Minhas formações',
      'Meus cursos',
      'Meus certificados',
      'Meus projetos',
      'Famílias de habilidade',
    ]) {
      expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument();
    }
  });

  it('fills the forms with what the profile holds', async () => {
    withApi();

    render(<App />);

    expect(await screen.findByDisplayValue('Back-End Engineer')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Acme')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Mar 2025 – Present')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Built services in Python.')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Test Person')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Orbit')).toBeInTheDocument();
  });
});

describe('editing the profile', () => {
  function experienceCard() {
    return within(screen.getByRole('heading', { name: 'Minhas experiências' }).closest('section')!);
  }

  it('will not save until something has changed', async () => {
    withApi();

    render(<App />);
    await screen.findByDisplayValue('Back-End Engineer');

    expect(experienceCard().getByRole('button', { name: 'Salvar' })).toBeDisabled();
  });

  it('sends the whole section, with ids kept', async () => {
    // The API replaces a section whole: an id means update, no id means create,
    // and anything missing is deleted.
    withApi();
    const save = vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'experience', saved: 1 });
    const user = userEvent.setup();

    render(<App />);
    const field = await screen.findByDisplayValue('Back-End Engineer');
    await user.clear(field);
    await user.type(field, 'Staff Engineer');
    await user.click(experienceCard().getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(save).toHaveBeenCalled());
    const [section, body, language] = save.mock.calls[0]!;
    expect(section).toBe('experience');
    expect(body.entries![0]).toMatchObject({ id: 1, title: 'Staff Engineer' });
    expect(language).toBe('pt');
  });

  it('adds a record with no id, which is what tells the server to create it', async () => {
    withApi();
    const save = vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'experience', saved: 2 });
    const user = userEvent.setup();

    render(<App />);
    await screen.findByDisplayValue('Back-End Engineer');
    await user.click(experienceCard().getByRole('button', { name: 'Adicionar experiência' }));
    await user.click(experienceCard().getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(save).toHaveBeenCalled());
    const entries = save.mock.calls[0]![1].entries!;
    expect(entries).toHaveLength(2);
    expect(entries[1]!.id).toBeNull();
  });

  it('removes a record by leaving it out', async () => {
    withApi();
    const save = vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'experience', saved: 0 });
    const user = userEvent.setup();

    render(<App />);
    await screen.findByDisplayValue('Back-End Engineer');
    await user.click(experienceCard().getByRole('button', { name: /Remover Back-End Engineer/ }));
    await user.click(experienceCard().getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0]![1].entries).toHaveLength(0);
  });

  it('re-reads the profile after saving, so new records get their ids', async () => {
    // A draft that kept its null id would create a duplicate on the next save.
    withApi();
    vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'experience', saved: 1 });
    const reload = vi.spyOn(api, 'profile');
    const user = userEvent.setup();

    render(<App />);
    const field = await screen.findByDisplayValue('Back-End Engineer');
    const before = reload.mock.calls.length;
    await user.type(field, '!');
    await user.click(experienceCard().getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(reload.mock.calls.length).toBeGreaterThan(before));
  });

  it('offers to discard an edit', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    const field = await screen.findByDisplayValue('Back-End Engineer');
    await user.type(field, ' Sênior');
    await user.click(experienceCard().getByRole('button', { name: 'Descartar' }));

    expect(await screen.findByDisplayValue('Back-End Engineer')).toBeInTheDocument();
  });

  it('says so when a save fails, and keeps the edit', async () => {
    withApi();
    vi.spyOn(api, 'saveProfileSection').mockRejectedValue(new ApiError(422, 'title: Field required'));
    const user = userEvent.setup();

    render(<App />);
    const field = await screen.findByDisplayValue('Back-End Engineer');
    await user.type(field, '!');
    await user.click(experienceCard().getByRole('button', { name: 'Salvar' }));

    expect(await screen.findByText('title: Field required')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Back-End Engineer!')).toBeInTheDocument();
  });

  it('edits the contact details', async () => {
    withApi();
    const save = vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'header', saved: 7 });
    const user = userEvent.setup();

    render(<App />);
    const card = within(
      (await screen.findByRole('heading', { name: 'Minhas informações' })).closest('section')!,
    );
    await user.clear(card.getByLabelText('Cargo'));
    await user.type(card.getByLabelText('Cargo'), 'Staff Engineer');
    await user.click(card.getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0]![1].header).toMatchObject({ title: 'Staff Engineer' });
  });

  it('edits the skill families', async () => {
    withApi();
    const save = vi.spyOn(api, 'saveProfileSection').mockResolvedValue({ section: 'skills', saved: 2 });
    const user = userEvent.setup();

    render(<App />);
    const card = within(
      (await screen.findByRole('heading', { name: 'Famílias de habilidade' })).closest('section')!,
    );
    await user.click(card.getByRole('button', { name: 'Adicionar família' }));
    await user.click(card.getByRole('button', { name: 'Salvar' }));

    await waitFor(() => expect(save).toHaveBeenCalled());
    expect(save.mock.calls[0]![1].skills).toHaveLength(2);
  });
});

describe('minhas habilidades', () => {
  it('breaks each family into its own technologies', async () => {
    // The point of the page is checking whether something is in the profile,
    // and scanning a comma-separated paragraph is not checking.
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Minhas habilidades');

    expect(screen.getByRole('heading', { name: 'Backend' })).toBeInTheDocument();
    expect(screen.getByText('Python (FastAPI)')).toBeInTheDocument();
    expect(screen.getByText('PHP (Laravel)')).toBeInTheDocument();
  });
});

describe('vagas', () => {
  it('says so plainly when there are none', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Vagas');

    expect(screen.getByText(/Nenhuma vaga ainda/)).toBeInTheDocument();
  });

  it('lists what was generated, with its status', async () => {
    withApi();
    vi.spyOn(api, 'history').mockResolvedValue({
      count: 1,
      resumes: [{ id: 4, title: 'Backend Engineer na Acme', language: 'pt', status: 'ready',
                  created_at: '01/09/2026 10:00', findings: 2 }],
    });
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Vagas');

    expect(screen.getByText('Backend Engineer na Acme')).toBeInTheDocument();
    expect(screen.getByText('pronto')).toBeInTheDocument();
    expect(screen.getByText(/2 a conferir/)).toBeInTheDocument();
  });

  it('opening one takes you to the resume', async () => {
    withApi();
    vi.spyOn(api, 'history').mockResolvedValue({
      count: 1,
      resumes: [{ id: 4, title: 'Uma vaga', language: 'en', status: 'ready',
                  created_at: '01/09/2026 10:00', findings: 0 }],
    });
    const detail = vi.spyOn(api, 'resume').mockResolvedValue(resume({ id: 4 }));
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Vagas');
    await user.click(screen.getByRole('button', { name: /Uma vaga/ }));

    await waitFor(() => expect(detail).toHaveBeenCalledWith(4));
    expect(window.location.hash).toBe('#/gerar');
  });
});

describe('gerar currículo', () => {
  it('keeps the button out of reach until the posting is long enough', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');

    // Two buttons share the name — the sidebar item and the form's submit — so
    // the form is the scope, which is also how a screen reader tells them apart.
    const form = within(screen.getByRole('form', { name: 'Nova geração' }));
    const submit = form.getByRole('button', { name: 'Gerar currículo' });
    expect(submit).toBeDisabled();

    await user.type(screen.getByLabelText('Texto da vaga'), 'x'.repeat(45));

    expect(submit).toBeEnabled();
  });

  it('promises the PDF will appear on this page', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');

    expect(screen.getByText(/O PDF aparece aqui, nesta página/)).toBeInTheDocument();
  });

  it('shows the PDF in place once it is ready', async () => {
    // Reading it is the point of the application; a resume you have to open in
    // another tab is a resume you judge less often.
    withApi();
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');
    await user.type(screen.getByLabelText('Texto da vaga'), 'x'.repeat(45));
    await user.click(within(screen.getByRole('form', { name: 'Nova geração' }))
      .getByRole('button', { name: 'Gerar currículo' }));

    const frame = await screen.findByTitle(/PDF de/);
    expect(frame).toHaveAttribute('src', expect.stringContaining('/api/resumes/1.pdf'));
  });

  it('offers the file for download too', async () => {
    withApi();
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(resume());
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');
    await user.type(screen.getByLabelText('Texto da vaga'), 'x'.repeat(45));
    await user.click(within(screen.getByRole('form', { name: 'Nova geração' }))
      .getByRole('button', { name: 'Gerar currículo' }));

    expect(await screen.findByRole('link', { name: /Baixar/ })).toHaveAttribute(
      'href', '/api/resumes/1.pdf',
    );
  });

  it('puts what does not line up above the resume', async () => {
    withApi();
    const flagged = resume();
    flagged.content.findings = [
      { field: 'skills[0].technologies', value: 'Kubernetes',
        reason: 'não está em nenhuma família do perfil.' },
    ];
    vi.spyOn(api, 'generate').mockResolvedValue({ id: 1, status: 'ready', error: null });
    vi.spyOn(api, 'resume').mockResolvedValue(flagged);
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');
    await user.type(screen.getByLabelText('Texto da vaga'), 'x'.repeat(45));
    await user.click(within(screen.getByRole('form', { name: 'Nova geração' }))
      .getByRole('button', { name: 'Gerar currículo' }));

    expect(await screen.findByText('Confira antes de enviar')).toBeInTheDocument();
    expect(screen.getByText('Kubernetes')).toBeInTheDocument();
  });

  it('reports a failure with the reason the server gave', async () => {
    withApi();
    vi.spyOn(api, 'generate').mockRejectedValue(new ApiError(500, 'Nenhum modelo respondeu.'));
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');
    await user.type(screen.getByLabelText('Texto da vaga'), 'x'.repeat(45));
    await user.click(within(screen.getByRole('form', { name: 'Nova geração' }))
      .getByRole('button', { name: 'Gerar currículo' }));

    expect(await screen.findByText('Nenhum modelo respondeu.')).toBeInTheDocument();
  });
});

describe('signing in', () => {
  it('shows the gate when the server asks for one', async () => {
    withApi();
    vi.spyOn(api, 'session').mockResolvedValue(session({ enabled: true, authenticated: false }));
    vi.spyOn(api, 'providers').mockResolvedValue({
      enabled: true,
      providers: [{ name: 'google', label: 'Google', login_url: '/auth/login/google' }],
    });

    render(<App />);

    expect(await screen.findByRole('link', { name: 'Entrar com Google' })).toHaveAttribute(
      'href', '/auth/login/google',
    );
    expect(screen.queryByLabelText('Texto da vaga')).not.toBeInTheDocument();
  });

  it('draws only the providers the server actually has', async () => {
    withApi();
    vi.spyOn(api, 'session').mockResolvedValue(session({ enabled: true, authenticated: false }));
    vi.spyOn(api, 'providers').mockResolvedValue({ enabled: true, providers: [] });

    render(<App />);

    expect(await screen.findByText(/Nenhum provedor de login/)).toBeInTheDocument();
  });

  it('offers the way out once somebody is in', async () => {
    withApi();
    vi.spyOn(api, 'session').mockResolvedValue(
      session({ enabled: true, authenticated: true, email: 'p@example.com', name: 'Patrick' }),
    );

    render(<App />);

    expect(await screen.findByRole('button', { name: 'Sair' })).toBeInTheDocument();
  });
});

describe('when the server has no LaTeX', () => {
  it('says the PDF will not come out', async () => {
    withApi();
    vi.spyOn(api, 'profile').mockResolvedValue(profile({ compiler_available: false }));

    render(<App />);

    expect(await screen.findByText(/Não há LaTeX no servidor/)).toBeInTheDocument();
  });
});


describe('planos e créditos', () => {
  it('is in the navigation', async () => {
    withApi();

    render(<App />);

    const nav = await screen.findByRole('navigation', { name: 'Seções' });
    expect(within(nav).getByRole('button', { name: 'Planos e créditos' })).toBeInTheDocument();
  });

  it('shows what each plan costs, per plan and per resume', async () => {
    // The second number is the one people compare, and working it out in their
    // head is friction at exactly the wrong moment.
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Planos e créditos');

    expect(screen.getByText((_, node) => node?.textContent === 'R$\u00a059,90')).toBeInTheDocument();
    expect(screen.getByText(/50 currículos/)).toHaveTextContent('1,20 cada');
  });

  it('does not offer to sell the free plan', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Planos e créditos');

    expect(screen.getByRole('button', { name: 'Já incluso' })).toBeDisabled();
  });

  it('shows the balance in the top bar, where it follows you', async () => {
    withApi();
    vi.spyOn(api, 'credits').mockResolvedValue(credits({ balance: 7 }));

    render(<App />);

    expect(await screen.findByRole('button', { name: '7 créditos. Comprar mais.' })).toBeInTheDocument();
  });

  it('the top bar leads to the plans', async () => {
    withApi();
    vi.spyOn(api, 'credits').mockResolvedValue(credits({ balance: 7 }));
    const user = userEvent.setup();

    render(<App />);
    await user.click(await screen.findByRole('button', { name: /7 créditos/ }));

    expect(screen.getByRole('heading', { level: 1, name: 'Planos e créditos' })).toBeInTheDocument();
  });

  it('says zero out loud', async () => {
    withApi();
    vi.spyOn(api, 'credits').mockResolvedValue(credits({ balance: 0, history: [] }));

    render(<App />);

    expect(await screen.findByRole('button', { name: '0 créditos. Comprar mais.' })).toBeInTheDocument();
  });

  it('stops the generate form before it spends what is not there', async () => {
    withApi();
    vi.spyOn(api, 'credits').mockResolvedValue(credits({ balance: 0, history: [] }));
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Gerar currículo');

    expect(screen.getByRole('button', { name: 'Escolha um plano' })).toBeInTheDocument();
  });

  it('shows the ledger, so the balance can be argued with', async () => {
    withApi();
    vi.spyOn(api, 'credits').mockResolvedValue(credits());
    const user = userEvent.setup();

    render(<App />);
    await goTo(user, 'Planos e créditos');

    expect(screen.getByText('Boas-vindas')).toBeInTheDocument();
    expect(screen.getByText('+3')).toBeInTheDocument();
  });

  it('hides the balance entirely when nothing is metered', async () => {
    withApi();

    render(<App />);
    await screen.findByRole('heading', { level: 1, name: 'Sobre mim' });

    expect(screen.queryByText(/créditos disponíveis/)).not.toBeInTheDocument();
  });
});
