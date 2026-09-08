"""Chooses what goes into the resume for one job posting.

The model receives what really exists and returns DATA, never LaTeX. It decides
what goes in, in what order and in what words; the layout always comes out of
the same template. That avoids compilation errors from malformed LaTeX and,
above all, avoids a resume inventing experience.

"What really exists" used to mean the whole profile, every time. It now means the
whole profile *ranked against this posting*, when retrieval is configured. The
distinction is narrow and worth being precise about: retrieval reorders and can
trim, it never substitutes -- the records that reach the prompt are the same
localised records the profile returned, and the fidelity check still compares
against the untouched profile. A retrieval that is off, unconfigured or having a
bad minute gives the old behaviour exactly.

The prompt here says what to do; the SHAPE of the answer is not written in it,
it is the JSON Schema in ``domain/resume_schema.py``, delivered over each
provider's protocol. The difference shows in what is left for the prompt: it
talks about priority, about not inventing and about language, and does not spend
a line drawing braces and quotes.

Two collaborators, both behind ports: the chain that talks to models and the
fidelity checker that verifies the result. Neither key, endpoint nor vendor
appears in this file. Implements ``ContentSelector``.
"""

from __future__ import annotations

import json

from ..domain.errors import MalformedContent
from ..domain.models import ResumeContent
from ..domain.ports import FidelityChecker, ProfileReader
from ..domain.resume_schema import resume_schema
from ..infrastructure.llm.chain import ProviderChain
from .retrieval import Retrieval

LANGUAGE_NAMES = {'pt': 'Portuguese', 'en': 'English', 'es': 'Spanish'}


class LlmContentSelector:
    """Picks resume content with a language model, then verifies it."""

    def __init__(
        self,
        profile: ProfileReader,
        chain: ProviderChain,
        fidelity: FidelityChecker,
        retrieval: Retrieval | None = None,
    ) -> None:
        self._profile = profile
        self._chain = chain
        self._fidelity = fidelity
        self._retrieval = retrieval

    def select(
        self,
        job_posting: str,
        language: str,
        notes: str | None = None,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> ResumeContent:
        answer = self._chain.structure(
            self._build_prompt(job_posting, language, notes, owner), resume_schema()
        )

        content = ResumeContent.from_model_output(answer.payload)

        if not content.summary.strip():
            raise MalformedContent('The model answered outside the expected shape.')

        # Kept alongside the rest: knowing which model built a resume is what
        # lets you compare results later, and explain one that came out badly.
        content.provider = answer.provider

        # The rule that does not bend stops being a request in the prompt: what
        # the model returned is checked against the profile, and whatever does
        # not line up is recorded on the resume itself, so it shows on the page
        # before the PDF goes to anyone.
        content.findings = self._fidelity.check(content)

        return content

    def _build_prompt(
        self, job_posting: str, language: str, notes: str | None, owner: str | None = None
    ) -> str:
        chosen = self._profile.material(language).as_dict()

        if self._retrieval is not None:
            chosen, _ = self._retrieval.relevant(chosen, job_posting, owner)

        material = json.dumps(chosen, ensure_ascii=False, indent=2)
        skills = json.dumps(self._profile.skills(), ensure_ascii=False, indent=2)
        language_name = LANGUAGE_NAMES.get(language, 'English')

        extra = (
            '\n\nADDITIONAL REQUEST FROM THE PERSON APPLYING:\n' + notes.strip()
            if notes and notes.strip()
            else ''
        )

        return f"""You are building a software engineer's resume for ONE specific job posting.

THE RULE THAT DOES NOT BEND: you may only use what is in the MATERIAL below.
Do not invent a company, a role, a period, a degree, a certificate, a number or
a technology. You may rewrite, condense, reorder and choose what to leave out,
but you may not add a new fact. Company names, institution names and periods are
copied as they are; what you rewrite is the description.

Each section draws only from its matching block of the material: `experience`
from experience, `education` from education, `certificates` from certificates,
`projects` from projects. A technical course or a degree is not a job.

MATERIAL (experience, education, certificates and projects):
{material}

AVAILABLE SKILLS (only these may appear):
{skills}

JOB POSTING:
{job_posting}{extra}

WHAT TO DO:
1. Read the posting and work out what it is really asking for.
2. Pick, from the material, what answers those asks, and order it from most
   relevant to least. Whatever does not speak to the posting stays out. The
   material already arrives roughly in that order -- treat it as a hint from a
   first pass, not as a decision you have to honour.
3. Rewrite each bullet opening with an action verb and closing on the outcome,
   keeping any numbers that already exist in the material.
4. An experience or project only goes in if you can write a bullet about it that
   answers something the posting asked for. If the best bullet you can write
   answers nothing in the posting, that record stays out, even with room left.
5. The resume has to fit on two pages: at most 4 experiences with up to 4
   bullets each, and at most 2 projects. Those numbers are a ceiling, not a
   target.
6. Write everything in {language_name}.
"""
