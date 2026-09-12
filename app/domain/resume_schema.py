"""The shape of a resume, in one place.

This module exists to kill a concrete problem: the response format used to be
described in prose at the end of the prompt, and every provider had its own way
of almost complying. Answers came back fenced in ```json, or with a sentence
before the object, or with ``bullets`` as a string instead of a list, and the
parser had to guess.

The format is now a JSON Schema, delivered over the protocol:

- on Bedrock, as the input of a tool the model is required to call, so what
  comes back is already an object, validated against the schema by Bedrock;
- on Gemini, as ``responseSchema``, which is its equivalent mechanism.

The prompt still explains what to do and what not to invent; what it no longer
does is draw braces and quotes.
"""

from __future__ import annotations

from typing import Any

#: Name of the tool the model calls to hand the resume over. It shows up in
#: Bedrock's response, so it is worth keeping readable: it is what a log shows.
#:
#: It is also the *default* rather than the only one. A schema may name itself
#: with ``title`` and ``description``, and the Bedrock adapter reads those --
#: which is what stops every structured call in the application from arriving at
#: the provider announcing itself as ``build_resume``. A classification is not a
#: resume, and a log that says it is makes the cheap call and the expensive one
#: indistinguishable.
TOOL_NAME = 'build_resume'

TOOL_DESCRIPTION = (
    'Hands over the resume chosen for the job posting. Call this tool once, with the '
    'final content; do not write the resume as free text.'
)


def tool_of(schema: dict[str, Any]) -> tuple[str, str]:
    """What to call the tool for this schema, and how to describe it."""
    return (
        str(schema.get('title') or TOOL_NAME),
        str(schema.get('description') or TOOL_DESCRIPTION),
    )


def _string_list(description: str, maximum: int) -> dict[str, Any]:
    return {
        'type': 'array',
        'description': description,
        'items': {'type': 'string'},
        'maxItems': maximum,
    }


def _record(fields: dict[str, str], required: list[str]) -> dict[str, Any]:
    return {
        'type': 'object',
        'properties': {name: {'type': 'string', 'description': text} for name, text in fields.items()},
        'required': required,
    }


#: Why a resume is asked for in two calls rather than one.
#:
#: A resume and a reading of how it fits are different jobs that happen to share
#: a profile and a posting. They used to be one call against one schema, and the
#: page paid for it. Look at what the two halves ask for: `gaps` wants twelve
#: entries with a sentence each, `tips` six answers of three sentences,
#: `coverage` and `match_parts` ten more numbers with notes beside them, and all
#: of those are required. The page's own fields were optional, with ceilings
#: phrased as "at most". Asked for all of it at once, a model finishes what it
#: must and economises on what it may.
#:
#: What that looked like in production: a four year career with four jobs, five
#: projects and six skill families came back as two jobs, three bullets and four
#: technologies, while the advisory half was complete. Nothing was wrong with the
#: model and nothing was wrong with the material. The page was simply the cheap
#: half of a prompt that asked for too much.
#:
#: So each half is asked for on its own, with its own schema and its own
#: attention. `resume_schema` remains the union of the two, which is what the
#: single-call path and the tests that predate the split hold on to.


