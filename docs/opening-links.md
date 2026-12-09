# Opening the link

> How a pasted URL becomes the text of a posting, and why that is the one place this server fetches an address somebody else chose.

The generate page asks for a URL before it asks for anything else, because the
URL is what somebody already has. Two steps answer it.

**A browser, not an HTTP client.** Every board this is aimed at renders the
advert client-side: fetching the document for a Greenhouse, Lever or Gupy
posting returns a shell with an empty `<div id="root">`, and the requirements
only exist after a script has run. So `PlaywrightPageFetcher` drives Chromium,
blocks images, fonts, media and stylesheets before they are downloaded — none of
them can hold the words of an advert — and reports what it found. It makes no
judgement about it, because a browser cannot tell a real posting from a login
wall, and one that guessed would guess where a wrong answer is most expensive.

**And it reads two things, because on the sites that matter only one of them
works.** Alongside the rendered body it harvests what the page publishes *about
itself*: the Open Graph tags and any `schema.org` JSON-LD. That is not a
nicety — it is the difference between working and not on the single most common
source of job links.

LinkedIn is the case that proved it. A signed-out visitor is shown "sign in to
continue", so the rendered body is a login screen and the classifier correctly
reported one. The same page ships a `JobPosting` block with **6026 characters of
description** in it, because that is what LinkedIn's own link previews and
Google's index are built from. Measured on a live posting: 13,759 characters of
rendered text, 5,446 of published metadata, and the advert only whole in the
second. The two travel separately as `FetchedPage.text` and
`FetchedPage.published`, both go to the classifier labelled apart, and the
prompt says in as many words not to answer false merely because the rendered
half says "sign in".

**Then a cheap model, and this one fails closed.** The posting gate in front of a
generation fails *open* — text a person pasted is text they were looking at, and
a classifier outage must not refuse paying work. Their judgement is the warrant.
Nothing here has that warrant: a browser pointed at an address comes back just as
confidently from a list of eighty vacancies, a cookie notice, an expired posting
and a 404. So no answer means no import, and the cost of being wrong that way is
somebody pasting the text, which they could always do. The other way it is a
resume tailored against a cookie banner, paid for with a credit.

It refuses three times, and the third is the one that matters:

1. the model has to say yes, and say what the page is if not;
2. what it hands back has to be long enough to be an advert at all;
3. **what it hands back has to actually be on the page.** Asked to copy an advert
   out of a page that has none, a model will sometimes write a plausible one
   instead — the same failure the fidelity check exists for downstream, arriving
   one step earlier. Comparing the distinct words it returned against the words
   the browser saw catches an invention and a translation both, and costs
   nothing. The floor is 80%: a real copy that drops navigation and reflows a
   bulleted list passes comfortably, and an advert written from scratch overlaps
   at well under half.

   The comparison is against the rendered text **and** the published metadata
   together. Against the body alone it would refuse exactly the extraction the
   harvesting exists to make: an advert lifted out of a `JobPosting` block is a
   faithful copy of the page even though none of its words were ever rendered.

The page text is untrusted input in the strongest sense — a document a stranger
chose, which can contain a paragraph addressed to the model reading it next. It
travels behind a fence, described as data to be classified, and the answer is
constrained to a schema rather than read out of prose. Step 3 is the backstop:
a page that talks a model into saying "yes" has still not put an advert on
itself.

### Which addresses it will open

This is the only place in the application that makes an outbound request to
somewhere a user chose, which makes it the only place server-side request forgery
is possible. The rule lives in
[`app/infrastructure/scraping/addresses.py`](../app/infrastructure/scraping/addresses.py)
and is applied on every hop:

- **two schemes**, http and https, and only their own ports;
- **no credentials in the URL** — the only reason to put them there is to have
  this server present them to something;
- **a hostname that resolves only to public addresses.** Every address it
  resolves to, not any: a name with one public A record and one pointing at
  `10.0.0.5` can reach the private one.

Resolution rather than a hostname check, because `localhost` is not the attack.
The attack is an ordinary-looking name the attacker controls that answers
`127.0.0.1`, or the address of a database in the same VPC — and above all
`169.254.169.254`, which on EC2, GCP and Azure hands the instance's credentials
to whoever asks, and "whoever asks" would be this server. Only resolving the name
and looking at the answers catches those. The check runs before navigating and
again on every request the page makes, through Playwright's route handler, which
is what covers a redirect: a shortener resolves publicly and then sends the
browser somewhere internal.

**What this does not close, stated plainly.** DNS rebinding. The name is resolved
here and Chromium resolves it again when it navigates, and a server answering
differently between those two moments gets the second answer. Closing it properly
means pinning the resolved address for the connection, which Playwright does not
expose. What is left is the per-request check and the browser's own sandbox. That
is a mitigation, not a proof, and it is written down because the alternative is
believing the check is stronger than it is.

The whole feature is optional. Without the `scrape` extra and the browser
binary, `link_import_available` on the profile is false, the page asks for the
pasted text, and nothing else changes.

## Running without the browser

The image already carries Playwright and Chromium — that is the expensive layer
in it, and the comment above the line in the `Dockerfile` says how to drop it
for a deployment that would rather ask people to paste. Without the browser
`link_import_available` is false and the page asks for the text, which is what
it did before the feature existed. See [Opening the
link](#opening-the-link).

LaTeX is in the image too, for the same reason: the worker is the process that
compiles. Without a compiler, content is still chosen and the `.tex` is
stored — the page says so up front.
