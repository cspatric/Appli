/** The checkout, as somebody paying would meet it. */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { App } from '../App';
import { ApiError, api } from '../api/client';
import { credits, plans, profile, session } from './factories';

function withApi() {
  vi.spyOn(api, 'session').mockResolvedValue(
    session({ enabled: true, authenticated: true, email: 'p@example.com', name: 'Patrick Silva' }),
  );
  vi.spyOn(api, 'providers').mockResolvedValue({ enabled: true, providers: [] });
  vi.spyOn(api, 'profile').mockResolvedValue(profile());
  vi.spyOn(api, 'history').mockResolvedValue({ count: 0, resumes: [] });
  vi.spyOn(api, 'plans').mockResolvedValue(plans());
  vi.spyOn(api, 'credits').mockResolvedValue(credits({ balance: 3 }));
}

const PIX_ANSWER = {
  purchase_id: 8,
  plan: 'search',
  credits: 50,
  cents: 5990,
  method: 'pix' as const,
  status: 'pix_pending' as const,
  pix_qrcode: 'iVBORw0KGgo=',
  pix_code: '00020101021226850014br.gov.bcb.pix',
  pix_expires_at: '2026-09-08T05:34:30',
  order_id: '113',
  checkout_url: '',
  message: 'Pague o Pix.',
};

async function openCheckout(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Planos e créditos' }));
  await user.click(screen.getByRole('button', { name: 'Comprar', ...{} }));
}

beforeEach(() => {
  window.location.hash = '';
});

describe('choosing a plan', () => {
  it('opens the checkout instead of charging blind', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'Planos e créditos' }));
    await user.click(screen.getByRole('button', { name: 'Comprar' }));

    // The price is formatted with a non-breaking space by toLocaleString, so
    // the assertion is on the plan and the digits rather than on the spacing.
    const heading = screen.getByRole('heading', { name: /Busca ativa/ });
    expect(heading).toBeInTheDocument();
    expect(heading.textContent).toContain('59,90');
  });

  it('offers Pix and card, with Pix first', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);

    const methods = within(screen.getByRole('radiogroup', { name: 'Forma de pagamento' }));
    expect(methods.getByRole('radio', { name: /Pix/ })).toHaveAttribute('aria-checked', 'true');
    expect(methods.getByRole('radio', { name: /Cartão ou boleto/ })).toBeInTheDocument();
  });

  it('fills in who is signed in', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);

    expect(screen.getByLabelText('Nome completo')).toHaveValue('Patrick Silva');
    expect(screen.getByLabelText('E-mail')).toHaveValue('p@example.com');
  });
});

describe('paying with Pix', () => {
  it('will not generate one without a CPF', async () => {
    // The provider demands it, and bouncing off their API returns a message
    // written for an operator.
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);

    expect(screen.getByRole('button', { name: 'Gerar Pix' })).toBeDisabled();
    expect(screen.getByText('Informe o CPF para gerar o Pix.')).toBeInTheDocument();
  });

  it('shows the QR code and the copy-and-paste string', async () => {
    withApi();
    const checkout = vi.spyOn(api, 'checkout').mockResolvedValue(PIX_ANSWER);
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);
    await user.type(screen.getByLabelText(/CPF/), '123.456.789-09');
    await user.click(screen.getByRole('button', { name: 'Gerar Pix' }));

    expect(await screen.findByAltText('QR code do Pix')).toHaveAttribute(
      'src', 'data:image/png;base64,iVBORw0KGgo=',
    );
    expect(screen.getByLabelText('Pix copia e cola')).toHaveValue(PIX_ANSWER.pix_code);
    expect(checkout.mock.calls[0]![0]).toMatchObject({ plan: 'search', method: 'pix' });
  });

  it('polls until the money arrives, then says so', async () => {
    withApi();
    vi.spyOn(api, 'checkout').mockResolvedValue(PIX_ANSWER);
    vi.spyOn(api, 'checkoutStatus')
      .mockResolvedValueOnce({ status: 'awaiting_payment', balance: 3 })
      .mockResolvedValue({ status: 'paid', balance: 53 });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });

    render(<App />);
    await openCheckout(user);
    await user.type(screen.getByLabelText(/CPF/), '12345678909');
    await user.click(screen.getByRole('button', { name: 'Gerar Pix' }));
    await screen.findByAltText('QR code do Pix');

    await vi.advanceTimersByTimeAsync(9000);

    expect(await screen.findByRole('heading', { name: 'Pagamento confirmado' })).toBeInTheDocument();
    vi.useRealTimers();
  });
});

describe('paying with a card', () => {
  it('leaves for the provider page, because the number does not come here', async () => {
    withApi();
    vi.spyOn(api, 'checkout').mockResolvedValue({
      ...PIX_ANSWER,
      method: 'card',
      status: 'redirect',
      pix_qrcode: '',
      pix_code: '',
      checkout_url: 'https://pay.appmax.com.br/abc123',
    });
    const assign = vi.fn();
    Object.defineProperty(window, 'location', { value: { assign, hash: '' }, writable: true });
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);
    await user.click(screen.getByRole('radio', { name: /Cartão ou boleto/ }));
    await user.click(screen.getByRole('button', { name: 'Ir para o pagamento' }));

    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://pay.appmax.com.br/abc123'));
  });

  it('does not ask for a CPF it does not need', async () => {
    withApi();
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);
    await user.click(screen.getByRole('radio', { name: /Cartão ou boleto/ }));

    expect(screen.queryByLabelText(/CPF/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ir para o pagamento' })).toBeEnabled();
  });
});

describe('when it goes wrong', () => {
  it('says what the server said, and keeps the form', async () => {
    withApi();
    vi.spyOn(api, 'checkout').mockRejectedValue(
      new ApiError(502, 'Não consegui abrir o pagamento agora.'),
    );
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);
    await user.type(screen.getByLabelText(/CPF/), '12345678909');
    await user.click(screen.getByRole('button', { name: 'Gerar Pix' }));

    expect(await screen.findByText('Não consegui abrir o pagamento agora.')).toBeInTheDocument();
    expect(screen.getByLabelText('Nome completo')).toBeInTheDocument();
  });

  it('a demo instance says nothing was charged', async () => {
    withApi();
    vi.spyOn(api, 'checkout').mockResolvedValue({
      ...PIX_ANSWER,
      status: 'fulfilled',
      message: 'Créditos liberados sem cobrança: nenhum meio de pagamento configurado.',
    });
    const user = userEvent.setup();

    render(<App />);
    await openCheckout(user);
    await user.type(screen.getByLabelText(/CPF/), '12345678909');
    await user.click(screen.getByRole('button', { name: 'Gerar Pix' }));

    expect(await screen.findByRole('heading', { name: 'Pagamento confirmado' })).toBeInTheDocument();
  });
});