def _page_properties() -> dict[str, Any]:
    """The resume itself: what is printed, and the notes on why it reads so.

    The size limits live here and not only in the prompt, because here they are
    enforced. They are ceilings on what two pages can hold. They are not targets,
    and they are not permission to prune: whether a record appears at all is
    settled by the retention rule in the prompt, and relevance decides only how
    much room it gets once it is there.

    Spoken languages are absent on purpose. They are not a choice, they are
    fixed profile data; routing them through the model only created a chance for
    it to rewrite "Portuguese: Native" -- and one more line for the fidelity
    check to police afterwards.
    """
    return {
        'title': {
            'type': 'string',
            'description': 'The line under the name, tuned to the posting.',
        },
        'summary': {
            'type': 'string',
            'description': (
                'Three or four lines, implied first person, without "I". It has to '
                'carry how long this person has been working and at what level, '
                'because that is the one fact a reader looks for first and the one '
                'nothing else on the page states outright.'
            ),
        },
        'skills': {
            'type': 'array',
            'description': (
                'EVERY skill family in the material, ordered with the ones this '
                'posting asks for first. Not a selection: a family the posting is '
                'silent about is still something this person can do, and a backend '
                'engineer whose resume lists four technologies reads as a beginner. '
                'The posting decides the order of the families and of the '
                'technologies inside each one. It does not decide which exist.'
            ),
            'maxItems': 8,
            'items': _record(
                {
                    'label': 'Family name, exactly as it appears in the material.',
                    'technologies': (
                        "The family's skills, comma separated. Every one the material "
                        'lists for it, most relevant to this posting first.'
                    ),
                },
                ['label', 'technologies'],
            ),
        },
        'experience': {
            'type': 'array',
            'description': (
                'Every job in the material, most relevant to this posting first. A '
                'job left off a resume is a hole a reader has to ask about. '
                'Relevance decides the order and how many bullets each one gets, '
                'never whether it appears. 6 is the ceiling of what two pages hold, '
                'not a shortlist to fill.'
            ),
            'maxItems': 6,
            'items': {
                'type': 'object',
                'properties': {
                    'role': {'type': 'string', 'description': 'Company | Role (arrangement).'},
                    'period': {'type': 'string', 'description': 'Copied from the material, unchanged.'},
                    'bullets': _string_list(
                        'Each bullet opens with an action verb and closes on the outcome. '
                        'Three or four for the jobs that answer this posting, one or two '
                        'for the rest, and never none: a role with no bullet under it is '
                        'a line of dates.',
                        4,
                    ),
                },
                'required': ['role', 'period', 'bullets'],
            },
        },
        'projects': {
            'type': 'array',
            'description': (
                'The projects from the material, strongest and most relevant first, '
                'up to 4. This is where a career shows range, so a project is left '
                'out only when the page is full, never because the posting did not '
                'name what it is built with.'
            ),
            'maxItems': 4,
            'items': {
                'type': 'object',
                'properties': {
                    'name': {'type': 'string', 'description': 'Name | short subtitle.'},
                    'period': {'type': 'string'},
                    'link': {'type': 'string', 'description': 'The URL from the material, or empty.'},
                    'bullets': _string_list(
                        'What the project solves, in numbers where there are any.', 4
                    ),
                },
                'required': ['name', 'period', 'bullets'],
            },
        },
        'education': {
            'type': 'array',
            'description': 'Every entry in the material. Facts, not choices.',
            'maxItems': 5,
            'items': _record(
                {'course': '', 'institution': '', 'period': ''},
                ['course', 'institution', 'period'],
            ),
        },
        'certificates': {
            'type': 'array',
            'description': (
                'Every certificate in the material, the ones this posting asks about '
                'first. They are cheap lines and each is a thing somebody finished.'
            ),
            'maxItems': 8,
            'items': _record(
                {'name': '', 'institution': '', 'period': ''},
                ['name', 'institution', 'period'],
            ),
        },
        'rationale': {
            'type': 'string',
            'description': (
                'Two or three sentences: what you put first, what you compressed, '
                'and why. Written about ordering and emphasis, because that is what '
                'you are deciding. If something genuinely did not fit the page, say '
                'so here.'
            ),
        },
        'annotations': {
            'type': 'array',
            'description': (
                'Up to five notes on the page you just wrote, each about one section. '
                'They are shown beside the finished resume, next to the part they are '
                'about, so somebody can see why it reads the way it does before sending '
                'it. Explain the choice; do not restate the content.'
            ),
            'maxItems': 5,
            'items': {
                'type': 'object',
                'properties': {
                    'section': {
                        'type': 'string',
                        'description': (
                            'Which section the note is about: summary, skills, experience, '
                            'projects, education or certificates.'
                        ),
                    },
                    'anchor': {
                        'type': 'string',
                        'description': (
                            'A short exact quote from what you wrote in that section, under '
                            '60 characters, so the page can point at the right line. Copy it '
                            'character for character or leave it empty.'
                        ),
                    },
                    'keywords': _string_list(
                        'The words from the posting this choice answers, as the posting '
                        'writes them.',
                        5,
                    ),
                    'note': {
                        'type': 'string',
                        'description': (
                            'One or two sentences: why this was chosen, and why it answers '
                            'the posting. Written to the candidate.'
                        ),
                    },
                },
                'required': ['section', 'note'],
            },
        },
    }


