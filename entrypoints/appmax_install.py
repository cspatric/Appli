"""Install this application into an Appmax store, once, and keep the keys.

    .venv/bin/python -m entrypoints.appmax_install

Appmax does not hand out an API key. You publish an *app*, a store installs it,
and the installation is what issues the credentials that can charge a card. That
is four calls in a fixed order, three of them from here and one from a browser,
and getting the order wrong answers 500 with a message about nothing.

This is that sequence, run from the credentials already in ``.env``:

    1. mint a token with the APP pair
    2. POST /app/authorize            -> a one-time hash
    3. open the hash in a browser     -> the store owner approves and picks a company
    4. POST /app/client/generate      -> the MERCHANT pair, which is what charges

**Step 4 calls back into this application** before it answers. Appmax posts to
the validation URL registered in the panel and will not issue credentials until
that answers 200 with a fresh ``external_id``. So the server has to be running
and publicly reachable *at the address in the panel* — on a laptop it is not,
and the failure is a 500 that says nothing about a URL. Use a tunnel, or run
this against the deployed host.

Nothing here is clever: every call is a method on ``AppmaxClient``, which is
tested. What this file adds is the order, the browser step in the middle, and
writing the answer where the application will look for it.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import ROOT, Settings
from app.domain.errors import PaymentFailed
from app.infrastructure.payments.appmax import AppmaxClient

#: Where the store owner approves the installation. Different per environment,
#: and the sandbox one is not a subdomain of the sandbox API -- it is Appmax's
#: own back office, which is why it is written out rather than derived.
APPROVAL = {
    'production': 'https://admin.appmax.com.br/appstore/integration/{hash}',
    'sandbox': 'https://breakingcode.sandboxappmax.com.br/appstore/integration/{hash}',
}


def missing(settings: Settings) -> list[str]:
    """What has to be in ``.env`` before this can start."""
    required = {
        'APPMAX_APP_ID': settings.appmax_app_id,
        'APPMAX_APP_CLIENT_ID': settings.appmax_app_client_id,
        'APPMAX_APP_CLIENT_SECRET': settings.appmax_app_client_secret,
        'APPMAX_EXTERNAL_KEY': settings.appmax_external_key,
    }

    return [name for name, value in required.items() if not value]


def store(pair: tuple[str, str], env: Path) -> bool:
    """Write the merchant pair into ``.env``, in place.

    Only into keys that are already there and empty. Overwriting a filled one
    would silently replace a working installation with a new one, and the old
    credentials cannot be recovered -- they are only ever returned once.
    """
    client_id, client_secret = pair
    wanted = {'APPMAX_CLIENT_ID': client_id, 'APPMAX_CLIENT_SECRET': client_secret}
    lines = env.read_text(encoding='utf-8').splitlines()
    written = 0

    for index, line in enumerate(lines):
        for key, value in wanted.items():
            if line.strip() == f'{key}=':
                lines[index] = f'{key}={value}'
                written += 1

    if written != len(wanted):
        return False

    env.write_text('\n'.join(lines) + '\n', encoding='utf-8')

    return True


def main() -> int:
    settings = Settings()
    absent = missing(settings)

    if absent:
        print('Cannot start. Fill these in .env first:')

        for name in absent:
            print(f'  {name}')

        print('\nThe App UUID is in the panel under Consultar Aplicativo -> Desenvolver.')
        print('Use the UUID, not the Numerical ID: /app/authorize answers 422 to that one.')

        return 2

    client = AppmaxClient(settings)
    callback = f'{settings.public_url or settings.oidc_redirect_base}/appmax/installed'

    print(f'Environment : {settings.appmax_environment}')
    print(f'API         : {settings.appmax_api_base}')
    print(f'App         : {settings.appmax_app_id}')
    print(f'Store key   : {settings.appmax_external_key}')
    print()

    try:
        hash_token = client.authorize_installation(
            external_key=settings.appmax_external_key,
            url_callback=callback,
        )
    except PaymentFailed as failure:
        print(f'Could not start the installation: {failure}')

        return 1

    approval = APPROVAL[
        'production' if settings.appmax_environment == 'production' else 'sandbox'
    ].format(hash=hash_token)

    print('Open this, sign in as the store owner, and approve:')
    print(f'\n  {approval}\n')
    print('The hash is single use. If this fails, run the command again for a new one.')
    input('Press Enter once the store has approved… ')

    try:
        pair = client.merchant_credentials(hash_token)
    except PaymentFailed as failure:
        print(f'\nCould not generate the credentials: {failure}')
        print(
            '\nA 500 here is usually not the hash. Appmax posts to the validation URL '
            'registered in the panel while answering this call, and will not issue '
            'credentials until it gets a 200 with an external_id. Check that '
            f'{callback.replace("/installed", "/health")} answers from the public internet.'
        )

        return 1

    client_id, client_secret = pair

    if not client_id or not client_secret:
        print('\nAppmax answered without a credential pair. Nothing was written.')

        return 1

    print('\nMerchant credentials issued. They are shown once:')
    print(f'  APPMAX_CLIENT_ID={client_id}')
    print(f'  APPMAX_CLIENT_SECRET={client_secret}')

    env = ROOT / '.env'

    if store(pair, env):
        print(f'\nWritten into {env}. Restart the application to pick them up.')
    else:
        print(
            f'\nNot written: {env} has no empty APPMAX_CLIENT_ID / APPMAX_CLIENT_SECRET '
            'to fill. Copy the two lines above in by hand.'
        )

    return 0


if __name__ == '__main__':
    sys.exit(main())
