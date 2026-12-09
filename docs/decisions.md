# Decisions worth explaining

**Why the AI returns data and not LaTeX.** A model writing raw LaTeX gets an
escape wrong, forgets to close an environment, and brings the compilation down
for a reason that has nothing to do with the content. Returning data, the worst
case is an empty field.

**Why a chain of models.** Depending on one is not realistic: free-tier Gemini
answers 503 at busy hours, a Bedrock family can run out of quota. Each stumble
drops one link, not the request. Claude and Nova sit behind the same vendor — that
protects against quota, not against Bedrock going down, which is why Gemini
closes the chain elsewhere.

**Why raw httpx on Bedrock instead of the Anthropic SDK.** The key here is a
Bedrock API key (bearer, `ABSK...`), and the SDK's Bedrock clients authenticate
with AWS credentials (SigV4). Against the Anthropic API directly the right call
would be `anthropic.Anthropic()`; against Bedrock with a bearer key, it is the
Converse API over HTTP — the same body for every model family.

**Why there are two queues.** `QUEUE_BACKEND=thread` runs generations in the web
process: nothing to install, and the work dies with a restart. That is right on a
laptop and wrong behind a deploy, which is what `celery` is for. See
[The queue](queue.md#the-queue).

**Why the Gemini key travels in a header.** httpx puts the whole URL in the error
it raises, and that message reaches the log and the resume's error field. With the
key in `?key=`, a 503 from Gemini wrote the credential out in clear text.

**Why mapping fields are read by subscript in the template.** Jinja resolves a
dot as an attribute first and only then as a key, so on a dict any name a mapping
method already claims wins. The skills field used to be called `items`, and the
Technical Skills section rendered `<built-in method items of dict object>` — and
compiled cleanly while doing it.

**Why the resume is drawn by the application and not by the browser.** An
`<iframe>` of a PDF is the browser's own viewer: a dark stage, a toolbar nobody
asked for, and no way to put anything beside a particular line of a particular
page. The frontend renders the pages with `pdf.js` onto canvases on its own
white ground, which also hands it the page's text layer — and that is what
turns "this note is about the summary" into a y coordinate, so the model's
reasons sit in the margin beside the lines they explain with an arrow pointing
at them.

Those reasons are `annotations` on the resume content: the selection model is
asked, in the same call that writes the resume, for up to five notes tying a
choice to a section, with the posting's own words that the choice answers. They
are commentary, not content — the fidelity check leaves them alone, because a
note makes no claim about the candidate. A note whose quote cannot be found in
the text layer falls back to its section heading, then to a card under the page:
every step degrades into a list rather than into an arrow pointing at the wrong
line.

**Why translation is a second call to a smaller model.** A resume and a reading
are written once, in one language, by the chain that is good at writing. Saying
them again in the other two is a different job, and it goes to the cheap chain
with a prompt of its own — see
[`translate.py`](../app/application/translate.py), which is mostly the argument for
that split.

It was one prompt first: the reading was asked for in all three languages at
once. Two things went wrong. The prose drifted between the versions, because a
model writing the same judgement three times is not writing the same judgement.
And when one language came back short there was no way to ask again for just
that one — the whole answer had to be bought again, on the most expensive link
in the chain.

Split, the good model writes one document well and the cheap one repeats it. A
translation that fails is a language that is missing: retryable on its own, and
never a generation that broke.

The payload travels as a numbered list of strings rather than as the object
again. A model asked to reproduce a nested shape *while* translating it will
occasionally rename a key or drop a field, and a document with a missing section
is worse than a clumsy sentence — so if the count does not come back, nothing is
replaced. Dates, links, company and technology names are skipped outright: a
period that returns as "março 2025 – atual" is a resume lying about its own
formatting.

**Where the translations live.** `job_insights.readings` holds the reading per
language, keyed by code, and `job_insights.language` names which of them is the
original rather than a copy. Resumes get a table — `resume_translations`, one
row per resume per language, holding the translated content *and* the LaTeX
rendered from it, because a PDF in Spanish is a different document and
rendering it from stored source costs no model call. A table rather than a
column because a translation is written after the resume is finished, can fail
on its own and can be retried on its own: all three are properties of a row.

`GET /api/resumes/{id}?language=es` and `….pdf?language=es` pick one. A language
with no translation answers with the original rather than a 404 — the document
exists, and refusing to show it because it is not in Spanish yet would be
absurd.

**Why a posting is read before it is answered.** Generating costs a credit, and
the thing worth knowing before spending one is whether this vacancy is worth
answering: what the role actually is and what it pays. So
`POST /api/postings/reading` makes one call to the *cheap* chain —
Nova Lite first, the same price-ordered chain the posting gate uses, argued in
[`llm/factory.py`](../app/infrastructure/llm/factory.py) — and the frontend will
not unlock the generate button until that reading has arrived. A summary and a
pay range do not need Haiku's judgement; the resume does.

How well the profile fits is no longer part of that reading. It used to be — a
score out of ten, a sentence, strengths and gaps — which put the profile into a
prompt on the cheapest chain while somebody was still pasting an advert.
Migration `0008_reading_reads_the_advert` dropped those columns; the comparison
is made by the generation, the call a credit pays for, and stored in
`resumes.content`.

The reading is stored rather than recomputed. The call costs money, the answer
is not deterministic, and the number somebody decided on should not quietly
change between being read and being acted on. Nothing in it reaches the resume:
the generator gets the posting text, as it always did, and can still only claim
what the profile backs — a vacancy this reading describes is not a job the
resume may say was held.

A pay range is either quoted from the posting or estimated by the model, and
`pay_is_stated` says which. A page that draws both the same way is presenting a
guess as a fact.

The gaps ride on the generation, not on this reading (the `read` node of the
selection graph writes them): what the posting asks for that the profile
does not show, each with a sentence on why *that* one is worth learning for
*this* profile — what it builds on and what it opens. The reason is the useful
half; a list of missing words is a list anybody could write. Each one can be
sent to the roadmap unlearned, which is the honest place for it: the roadmap is
a plan and is never given to the generator, so a skill added there cannot come
back as a claim on a resume.

**Why the layouts live in a table and the templates live in files.** The
`.tex.j2` files stay in the repository, where a diff can read them and a review
can argue with them — they render somebody's resume. What is in
`resume_models` is the catalogue: which of them are offered, in what order,
under what name, so a layout can be retired or a blurb reworded without a
deploy. Three of the five are one shared body under different preambles; two —
`banner` and `sidebar` — rearrange the page rather than restyle it, so they
carry their own body. Every one of them is compiled to a real PDF in the test
suite, because a preamble is exactly the kind of file where a missing brace
passes every string assertion and then fails on the machine that matters.

**Why the roadmap is not part of the profile's material.** The roadmap says what
somebody is learning, so it names skills they do not have yet — which is exactly
the list a resume may not be built from. It lives in its own table
(`profile_roadmap`), it is read by its page and by the API that serves it, and it
is absent from both `material()` and `raw()`: the first is what the prompt
receives, the second is what the fidelity check compares against. A plan cannot
become a claim if the two things that could claim it never see it.

**What closing an account deletes, and what it keeps.** Resumes, ledger
movements, purchases, posting readings **and the profile** are deleted: those
rows are about the person. Model calls are not — they are what a vendor charged
this deployment *and* who caused it, so the owner is cleared and the token
counts stay, which answers the deletion without making last month's costs
disagree with themselves. The profile used to be on the "keeps" side of that
line, and the argument was that there is one per deployment; that stopped being
true the day the profile tables grew an owner, and what was left behind was a
name, an address, a telephone number and every employer. See
[`close_account.py`](../app/application/close_account.py), which is mostly the
argument for that split.

**Why the `.tex` is stored.** The compilation folder is swept after a day. An
older resume is recompiled from its `.tex`, which costs no model call and gives an
identical result, because the model was never part of that step.