def _read_properties() -> dict[str, Any]:
    """The judgement around the page: how it fits, what is missing, what to do.

    None of this is printed on the resume. It is read on the screen the resume
    arrives on, and nothing in it may change a word of the page -- which is the
    other half of why it is a separate call. Two jobs sharing an output budget
    is one job starving the other; two jobs sharing a prompt is also one of them
    quietly editing the other.
    """
    return {
        'match_score': {
            'type': 'integer',
            'description': (
                'How well the profile you were given fits this posting, 0 to 10. Judge '
                'against that profile and not against an ideal candidate: 10 is "this '
                'profile is what the posting asks for", 5 is "half of it", 0 is "a '
                'different field". The application recomputes this from `match_parts` '
                'and only falls back to your number when those are missing, so spend '
                'the judgement there.'
            ),
        },
        'match_parts': {
            'type': 'array',
            'description': (
                'The same judgement, split four ways. Exactly these four `part` values, '
                'each once: `skills`, `experience`, `profile`, `edge`.\n'
                '\n'
                '  skills      the tools, languages and practices the posting names.\n'
                '  experience  the work history: scope, responsibility, years.\n'
                '  profile     how the person fits the shape of the role and the team '
                'the posting describes.\n'
                '  edge        the nice-to-haves. What the posting calls preferred, '
                'desirable, a plus, a bonus.\n'
                '\n'
                'Weigh each one on its own, against the profile you were given. A low '
                '`edge` is not a bad candidate: it is a candidate without the optional '
                'extras, which is most candidates. The application weighs these into '
                'the headline itself, and it weighs `edge` least on purpose.'
            ),
            'minItems': 4,
            'maxItems': 4,
            'items': {
                'type': 'object',
                'properties': {
                    'part': {
                        'type': 'string',
                        'enum': ['skills', 'experience', 'profile', 'edge'],
                    },
                    'score': {
                        'type': 'integer',
                        'description': (
                            '0 to 10 for that part alone. Judge it against the profile '
                            'you were given, not against an ideal candidate.'
                        ),
                        'minimum': 0,
                        'maximum': 10,
                    },
                    'note': {
                        'type': 'string',
                        'description': (
                            'At most twelve words on why that number, written to the '
                            'person reading it and in the language of the resume. It '
                            'is printed under a small ring, so '
                            '"Cobre o back-end, falta observabilidade" fits and a '
                            'sentence does not.'
                        ),
                        'maxLength': 70,
                    },
                },
                'required': ['part', 'score', 'note'],
            },
        },
        'match_summary': {
            'type': 'string',
            'description': (
                'One sentence saying why that score, in the language of the resume.'
            ),
        },
        'strengths': {
            'type': 'array',
            'description': (
                'Up to four things in the profile this posting asks for. ONE THING '
                'EACH, at most twelve words: a technology, a responsibility, a number '
                'of years. Never a dump of every skill in the profile. No numbering '
                'and no bullet characters, the page draws the list, so "(1) Python" '
                'arrives on screen as "(1) Python".'
            ),
            'maxItems': 4,
            'items': {'type': 'string', 'maxLength': 90},
        },
        'gaps': {
            'type': 'array',
            'description': (
                'Every named thing the posting asks for that the profile does not '
                'show, up to twelve. Named, not softened: this is the list somebody '
                'acts on, and it feeds a learning roadmap. Go through the posting and '
                'list each one separately, every tool, platform, certification, '
                'integration and domain it names. A posting mentioning Gong, Guru, '
                'DocuSign, Salesforce Flow and two certifications has six gaps, not '
                'two certifications and "some CRM tooling". Do not stop early when '
                'there are more: a short list reads as "you are nearly there", which '
                'is a lie when the posting names a dozen.\n'
                '\n'
                'ANYWHERE IN THE PROFILE COUNTS. A technology named in a project\'s '
                'technology list is in the profile. It does not have to appear under '
                'skills, and it does not have to have a paragraph about it. If the '
                'word is there, it is not a gap, say it is thin under `weight` if you '
                'must, but do not put it on this list. Somebody reading "you are '
                'missing Terraform" about a CV that names Terraform stops trusting '
                'every other line on the page.\n'
                '\n'
                'Lead with what can be learned. This list is read by somebody deciding '
                'what to do this month, and half of it being things that take a degree '
                'or five more years makes the other half unreadable. Put the `skill` '
                'items first and let them be the bulk of it.'
            ),
            'maxItems': 12,
            'items': {
                'type': 'object',
                'properties': {
                    'skill': {
                        'type': 'string',
                        'description': (
                            'ONE missing skill, named as the posting names it, at most '
                            'six words. One per item: "HubSpot" and "Salesforce" are '
                            'two gaps, not one called "HubSpot and Salesforce '
                            'integrations". Copied verbatim, "Salesforce Platform '
                            'Developer I" is a certification, not a phrase to reword.'
                        ),
                        'maxLength': 60,
                    },
                    'why': {
                        'type': 'string',
                        'description': (
                            'One sentence on why this one is worth learning, written '
                            'TO the person reading it, in the second person. Name '
                            'something concrete from THEIR OWN profile that it builds '
                            'on, and what it would open up: "voce ja usa Salesforce '
                            'todo dia, e o Gong senta em cima dele", not "o perfil usa '
                            'Salesforce". Say "seu", "voce", "your", "you". Never "the '
                            'profile", "the candidate", "o perfil" or "o candidato": '
                            'they are the one holding the page, and writing about them '
                            'in the third person reads as a report filed on somebody '
                            'else.\n'
                            '\n'
                            'It has to be specific enough that it could not be said '
                            'about anybody else. "Is required for the role and is not in '
                            'your profile" is FORBIDDEN: that is the definition of a '
                            'gap, not a reason, and this list already says it about '
                            'every item on it. A definition of the technology is equally '
                            'useless.'
                        ),
                    },
                    'kind': {
                        'type': 'string',
                        'description': (
                            'What kind of thing this is, which decides how the page '
                            'draws it and whether it can go on a learning roadmap.\n'
                            '\n'
                            '  skill       something that can be learned and shown: a '
                            'tool, a language, a framework, a practice. Terraform, '
                            'Kubernetes, GraphQL, writing tests.\n'
                            '  credential  a certification or a degree. Earned on '
                            "somebody else's schedule.\n"
                            '  exposure    time or a setting: years of seniority, an '
                            'industry, "startup experience", "healthcare domain". Not '
                            'something anybody can go and do this month.\n'
                            '\n'
                            'Be honest about which is which, a `skill` mislabelled '
                            'as `exposure` is a thing somebody could have done and was '
                            'told not to bother with.'
                        ),
                        'enum': ['skill', 'credential', 'exposure'],
                    },
                },
                'required': ['skill', 'kind'],
            },
        },
        'coverage': {
            'type': 'array',
            'description': (
                'The four to six areas this posting is really about, each scored twice: '
                'how hard the POSTING leans on it, and how much the CANDIDATE PROFILE '
                'shows of it. Drawn as two outlines over each other beside the finished '
                'page, so it only says something where the two disagree, six areas '
                'scored 8 and 8 is a shape with nothing in it. Take the areas from the '
                'posting itself, not from a fixed list: a Salesforce admin role has '
                '"Sales Cloud", "Automation", "Reporting", "Integrations", not "hard '
                'skills" and "soft skills".'
            ),
            'minItems': 4,
            'maxItems': 6,
            'items': {
                'type': 'object',
                'properties': {
                    'area': {
                        'type': 'string',
                        'description': (
                            'The area, at most three words, in the language of the '
                            'resume. It is printed around a small chart, so '
                            '"Integrations" fits and "Experience with integration '
                            'tooling" does not.'
                        ),
                        'maxLength': 28,
                    },
                    'required': {
                        'type': 'integer',
                        'description': (
                            'How hard the posting leans on that area, 0 to 10. 10 is '
                            '"the job is this"; 3 is "mentioned once as a nice to have".'
                        ),
                    },
                    'covered': {
                        'type': 'integer',
                        'description': (
                            'How much the profile shows of that area, 0 to 10, judged '
                            'against the material you were given and not against an '
                            'ideal candidate. 0 is "nothing in the profile touches this".'
                        ),
                    },
                },
                'required': ['area', 'required', 'covered'],
            },
        },
        'odds': {
            'type': 'integer',
            'description': (
                'The chance the person reading this is called for an interview off THIS '
                'resume for THIS posting, 0 to 100. Not the same judgement as '
                '`match_score`: that one asks how well the page answers the advert, '
                'this one asks what happens when it lands on a pile with everybody '
                "else's. Weigh the must-haves that are missing, the seniority "
                'distance, and how many people plausibly clear the bar for a posting '
                'like this one. Be honest rather than kind: a perfect answer to a '
                'posting that names two certifications they do not hold '
                'is not 90. Most real applications sit between 15 and 70.'
            ),
            'minimum': 0,
            'maximum': 100,
        },
        'tips': {
            'type': 'array',
            'description': (
                'Between four and six short questions the person reading this would actually '
                'ask before sending this application, each answered. They are printed '
                'above the page as a two-column FAQ. Written for this person and this '
                'posting: what to say in the message that goes with it, which gap to '
                'address first and how, what to expect in a first interview for this '
                'role, whether to apply at all given what is missing. Nothing generic '
                '- "should I tailor my resume?" is a question no reader of this page '
                'needs answered.'
            ),
            'minItems': 4,
            'maxItems': 6,
            'items': {
                'type': 'object',
                'properties': {
                    'question': {
                        'type': 'string',
                        'description': (
                            'The question, as they would ask it, at most '
                            'seventy characters. It is a heading in a narrow column.'
                        ),
                        'maxLength': 90,
                    },
                    'answer': {
                        'type': 'string',
                        'description': (
                            'Two or three sentences answering it, naming something '
                            'concrete from their own profile or from the posting, '
                            'and addressed to them in the second person. Advice that '
                            'would fit anybody else is not an answer.'
                        ),
                    },
                },
                'required': ['question', 'answer'],
            },
        },
    }


