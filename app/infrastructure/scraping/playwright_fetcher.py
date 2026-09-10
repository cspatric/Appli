"""Opening a job posting with a real browser.

**Why a browser and not httpx.** Every job board this is aimed at renders the
advert client-side. Fetching the document for a Greenhouse, Lever or Gupy
posting returns a shell with an empty ``<div id="root">`` in it; the requirements
appear after a script has run and a second request has answered. An HTTP client
would come back with nothing and the classifier downstream would correctly
report that nothing is not a job posting, which is a confusing way to tell
somebody their link was fine.

**What it costs, and why it is still synchronous.** A page takes a few seconds.
That is a Flask worker blocked for a few seconds, which is why the timeout is
short, the route is rate-limited, and images, fonts, media and stylesheets are
refused before they are downloaded -- none of them can contain the text of an
advert. If this turns out to be the slow part of the request under real load,
the queue that already runs generations is where it goes; that is a change of
transport, not of this file.

**Every request is checked, not just the first.** The address rule in
``addresses.py`` runs once before navigating and then again on every request the
page makes, through the route handler. That second check is what covers
redirects: a shortener resolves publicly and then sends the browser to
``http://169.254.169.254/latest/meta-data/``, and only a per-hop check sees it.

**The rendered body is not the only thing read.** A job board that shows a guest
a sign-in wall still publishes a ``schema.org/JobPosting`` block with the whole
description in it, because that is what its own link previews and Google's index
are built from. LinkedIn does exactly this: a guest sees "sign in to continue"
and the page ships 6000 characters of requirements in a ``<script
type="application/ld+json">``. A fetcher reading only ``innerText`` threw the
advert away and reported a login screen, so the Open Graph tags and the JSON-LD
are harvested too and travel as ``FetchedPage.published``.

**Nothing is trusted after this.** What comes back is text from a page a
stranger chose. It is untrusted input in the strongest sense -- it can contain
instructions addressed to the model that reads it next -- which is why the step
after this one has one narrow job and a schema to answer in, and why the text is
capped before it is sent anywhere.
"""

from __future__ import annotations

import contextlib
import html
import json
import logging
import re
import threading

from ...domain.errors import AddressNotAllowed, FetchingUnavailable, PageUnreachable
from ...domain.models import FetchedPage
from . import addresses

log = logging.getLogger(__name__)

#: Resource kinds that cannot hold the words of an advert. Refusing them is most
#: of why this finishes in seconds rather than tens of them.
BLOCKED_RESOURCES = frozenset({'image', 'media', 'font', 'stylesheet', 'imageset'})

#: A desktop string, because a good number of boards serve a stripped mobile
#: page or an interstitial to anything that looks automated, and an advert
#: rendered for a phone is missing half the requirements.
USER_AGENT = (
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/151.0.0.0 Safari/537.36'
)

#: Where the advert usually is, most specific first. Falling through to `body`
#: is normal and fine -- the model downstream is expected to discard furniture,
#: and these only reduce how much of it there is to discard.
CONTENT_SELECTORS = (
    '[data-testid*="job"]',
    'article',
    'main',
    '[role="main"]',
    '#content',
    'body',
)

#: Collapsed to a single blank line. A rendered page's `innerText` is mostly
#: vertical whitespace from empty layout boxes, and it is billed by the token.
_BLANK_RUN = re.compile(r'\n{3,}')
_TRAILING_SPACE = re.compile(r'[ \t]+\n')

#: Below this, a container is a breadcrumb or a heading rather than the advert,
#: and the search keeps walking out to a wider one.
MIN_CONTAINER_CHARACTERS = 400

#: The metadata worth reading, in the order it is reported. Open Graph first
#: because every board sets it and it survives a wall.
META_PROPERTIES = ('og:title', 'og:site_name', 'og:description', 'description')

