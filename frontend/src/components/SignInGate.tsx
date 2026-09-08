/**
 * The screen shown when sign-in is configured and nobody is signed in.
 *
 * The provider buttons are drawn from what the server reports, not hardcoded: a
 * button that posts to an endpoint which cannot work is worse than no button.
 */
import type { AuthProviderList } from '../api/client';
import { LogoIcon } from './icons';

export function SignInGate({ providers = [] }: { providers?: AuthProviderList['providers'] }) {
  // The generated type marks this optional because the field carries a default
  // on the server. That is the contract telling the truth, so the default lives
  // here rather than being asserted away.
  return (
    <main className="gate-wrap">
      <div className="card gate">
        <span className="brand-mark">
          <LogoIcon />
        </span>
        <h1>Currículo</h1>
        <p className="muted">
          Cada geração custa uma chamada de modelo e uma compilação, então o gerador fica atrás de
          um login.
        </p>

        {providers.length === 0 ? (
          <p className="notice">
            Nenhum provedor de login está configurado no servidor, e ele está pedindo um mesmo
            assim. Veja <code>OIDC_PROVIDERS</code>.
          </p>
        ) : (
          <div className="providers">
            {providers.map((provider) => (
              <a key={provider.name} className="button primary provider" href={provider.login_url}>
                Entrar com {provider.label}
              </a>
            ))}
          </div>
        )}
      </div>
    </main>
  );
}