#: Without these there is no resume, only an object.
#:
#: `projects` is on the list for the same reason `gaps` is on the one below: it
#: was optional, and optional is what a model reads as permission. A profile
#: with no projects answers with an empty array, which is honest. What is no
#: longer available is leaving the key out because the posting did not ask.
PAGE_REQUIRED = ['title', 'summary', 'skills', 'experience', 'projects', 'rationale']

#: `gaps` and the match fields are required, and that is a fix rather than
#: tidiness. They were optional, which for a model is permission: they are the
#: most expensive fields in this half -- each one needs the whole profile weighed
#: against the whole posting -- so an optional one is the first thing dropped
#: under pressure. The page then drew a match score with an empty column beside
#: it, which is the exact question somebody opens this screen to answer ("what
#: am I missing") going unanswered while the flattering half was shown.
#:
#: An empty `gaps` is still a legal answer, and the honest one when the profile
#: covers the posting. What is not legal is silence.
READ_REQUIRED = [
    'match_score',
    'match_summary',
    # The four parts, for the same reason the two above are required: the
    # headline is computed from them, so an answer without them is an answer
    # that falls back to a number nobody weighted.
    'match_parts',
    # `strengths` for the same reason as `gaps`, and it is the reason the bug
    # was invisible: an absent list and an empty one read identically on the
    # page, so silence was drawn as good news.
    'strengths',
    'gaps',
    # Both are printed above the page rather than under it, so a missing one is
    # a hole at the top of the screen rather than a section that quietly does
    # not appear.
    'odds',
    'tips',
]


