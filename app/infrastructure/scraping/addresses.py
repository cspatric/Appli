"""Deciding which URLs this server is willing to open.

The rest of this application never makes an outbound request to an address a
user chose. This package does, which makes it the one place server-side request
forgery is possible, so the rule is written here once and applied on every hop.

**The rule.** Two schemes, standard ports, and a hostname that resolves only to
addresses on the public internet. Everything else is refused: loopback, the
private ranges, link-local -- which is where a cloud instance keeps its
credentials, at ``169.254.169.254`` -- carrier-grade NAT, multicast and the
reserved blocks. Credentials in the URL are refused too, since the only reason
to put them there is to have this server present them somewhere.

**Why resolution and not a hostname check.** ``localhost`` is trivial to spot
and nobody attacking this would use it. The attack is a name the attacker
controls that resolves to ``127.0.0.1``, or to the address of a database in the
same VPC -- a perfectly ordinary-looking hostname whose answer is internal. Only
resolving it and looking at the addresses catches that.

**What this does not close.** DNS rebinding: the name is resolved here, and
Chromium resolves it again when it navigates, and a server answering differently
between those two moments gets the second answer. Closing that properly means
pinning the resolved address for the connection, which Playwright does not
expose. What is left is the per-request check in the fetcher, which refuses any
hop to a host that fails this test, and the browser's own sandbox. It is worth
being plain that this is a mitigation and not a proof, because the alternative
is believing the check is stronger than it is.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

from ...domain.errors import AddressNotAllowed

#: The only two schemes worth allowing. `file:`, `gopher:` and friends are how a
#: fetcher gets talked into reading the disk or speaking a protocol it did not
#: mean to.
ALLOWED_SCHEMES = frozenset({'http', 'https'})

#: A port has to be the scheme's own. Anything else on a public host is usually
#: an admin interface, and refusing them costs a job board nothing.
ALLOWED_PORTS = {'http': 80, 'https': 443}

MAX_URL_LENGTH = 2000


def _is_public(address: str) -> bool:
    """Whether one resolved IP is on the public internet."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False

    # An IPv4-mapped IPv6 address (::ffff:127.0.0.1) has to be judged as the
    # IPv4 address it carries, or loopback walks straight through.
    mapped = getattr(parsed, 'ipv4_mapped', None)
    if mapped is not None:
        parsed = mapped

    # `is_global` is the single answer, and the rest are spelled out anyway:
    # they are the cases this refusal exists for, and a reader should not have
    # to trust that one property covers the metadata endpoint.
    return parsed.is_global and not (
        parsed.is_loopback
        or parsed.is_private
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    )


def resolves_publicly(host: str) -> bool:
    """Whether every address this hostname resolves to is public.

    Every address, not any: a name with one public A record and one pointing at
    ``10.0.0.5`` is a name that can reach the private one.
    """
    try:
        found = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, ValueError):
        return False

    addresses = {info[4][0] for info in found}

    return bool(addresses) and all(_is_public(str(address)) for address in addresses)


def is_allowed(raw: str) -> bool:
    """The whole test, as a boolean, for checking each hop during navigation."""
    try:
        check(raw)
    except AddressNotAllowed:
        return False

    return True


def check(raw: str) -> str:
    """The URL this server will open, or a refusal explaining why not.

    Returns the URL with its fragment dropped -- a fragment is never sent to a
    server, and keeping it only means storing the same page under two names.
    """
    candidate = (raw or '').strip()

    if not candidate:
        raise AddressNotAllowed('Give the address of the posting.')

    if len(candidate) > MAX_URL_LENGTH:
        raise AddressNotAllowed('That address is too long to be a job posting page.')

    # A bare `company.com/jobs/1` is what people paste, and refusing it over a
    # missing scheme would be pedantry. Assumed https, never http: guessing the
    # unencrypted one would silently downgrade a link that works either way.
    if '://' not in candidate:
        candidate = f'https://{candidate}'

    parts = urlsplit(candidate)

    if parts.scheme not in ALLOWED_SCHEMES:
        raise AddressNotAllowed(
            f'Only http and https addresses can be opened, and this one is "{parts.scheme}".'
        )

    if parts.username or parts.password:
        raise AddressNotAllowed('Addresses carrying a username and password are not opened.')

    host = parts.hostname

    if not host:
        raise AddressNotAllowed('That address has no domain.')

    try:
        port = parts.port
    except ValueError as failure:
        raise AddressNotAllowed('The port in that address is not a number.') from failure

    if port is not None and port != ALLOWED_PORTS[parts.scheme]:
        raise AddressNotAllowed(
            f'Only the default {parts.scheme} port is opened, and that address asks for {port}.'
        )

    if not resolves_publicly(host):
        # One message for "does not resolve" and "resolves somewhere internal",
        # deliberately: telling a stranger which internal names exist is the
        # reconnaissance half of the attack this check is here to stop.
        raise AddressNotAllowed(
            f'Could not reach "{host}" over the public internet. '
            'Check the address, or paste the posting text.'
        )

    return urlunsplit((parts.scheme, parts.netloc, parts.path or '/', parts.query, ''))


__all__ = ['ALLOWED_PORTS', 'ALLOWED_SCHEMES', 'check', 'is_allowed', 'resolves_publicly']