#: Fields of a ``JobPosting`` worth keeping, and what to call them. The
#: description is the one that matters; the rest is what a person would read off
#: the top of the advert anyway.
JOB_FIELDS = (
    ('title', 'Cargo'),
    ('employmentType', 'Contrato'),
    ('datePosted', 'Publicada em'),
    ('validThrough', 'Aberta até'),
)

#: How much of one JSON-LD description is kept. Generous: this is the advert
#: itself, and it is the reason this harvesting exists.
MAX_PUBLISHED_CHARACTERS = 16000

_TAG = re.compile(r'<[^>]{0,400}>')
_BREAK = re.compile(r'(?i)</?(?:br|p|div|tr)\s*/?>')
_ITEM = re.compile(r'(?i)<li\s*[^>]{0,200}>')


def _plain(raw: object) -> str:
    """One HTML-ish string from a metadata field, as text.

    Unescaped repeatedly on purpose: a description that went into JSON already
    escaped comes out as ``&amp;lt;br&amp;gt;``, and one pass leaves ``&lt;br&gt;``
    sitting in the middle of the requirements. It settles after two.
    """
    text = str(raw or '')

    for _ in range(3):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped

    text = _ITEM.sub('\n- ', _BREAK.sub('\n', text))

    return _TAG.sub('', text).strip()


def _walk(node: object) -> list[dict]:
    """Every object in a JSON-LD document, however it was nested.

    A page may hand back one object, a list of them, or a ``@graph`` holding
    them, and the block worth having is at a different depth on every site.
    """
    if isinstance(node, dict):
        found = [node]
        for value in node.values():
            if isinstance(value, dict | list):
                found.extend(_walk(value))

        return found

    if isinstance(node, list):
        return [item for value in node for item in _walk(value)]

    return []


def _is_job_posting(node: dict) -> bool:
    kind = node.get('@type')
    kinds = kind if isinstance(kind, list) else [kind]

    return any(str(item).endswith('JobPosting') for item in kinds)


def _named(node: object) -> str:
    """The ``name`` of a nested object, which is how organisations arrive."""
    if isinstance(node, dict):
        if node.get('name'):
            return _plain(node['name'])

        for value in node.values():
            if isinstance(value, dict | list):
                found = _named(value)
                if found:
                    return found

    if isinstance(node, list):
        for item in node:
            found = _named(item)
            if found:
                return found

    return ''


def _job_posting(blobs: list[str]) -> list[str]:
    """A ``schema.org/JobPosting``, flattened to lines, if the page ships one."""
    for blob in blobs:
        try:
            document = json.loads(blob)
        except ValueError:
            continue

        for node in _walk(document):
            if not _is_job_posting(node):
                continue

            lines = [
                f'{label}: {_plain(node[field])}'
                for field, label in JOB_FIELDS
                if node.get(field)
            ]

            company = _named(node.get('hiringOrganization'))
            if company:
                lines.append(f'Empresa: {company}')

            place = _named(node.get('jobLocation'))
            if place:
                lines.append(f'Local: {place}')

            description = _plain(node.get('description'))
            if description:
                lines.append(f'\n{description}')

            if lines:
                return lines

    return []


def _inner_text(page: object, selector: str) -> str:
    """The rendered text of one container, or nothing.

    Everything is suppressed on purpose and none of it is a failed fetch: a
    selector that matches nothing, a node detached while the page was still
    rendering, an engine that dislikes the query. The caller tries the next
    container, and `body` is the floor.
    """
    with contextlib.suppress(Exception):
        found = page.query_selector(selector)  # type: ignore[attr-defined]

        if found is not None:
            return found.inner_text() or ''

    return ''


def _tidy(text: str, limit: int) -> str:
    cleaned = _BLANK_RUN.sub('\n\n', _TRAILING_SPACE.sub('\n', text.replace('\r', '')))

    return cleaned.strip()[:limit]