def resume_page_schema() -> dict[str, Any]:
    """The resume, on its own."""
    return {
        'type': 'object',
        'title': TOOL_NAME,
        'description': TOOL_DESCRIPTION,
        'properties': _page_properties(),
        'required': list(PAGE_REQUIRED),
    }


def resume_read_schema() -> dict[str, Any]:
    """The reading of the fit, on its own.

    Named apart from the resume so a log, a trace and a bill can tell the two
    calls of one generation from each other. Rolled into one name they would be
    indistinguishable, which is the thing that hid this whole problem.
    """
    return {
        'type': 'object',
        'title': 'read_the_fit',
        'description': (
            'Hands over the judgement that is read around the resume: how well this '
            'profile answers the posting, what is missing, and what to do about it. '
            'Call this tool once. Nothing here is printed on the resume.'
        ),
        'properties': _read_properties(),
        'required': list(READ_REQUIRED),
    }


def resume_schema() -> dict[str, Any]:
    """Both halves at once.

    What the generation asked for before the split, kept whole: a caller that
    wants one call can still make one, and the fields mean the same thing in
    either arrangement.
    """
    return {
        'type': 'object',
        'properties': {**_page_properties(), **_read_properties()},
        'required': [*PAGE_REQUIRED, *READ_REQUIRED],
    }


