"""What the messages say, in the three languages the interface speaks.

Plain functions returning ``(subject, html, text)``. No template engine: Jinja
is already here for LaTeX and could render these, but a mail body is a *product*
decision — it is read by somebody who is locked out and worried — and keeping
the words where a reviewer sees them beside the flow that sends them is worth
more here than the indirection.

Three rules the markup follows, and they are all about mail clients rather than
taste:

**Inline styles, a table for the layout, no external anything.** Gmail strips
``<style>`` blocks and Outlook renders with Word's engine; a stylesheet is a
message that arrives unstyled. There are no images either, so nothing depends on
"show remote content" being on.

**The link is also written out as text.** A button is what somebody clicks; the
URL underneath is what they can copy when the button does not survive their
client, and what they can read before trusting it.

**A text part that says the same thing.** Not a courtesy — a client showing only
the plain half would otherwise show an empty message, and a missing text part is
a spam signal.

The subjects avoid the words a filter scores hardest ("urgent", "verify your
account", "click here") for the boring reason that a reset message landing in
spam is a support ticket.
"""

from __future__ import annotations

#: Enough for a body to sit at a readable width in every client, centred by the
#: outer table rather than by CSS that Outlook ignores.
WIDTH = 520

WORDS = {
    'pt': {
        'subject': 'Redefinir sua senha na ProfPlan',
        'greeting': 'Olá{name}',
        'body': (
            'Você pediu para redefinir a senha da sua conta. Clique no botão abaixo para '
            'escolher uma nova.'
        ),
        'button': 'Escolher nova senha',
        'expiry': 'Este link vale por {minutes} minutos e só pode ser usado uma vez.',
        'ignore': (
            'Se não foi você que pediu, pode ignorar esta mensagem — sua senha continua '
            'a mesma.'
        ),
        'fallback': 'Se o botão não funcionar, copie e cole este endereço no navegador:',
    },
    'en': {
        'subject': 'Reset your ProfPlan password',
        'greeting': 'Hello{name}',
        'body': (
            'You asked to reset the password on your account. Use the button below to '
            'choose a new one.'
        ),
        'button': 'Choose a new password',
        'expiry': 'This link is good for {minutes} minutes and can only be used once.',
        'ignore': (
            'If this was not you, you can ignore this message — your password has not '
            'changed.'
        ),
        'fallback': 'If the button does not work, copy this address into your browser:',
    },
    'es': {
        'subject': 'Restablecer tu contraseña en ProfPlan',
        'greeting': 'Hola{name}',
        'body': (
            'Pediste restablecer la contraseña de tu cuenta. Usa el botón de abajo para '
            'elegir una nueva.'
        ),
        'button': 'Elegir una nueva contraseña',
        'expiry': 'Este enlace sirve por {minutes} minutos y solo se puede usar una vez.',
        'ignore': (
            'Si no fuiste tú, puedes ignorar este mensaje: tu contraseña sigue siendo la '
            'misma.'
        ),
        'fallback': 'Si el botón no funciona, copia esta dirección en tu navegador:',
    },
}


def reset_email(
    *, name: str, link: str, minutes: int, language: str = 'pt'
) -> tuple[str, str, str]:
    """The password-reset message: subject, HTML and plain text."""
    words = WORDS.get(language, WORDS['pt'])
    greeting = words['greeting'].format(name=f', {name.split(" ")[0]}' if name.strip() else '')
    expiry = words['expiry'].format(minutes=minutes)

    html = f"""\
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"
       style="background:#f6f5fb;padding:32px 12px;">
  <tr><td align="center">
    <table role="presentation" width="{WIDTH}" cellpadding="0" cellspacing="0" border="0"
           style="max-width:{WIDTH}px;background:#ffffff;border-radius:16px;padding:32px;
                  font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
                  color:#1c1830;font-size:15px;line-height:1.55;">
      <tr><td style="font-size:17px;font-weight:650;padding-bottom:14px;">{greeting}</td></tr>
      <tr><td style="padding-bottom:22px;">{words['body']}</td></tr>
      <tr><td align="center" style="padding-bottom:22px;">
        <a href="{link}"
           style="display:inline-block;background:#4b2fa8;color:#ffffff;text-decoration:none;
                  padding:13px 26px;border-radius:999px;font-weight:600;font-size:15px;">
          {words['button']}
        </a>
      </td></tr>
      <tr><td style="color:#5d5775;font-size:13px;padding-bottom:8px;">{expiry}</td></tr>
      <tr><td style="color:#5d5775;font-size:13px;padding-bottom:22px;">{words['ignore']}</td></tr>
      <tr><td style="color:#5d5775;font-size:12px;border-top:1px solid #eceaf5;padding-top:18px;">
        {words['fallback']}<br>
        <span style="word-break:break-all;color:#4b2fa8;">{link}</span>
      </td></tr>
    </table>
  </td></tr>
</table>"""

    text = '\n\n'.join((
        greeting,
        words['body'],
        link,
        expiry,
        words['ignore'],
    ))

    return words['subject'], html, text
