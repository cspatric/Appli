"""Failures the domain knows how to name.

Each one answers a different question for the caller, which is why they are not
a single ``ResumeError``: a provider tripping means "try the next link", a
malformed answer means "this generation is lost", and a missing compiler means
"no PDF on this machine, ever, until someone installs one".
"""

from __future__ import annotations


class ResumeError(Exception):
    """Anything this application recognises as its own failure.

    ``transient`` is the one thing a queue needs to know about a failure: whether
    waiting and trying again could plausibly change the outcome. It is declared
    per error rather than guessed from the message, because the difference is a
    matter of what the error *means*, and a worker deciding by substring is a
    worker that retries a syntax error thirty times.
    """

    transient = False


class ProviderError(ResumeError):
    """One provider did not deliver. The chain reads this as "move on"."""

    transient = True


class AllProvidersFailed(ResumeError):
    """Every link tripped. The message lists what each one claimed.

    Retryable: the usual cause is a bad minute rather than a bad request. Bedrock
    answered 503 three times while this application was being built, and quota
    resets. What makes retrying safe is that the expensive half is already saved
    when it gets this far — see ``GenerateResume``.
    """

    transient = True


class MalformedContent(ResumeError):
    """A provider answered, but not in a shape a resume can be built from.

    Not retryable. The chain already gave three models a turn at the same schema;
    a fourth attempt is another bill for the same disappointment.
    """


class AuthenticationFailed(ResumeError):
    """The sign-in could not be trusted: bad state, bad token, or a bad claim."""


class AccessDenied(ResumeError):
    """The identity is genuine and is not allowed in here."""


class InsufficientCredits(ResumeError):
    """The account cannot pay for another generation.

    Not an error in the usual sense — nothing went wrong, the person simply has
    to buy more — so it carries the balance and the price with it, and the page
    turns it into an offer rather than an apology.
    """

    def __init__(self, balance: int, needed: int = 1) -> None:
        super().__init__(
            f'This account has {balance} credit(s) and this needs {needed}.'
        )
        self.balance = balance
        self.needed = needed


class CompilerMissing(ResumeError):
    """No LaTeX on this machine. Without it there is no PDF, only the ``.tex``.

    Never retryable: no amount of waiting installs a compiler.
    """


class CompilationFailed(ResumeError):
    """LaTeX ran and produced no PDF.

    Not retryable by default: LaTeX is deterministic, so the same document fails
    the same way. The exception is a compilation that ran out of time, which is
    about the machine and not the document.
    """


class CompilationTimedOut(CompilationFailed):
    """The compiler was still going when its time ran out."""

    transient = True


class PaymentFailed(ResumeError):
    """Appmax refused the operation.

    Not retryable: a 401 is the wrong credential pair, a 422 is a malformed
    body, and a 404 is an order that does not exist or is already paid. None of
    those change by being asked again a minute later.
    """


class PaymentUnavailable(PaymentFailed):
    """Appmax could not be reached, or answered 429 or 5xx.

    Retryable, and separate from ``PaymentFailed`` for one reason: a buyer
    waiting on a QR code should be told to try again, not told their payment was
    refused. Sandbox in particular answers 503 and 504 on its own schedule.
    """

    transient = True


class MailNotSent(ResumeError):
    """The provider refused a message this deployment needed to send.

    Separate from "email is not configured here" — that one is answered before
    anything is attempted, and the operator's fix is a key. This is a message
    that was attempted and rejected: an unverified sending domain, a suspended
    account, a rate limit.

    It is reported rather than swallowed, and that is a deliberate trade. Saying
    so tells an attacker "this address has an account here *and* our mail
    provider is broken", which the silent 202 would not. The information is
    worthless to them: a broken provider means nobody can reset anything, so it
    buys no way in. It is worth a great deal to the person in front of the form,
    who would otherwise be told the link is on its way and watch an inbox that
    will never receive one.
    """

    transient = True


class FetchingUnavailable(ResumeError):
    """This deployment cannot open a link: no browser is installed.

    Never retryable, and named separately from a failed fetch for one reason:
    the page has to be able to tell the difference between "that address did not
    work" and "this server does not do that at all", because only the second one
    means "paste the text instead" is the permanent answer rather than a retry.
    """


class AddressNotAllowed(ResumeError):
    """The URL is not one this server is willing to open.

    A refusal on principle rather than a failure, and the principle is
    server-side request forgery: a server that fetches whatever address a
    stranger types is a server that can be aimed at its own database, at the
    cloud metadata endpoint, or at anything else reachable only from inside.
    So the rule is an allowlist of two schemes and a denylist of every address
    that is not on the public internet -- checked after DNS resolution, and
    again on every redirect, because a public hostname that resolves to
    127.0.0.1 is the whole trick.
    """


class PageUnreachable(ResumeError):
    """The browser opened the link and came back with nothing usable.

    Retryable: the usual causes are a slow page, a timeout, or a site refusing a
    request it would have served a moment later.
    """

    transient = True


class NotAJobPosting(ResumeError):
    """The text handed in is not a job posting, so there is nothing to tailor to.

    A ``ResumeError`` rather than a validation error, and that placement is the
    whole behaviour: the generation is already queued and already charged by the
    time the classifier runs, so this travels the failure path -- the record is
    marked failed with this message and ``on_failure`` gives the credit back.

    ``reason`` is the classifier's own sentence about what the text actually is.
    A refusal with no reason is a customer told "no" with nothing to act on.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            f'This does not look like a job posting, so there is nothing to tailor a '
            f'resume to. {reason}'.strip()
        )