def to_gemini_dialect(schema: Any) -> Any:
    """The same schema in Gemini's dialect.

    It accepts a subset of OpenAPI: ``maxItems`` is a string there and
    ``additionalProperties`` does not exist. Translating is cheaper than keeping
    two schemas and finding out in production that they drifted apart.
    """
    if isinstance(schema, dict):
        translated = {}

        for key, value in schema.items():
            if key == 'additionalProperties':
                continue

            translated[key] = str(value) if key == 'maxItems' else to_gemini_dialect(value)

        return translated

    if isinstance(schema, list):
        return [to_gemini_dialect(item) for item in schema]

    return schema


#: What the gate is asked. Two fields, and the second one earns its place: a
#: rejection with no reason is a customer told "no" with nothing to act on, and
#: it is also the only way to find out whether the classifier is refusing the
#: right things.
POSTING_GATE_SCHEMA: dict[str, Any] = {
    'title': 'classify_input',
    'description': (
        'Reports whether the text handed over is a job posting. Call this tool once.'
    ),
    'type': 'object',
    'properties': {
        'is_job_posting': {
            'type': 'boolean',
            'description': (
                'True when the text is a job or internship posting -- a role being '
                'advertised, with requirements, responsibilities or a company hiring. '
                'False for anything else: an article, a resume, a question, a product '
                'description, a fragment, or nonsense.'
            ),
        },
        'reason': {
            'type': 'string',
            'description': (
                'One short sentence, in the same language as the text, saying what the '
                'text is. Shown to the person who submitted it when it is refused.'
            ),
        },
    },
    'required': ['is_job_posting', 'reason'],
}


#: The interface's three languages, named for a prompt rather than coded.
#:
#: A model told to answer in "pt" sometimes answers in Portuguese and sometimes
#: in whatever the posting was written in; told to answer in "Brazilian
#: Portuguese" it does the first thing every time.
#: What the cheap model reports about a posting, before a resume is asked for.
#:
#: One language: the one that was asked for. It used to ask for all three at
#: once, and that went wrong in two ways worth remembering — the prose drifted
#: between the versions, and a language that came back short could not be asked
#: for again without buying the other two a second time. Writing is one job and
#: saying it again is another, so the second one is a separate, cheaper call
#: against ``TRANSLATION_SCHEMA``.
#:
#: Every field here is something a person reads on screen rather than something
#: the generator consumes. That is the constraint that shaped it: nothing here
#: reaches the resume, so a wrong guess costs a number somebody can disagree
#: with, not a claim on a document.
#:
#: The pay fields are two numbers and a flag, and the flag is the honest half. A
#: posting that states its range is quoting; a posting that does not is being
#: estimated at, and a page that shows both the same way is lying about which
#: one it has.
POSTING_INSIGHT_SCHEMA: dict[str, Any] = {
    'title': 'read_posting',
    'description': (
        'Reports what a job posting says and how well the candidate profile fits it. '
        'Call this tool once.'
    ),
    'type': 'object',
    'properties': {
        'title': {
            'type': 'string',
            'description': 'The role as advertised, e.g. "Senior Backend Engineer". No company.',
        },
        'company': {
            'type': 'string',
            'description': 'Who is hiring, if the text says. Empty string when it does not.',
        },
        'summary': {
            'type': 'string',
            'description': (
                'Two or three sentences on what the role actually is: the work, the stack, '
                'the seniority. Written for the candidate, in the language asked for.'
            ),
        },
        'seniority': {
            'type': 'string',
            'description': (
                'The seniority in one word or two, in the language asked for. A chip '
                'reading "senior" under a Portuguese heading reads as a bug.'
            ),
        },
        'arrangement': {
            'type': 'string',
            'description': (
                'Remote, hybrid or on-site, in the language asked for. Empty when the '
                'posting is silent.'
            ),
        },
        'pay_low': {
            'type': 'number',
            'description': (
                'Bottom of the pay range, as a number with no currency symbol or '
                'separators. NEVER 0 and never omitted. When the posting states a range, '
                'quote it. When it does not, which is most postings, estimate the '
                'going rate for this role, at this seniority, in this location, and give '
                'that. An estimate you are unsure of is worth more here than nothing: '
                'somebody is deciding whether this vacancy is worth their time, and "no '
                'idea" is the one answer that helps with nothing.'
            ),
        },
        'pay_high': {
            'type': 'number',
            'description': (
                'Top of the range, same units and currency as pay_low. NEVER 0 and never '
                'omitted; see pay_low. If you can only name one number, put it in both.'
            ),
        },
        'pay_currency': {
            'type': 'string',
            'description': (
                'Three-letter code: BRL, USD, EUR. Guess it from where the job is, a '
                'remote role advertised by a US company pays USD unless it says otherwise.'
            ),
        },
        'pay_period': {
            'type': 'string',
            'description': 'What the range is per: month, year, or hour.',
        },
        'pay_is_stated': {
            'type': 'boolean',
            'description': (
                'True only when the posting itself gives the numbers. False when they are '
                'your estimate. This is the field that keeps the estimate honest: the '
                'page prints "approximate" beside a false one, so estimating is not '
                'pretending.'
            ),
        },
    },
    # The pay is required, and that is the fix for a reading that came back
    # saying "the posting does not say, and I did not risk a number". A range is
    # the second thing anybody wants from a vacancy; a blank there is a reading
    # that did half its job. `pay_is_stated` is what makes demanding it safe —
    # an estimate arrives labelled as one.
    'required': ['title', 'summary', 'pay_low', 'pay_high', 'pay_currency', 'pay_period'],
}