class PlaywrightPageFetcher:
    """Drives headless Chromium. Implements ``PageFetcher``.

    A browser is started per fetch and thrown away. That is slower than keeping
    one warm, and it is the right trade here: a long-lived browser accumulates
    the state of every page it has visited -- cookies, service workers, storage
    -- and this one visits addresses chosen by strangers. A fresh context per
    fetch is the cheapest way to be sure one link cannot read what another left
    behind.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        timeout_ms: int = 20000,
        max_characters: int = 20000,
        browser_channel: str = '',
        executable_path: str = '',
        concurrency: int = 4,
    ) -> None:
        self._enabled = enabled
        self._timeout_ms = timeout_ms
        self._max_characters = max_characters
        self._channel = browser_channel
        self._executable_path = executable_path

        # How many browsers this process will run at once. See `fetch`, and
        # `scrape_concurrency` in the settings for how the number was chosen.
        # Floored at one: a semaphore of zero is a fetcher that never fetches,
        # and a misconfiguration should cost throughput rather than the feature.
        self._slots = threading.BoundedSemaphore(max(1, concurrency))

    def is_available(self) -> bool:
        if not self._enabled:
            return False

        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            return False

        return True

    def fetch(self, url: str) -> FetchedPage:
        # Raises before a browser is started when the address is refused: there
        # is no reason to pay for a launch to then not navigate.
        target = addresses.check(url)

        if not self.is_available():
            raise FetchingUnavailable(
                'This server has no browser installed to open links. '
                'Paste the posting text instead.'
            )

        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        # One slot per browser, held for the launch and the navigation.
        #
        # The server answers requests on threads, and this is the only route
        # that costs hundreds of megabytes to serve. Unbounded, eight people
        # pasting links at the same moment was eight Chromiums in one container,
        # and the failure was the kernel choosing a process rather than anything
        # this code could report. Bounded, the ninth waits for a slot -- which
        # is a slower answer, and an answer.
        #
        # Taken here rather than around the whole method so the checks above it
        # -- a refused address, a server with no browser -- still fail
        # immediately instead of queueing for a slot they will not use.
        try:
            with self._slots:
                return self._launch(target)
        except PlaywrightTimeout as failure:
            raise PageUnreachable(
                'That page took too long to load. Try again, '
                'or paste the posting text.'
            ) from failure
        except AddressNotAllowed:
            raise
        except PlaywrightError as failure:
            log.warning('Could not open %s: %s', target, failure)

            raise PageUnreachable(
                'Could not open that page. Check the address, '
                'or paste the posting text.'
            ) from failure

    def _launch(self, target: str) -> FetchedPage:
        """Start a browser, read the page, and shut it down again.

        Separate from ``fetch`` so the slot, the error translation and the
        launch are three things rather than one paragraph -- and so a test can
        count how many of these run at once without starting a Chromium.
        """
        from playwright.sync_api import sync_playwright

        launch: dict[str, object] = {'headless': True}
        if self._channel:
            launch['channel'] = self._channel
        if self._executable_path:
            launch['executable_path'] = self._executable_path

        with sync_playwright() as driver:
            browser = driver.chromium.launch(**launch)  # type: ignore[arg-type]

            try:
                return self._read(browser, target)
            finally:
                browser.close()

    def _read(self, browser: object, target: str) -> FetchedPage:
        context = browser.new_context(  # type: ignore[attr-defined]
            user_agent=USER_AGENT,
            viewport={'width': 1280, 'height': 1600},
            locale='pt-BR',
            java_script_enabled=True,
        )
        context.set_default_timeout(self._timeout_ms)

        refused: list[str] = []

        def gate(route: object, request: object) -> None:
            """Every request the page makes, checked before it is allowed out."""
            wanted = request.url  # type: ignore[attr-defined]

            if request.resource_type in BLOCKED_RESOURCES:  # type: ignore[attr-defined]
                route.abort()  # type: ignore[attr-defined]

                return

            if not addresses.is_allowed(wanted):
                # Recorded rather than raised: this runs on Playwright's own
                # thread, where an exception is swallowed into a warning. The
                # navigation is aborted and the list is read back afterwards.
                refused.append(wanted)
                route.abort()  # type: ignore[attr-defined]

                return

            route.continue_()  # type: ignore[attr-defined]

        context.route('**/*', gate)
        page = context.new_page()

        try:
            page.goto(target, wait_until='domcontentloaded', timeout=self._timeout_ms)
            # The advert often arrives after the document does. A short settle
            # rather than a fixed sleep, and a swallowed timeout: a page that
            # never goes quiet -- an analytics beacon on a loop, a chat widget
            # polling -- has usually rendered its text long before.
            with contextlib.suppress(Exception):
                page.wait_for_load_state('networkidle', timeout=min(5000, self._timeout_ms))

            title = (page.title() or '').strip()
            text = self._text_of(page)
            published = self._published_by(page)
            final_url = page.url or target
        finally:
            context.close()

        if refused and not text.strip():
            # The only case worth reporting as a refusal: the page went nowhere
            # *because* a hop was blocked. A blocked tracker on a page that
            # rendered fine is not the person's problem.
            raise AddressNotAllowed(
                'That address redirected to somewhere off the public internet, '
                'so it was not opened.'
            )

        if not addresses.is_allowed(final_url):
            raise AddressNotAllowed(
                'That address ended up somewhere off the public internet.'
            )

        page_text = _tidy(text, self._max_characters)

        if not page_text and not published:
            raise PageUnreachable(
                'That page opened with no text at all — usually a login, a captcha '
                'or an advert that did not load. Paste the posting text instead.'
            )

        return FetchedPage(
            url=target,
            final_url=final_url,
            title=title,
            text=page_text,
            published=published,
        )

    def _published_by(self, page: object) -> str:
        """What the page says about itself: Open Graph, then any JobPosting.

        Both suppressed as one: a page that redirects a moment after it loads
        destroys the execution context mid-read, and losing the metadata is not
        losing the fetch.
        """
        lines: list[str] = []

        with contextlib.suppress(Exception):
            for prop in META_PROPERTIES:
                value = page.evaluate(  # type: ignore[attr-defined]
                    "name => { const tag = document.querySelector("
                    "`meta[property='${name}'], meta[name='${name}']`);"
                    " return tag ? tag.content : ''; }",
                    prop,
                )
                if value and str(value).strip():
                    lines.append(f'{prop}: {_plain(value)}')

        with contextlib.suppress(Exception):
            blobs = page.evaluate(  # type: ignore[attr-defined]
                "() => [...document.querySelectorAll("
                "'script[type=\"application/ld+json\"]')].map(tag => tag.textContent || '')"
            )
            lines.extend(_job_posting(list(blobs or [])))

        return '\n'.join(lines)[:MAX_PUBLISHED_CHARACTERS].strip()

    def _text_of(self, page: object) -> str:
        """The rendered text, from the narrowest container that has any."""
        for selector in CONTENT_SELECTORS:
            text = _inner_text(page, selector)

            # A container with a line or two in it is a breadcrumb, not the
            # advert; keep walking out to a wider one.
            if len(text.strip()) > MIN_CONTAINER_CHARACTERS:
                return text

        return _inner_text(page, 'body')


class NoPageFetcher:
    """What an instance with scraping switched off uses. Implements ``PageFetcher``.

    A null object rather than ``None``, so the use case has one shape to call and
    the page's "can this deployment open links" question has one honest answer.
    """

    def is_available(self) -> bool:
        return False

    def fetch(self, url: str) -> FetchedPage:
        raise FetchingUnavailable(
            'Opening links is switched off on this server. Paste the posting text.'
        )


__all__ = [
    'BLOCKED_RESOURCES',
    'MAX_PUBLISHED_CHARACTERS',
    'META_PROPERTIES',
    'NoPageFetcher',
    'PlaywrightPageFetcher',
    'USER_AGENT',
]