TRANSLATION_SCHEMA: dict[str, Any] = {
    'title': 'translate_strings',
    'description': (
        'Returns every string handed over, translated, in the same order and the same '
        'number. Call this tool once.'
    ),
    'type': 'object',
    'properties': {
        'texts': {
            'type': 'array',
            'description': (
                'One translation per input string, in the order they were given. Same '
                'length as the input, always: a missing or extra entry makes the whole '
                'answer unusable.'
            ),
            'items': {'type': 'string'},
        },
    },
    'required': ['texts'],
}


def translation_schema() -> dict[str, Any]:
    """The shape the translator answers in."""
    return TRANSLATION_SCHEMA


def posting_insight_schema() -> dict[str, Any]:
    """The shape the cheap reader answers in."""
    return POSTING_INSIGHT_SCHEMA


#: What the importer is asked about a scraped page.
#:
#: A stricter question than the gate's, because the input is worse. The gate
#: judges text a person pasted, having looked at it; this judges whatever a
#: browser found at an address, which is very often not an advert at all -- a
#: results list, a login wall, a cookie notice, an expired posting, a careers
#: landing page, or the site's 404. So the schema asks for three things instead
#: of one: the verdict, the evidence for it, and -- only when the verdict is yes
#: -- the advert itself, lifted out of the page's furniture.
SCRAPED_POSTING_SCHEMA: dict[str, Any] = {
    'title': 'extract_job_posting',
    'description': (
        'Reports whether a fetched web page is one specific job posting, and if it is, '
        'copies the posting out of the surrounding page. Call this tool once.'
    ),
    'type': 'object',
    'properties': {
        'is_job_posting': {
            'type': 'boolean',
            'description': (
                'True ONLY when this page is one specific role being advertised, with '
                'its requirements or responsibilities present in the text. '
                'False for: a list or search of several vacancies; a careers or '
                'company landing page; a sign-in, paywall, captcha or cookie-consent '
                'screen; an error or "posting no longer available" page; an article '
                'about hiring; a job board home page; a page whose advert clearly did '
                'not finish loading. When in doubt, answer false.'
            ),
        },
        'reason': {
            'type': 'string',
            'description': (
                'One short sentence, in the same language as the page, naming what the '
                'page actually is. Shown to the person who submitted the link, so it '
                'has to be specific -- "this is a list of 20 vacancies, not one of '
                'them" rather than "not a job posting".'
            ),
        },
        'job_posting': {
            'type': 'string',
            'description': (
                'The advert itself, copied VERBATIM out of the page: the role, the '
                'requirements, the responsibilities, the benefits and the location, '
                'with the navigation, cookie banners, footers, "similar jobs" rails '
                'and repeated menus removed. Do NOT summarise, translate, reorder or '
                'add anything -- a resume is tailored against these exact words. '
                'Empty string when is_job_posting is false.'
            ),
        },
        'title': {
            'type': 'string',
            'description': 'The role as the posting names it. Empty when unknown.',
        },
        'company': {
            'type': 'string',
            'description': 'The hiring company. Empty when the page does not say.',
        },
    },
    'required': ['is_job_posting', 'reason', 'job_posting', 'title', 'company'],
}


JUDGEMENT_SCHEMA: dict[str, Any] = {
    'title': 'score_resume',
    'description': (
        'Scores one generated resume against the rubric it was given. Call this tool once.'
    ),
    'type': 'object',
    'properties': {
        'scores': {
            'type': 'array',
            'description': 'One entry per criterion, in the order the rubric lists them.',
            'items': {
                'type': 'object',
                'properties': {
                    'key': {
                        'type': 'string',
                        'description': 'The criterion key, copied exactly from the rubric.',
                    },
                    'score': {
                        'type': 'integer',
                        'description': 'Whole number from 0 to 5, against that criterion\'s anchors.',
                    },
                    'reason': {
                        'type': 'string',
                        'description': (
                            'One sentence naming the evidence in the resume that earned this '
                            'score. A score without evidence cannot be argued with.'
                        ),
                    },
                },
                'required': ['key', 'score', 'reason'],
            },
        },
        'summary': {
            'type': 'string',
            'description': 'One sentence: the single change that would most improve this resume.',
        },
    },
    'required': ['scores', 'summary'],
}


#: What to ask somebody before writing their résumé.
#:
#: The shape is small on purpose. Each item has to survive being turned into a
#: line of somebody's profile if they answer yes, so it carries the thing itself
#: -- named as the posting names it -- and where it would go, and the sentence
#: that asks about it.
PROFILE_QUESTIONS_SCHEMA: dict[str, Any] = {
    'title': 'ask_about_profile',
    'description': (
        'Every named thing this posting asks for, each written as a question the '
        'candidate can answer yes or no. List them whether or not the profile '
        'shows them: which ones are actually missing is decided after you answer, '
        'by comparing your list against the profile, and a thing you leave out '
        'because you judged they have it is a thing nobody will ever ask about.'
    ),
    'type': 'object',
    'properties': {
        'questions': {
            'type': 'array',
            # Longer than the page shows on purpose: the caller drops what the
            # profile already names and keeps the first few of what is left, so
            # a list cut short here is a question that never gets asked.
            'maxItems': 12,
            'items': {
                'type': 'object',
                'properties': {
                    'skill': {
                        'type': 'string',
                        'description': (
                            'The thing itself, named exactly as the posting names it and '
                            'in no more than four words: "BigQuery", "jQuery", "Salesforce '
                            'Flow". This is written into the profile verbatim if they say '
                            'yes, so it is a name and not a sentence.'
                        ),
                        'maxLength': 60,
                    },
                    'family': {
                        'type': 'string',
                        'description': (
                            'Which group of skills it belongs with: "Frontend", "Dados", '
                            '"Cloud". Used to file the answer in the profile beside things '
                            'of the same kind. Two words at most, in the language of the '
                            'question.'
                        ),
                        'maxLength': 40,
                    },
                    'question': {
                        'type': 'string',
                        'description': (
                            'One sentence asking whether they have worked with it, '
                            'addressed to them, answerable yes or no. It is read on its '
                            'own in the middle of the screen, so it has to make sense '
                            'with no other question beside it.'
                        ),
                        'maxLength': 160,
                    },
                },
                'required': ['skill', 'question'],
            },
        },
    },
    'required': ['questions'],
}


def profile_questions_schema() -> dict[str, Any]:
    """What to ask before generating. See ``PROFILE_QUESTIONS_SCHEMA``."""
    return PROFILE_QUESTIONS_SCHEMA


def scraped_posting_schema() -> dict[str, Any]:
    """The shape the importer answers in, having been shown a fetched page."""
    return SCRAPED_POSTING_SCHEMA


def posting_gate_schema() -> dict[str, Any]:
    """The shape the cheap classifier answers in."""
    return POSTING_GATE_SCHEMA


def judgement_schema() -> dict[str, Any]:
    """The shape a judging model answers in."""
    return JUDGEMENT_SCHEMA
