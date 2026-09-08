"""Content selection as a LangGraph state machine.

Four nodes and one cycle:

    retrieve -> select -> verify -> render?
                  ^         |
                  +---------+   (the model invented something; try once more)

What the graph buys over the straight-line version it replaces is that cycle.
The fidelity check already existed and already caught inventions -- a company
that is not in the profile, a year that does not match -- but all it could do
with them was record them on the resume for a human to notice. Now a failed
check is an edge: the findings go back into the prompt, naming exactly what was
made up, and the model answers again. One retry, because a second model that
invents the same thing twice is not going to be talked out of it and the credit
has already been spent.

**Why a graph and not three function calls.** The honest answer is that at four
nodes it is close. What earns it is the state being explicit and inspectable: a
node takes the state and returns the keys it changed, so "what did retrieval
actually hand the model" and "what did the first attempt get wrong" are values
in a dictionary rather than local variables that no longer exist by the time the
answer is wrong. That is the difference between debugging a bad resume and
guessing at one.

**What the graph deliberately does not own.** ``GenerateResume`` still has its
two idempotent halves -- choose content, then compile -- and this graph lives
entirely inside the first. That boundary is load-bearing: it is what lets Celery
redeliver a task without buying the same model call twice, and a graph spanning
both halves would put the compilation behind the model's idempotency guard
instead of its own. Durability stayed where it was proven; the graph took the
part that has branches.

Implements ``ContentSelector``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from opentelemetry import trace

from ..domain.errors import MalformedContent
from ..domain.models import FidelityFinding, ResumeContent
from ..domain.ports import FidelityChecker, ProfileReader, UsageLedger
from ..domain.resume_schema import resume_schema
from ..infrastructure.llm.chain import ProviderChain
from .retrieval import Retrieval

log = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

LANGUAGE_NAMES = {'pt': 'Portuguese', 'en': 'English', 'es': 'Spanish'}

#: How many times the model may be asked. Two: the first answer, and one more
#: with its own inventions quoted back at it.
MAX_ATTEMPTS = 2


class SelectionState(TypedDict, total=False):
    """Everything the graph knows, at any point in it.

    Flat and JSON-ish on purpose. A checkpointer serialises this, and a state
    holding live objects is a state that cannot be resumed in another process.
    ``content`` is the one exception and it is converted at the boundary.
    """

    job_posting: str
    language: str
    notes: str | None
    owner: str | None
    resume_id: int | None

    #: What retrieval decided the model should see, and why.
    material: dict[str, Any]
    retrieved: list[str]

    #: The current answer and what is wrong with it.
    payload: dict[str, Any]
    provider: str
    findings: list[dict[str, Any]]

    attempts: int


class GraphContentSelector:
    """Picks resume content by walking the graph."""

    def __init__(
        self,
        profile: ProfileReader,
        chain: ProviderChain,
        fidelity: FidelityChecker,
        retrieval: Retrieval | None = None,
        usage: UsageLedger | None = None,
        *,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._profile = profile
        self._chain = chain
        self._fidelity = fidelity
        self._retrieval = retrieval
        self._usage = usage
        self._max_attempts = max_attempts
        self._graph = self._build()

    # -- The port ------------------------------------------------------------

    def select(
        self,
        job_posting: str,
        language: str,
        notes: str | None = None,
        owner: str | None = None,
        resume_id: int | None = None,
    ) -> ResumeContent:
        with tracer.start_as_current_span('resume.select') as span:
            span.set_attribute('resume.language', language)
            span.set_attribute('posting.characters', len(job_posting))

            final = self._graph.invoke({
                'job_posting': job_posting,
                'language': language,
                'notes': notes,
                'owner': owner,
                'resume_id': resume_id,
                'attempts': 0,
            })

            span.set_attribute('graph.attempts', final.get('attempts', 0))
            span.set_attribute('graph.findings', len(final.get('findings') or []))
            span.set_attribute('retrieval.matches', len(final.get('retrieved') or []))

        content = ResumeContent.from_model_output(final.get('payload') or {})

        if not content.summary.strip():
            raise MalformedContent('The model answered outside the expected shape.')

        # Kept alongside the rest: knowing which model built a resume is what
        # lets you compare results later, and explain one that came out badly.
        content.provider = final.get('provider', '')

        # Re-derived rather than carried out of the state as dictionaries: the
        # findings on the resume have to be the real objects, and this is one
        # cheap deterministic pass over content that is already in memory.
        content.findings = self._fidelity.check(content)

        return content

    # -- The graph -----------------------------------------------------------

    def _build(self) -> Any:
        graph: StateGraph = StateGraph(SelectionState)

        graph.add_node('retrieve', self._retrieve)
        graph.add_node('select', self._select)
        graph.add_node('verify', self._verify)

        graph.add_edge(START, 'retrieve')
        graph.add_edge('retrieve', 'select')
        graph.add_edge('select', 'verify')
        graph.add_conditional_edges('verify', self._decide, {'retry': 'select', 'done': END})

        return graph.compile()

    def _retrieve(self, state: SelectionState) -> dict[str, Any]:
        """Rank the profile against this posting.

        Runs once, before the loop: the material does not change between
        attempts, and re-embedding the same posting on a retry would spend a
        call to get the same vector.
        """
        with tracer.start_as_current_span('graph.retrieve') as span:
            material = self._profile.material(state['language']).as_dict()

            if self._retrieval is None:
                span.set_attribute('retrieval.enabled', False)

                return {'material': material, 'retrieved': []}

            ranked, matches = self._retrieval.relevant(
                material,
                state['job_posting'],
                state.get('owner'),
                state.get('resume_id'),
            )

            span.set_attribute('retrieval.enabled', self._retrieval.is_enabled)
            span.set_attribute('retrieval.matches', len(matches))
            # How much the prompt shrank. The point of retrieval, as a number.
            span.set_attribute(
                'retrieval.records_before', sum(len(one or []) for one in material.values())
            )
            span.set_attribute(
                'retrieval.records_after', sum(len(one or []) for one in ranked.values())
            )

            return {'material': ranked, 'retrieved': [match.id for match in matches]}

    def _select(self, state: SelectionState) -> dict[str, Any]:
        """Ask the model. The only node that costs money."""
        attempt = state.get('attempts', 0) + 1
        findings = [FidelityFinding(**one) for one in state.get('findings') or []]

        with tracer.start_as_current_span('graph.select') as span:
            span.set_attribute('attempt', attempt)
            span.set_attribute('correcting', bool(findings))

            answer = self._chain.structure(self._prompt(state, findings), resume_schema())

            span.set_attribute('provider', answer.provider)

            if answer.usage is not None:
                span.set_attribute('tokens.input', answer.usage.input_tokens)
                span.set_attribute('tokens.output', answer.usage.output_tokens)
                span.set_attribute('model', answer.usage.model)

                if self._usage is not None:
                    self._usage.record(
                        replace(answer.usage, attempt=attempt, purpose='selection'),
                        resume_id=state.get('resume_id'),
                        owner=state.get('owner'),
                    )

        return {
            'payload': answer.payload,
            'provider': answer.provider,
            'attempts': attempt,
        }

    def _verify(self, state: SelectionState) -> dict[str, Any]:
        """Check the answer against the profile that has to support it."""
        with tracer.start_as_current_span('graph.verify') as span:
            content = ResumeContent.from_model_output(state.get('payload') or {})
            findings = self._fidelity.check(content)
            span.set_attribute('findings', len(findings))

        if findings:
            log.info(
                'Attempt %s invented %s thing(s): %s',
                state.get('attempts'),
                len(findings),
                ', '.join(f'{one.field}={one.value!r}' for one in findings[:3]),
            )

        return {'findings': [
            {'field': one.field, 'value': one.value, 'reason': one.reason} for one in findings
        ]}

    def _decide(self, state: SelectionState) -> str:
        """Retry only if there is something to fix and a budget to fix it with."""
        if not state.get('findings'):
            return 'done'

        if state.get('attempts', 0) >= self._max_attempts:
            log.info('Out of attempts; keeping the answer with its findings recorded')

            return 'done'

        return 'retry'

    # -- The prompt ----------------------------------------------------------

    def _prompt(self, state: SelectionState, findings: list[FidelityFinding]) -> str:
        material = json.dumps(state.get('material') or {}, ensure_ascii=False, indent=2)
        skills = json.dumps(self._profile.skills(), ensure_ascii=False, indent=2)
        language_name = LANGUAGE_NAMES.get(state['language'], 'English')
        notes = state.get('notes')

        extra = (
            '\n\nADDITIONAL REQUEST FROM THE PERSON APPLYING:\n' + notes.strip()
            if notes and notes.strip()
            else ''
        )

        # The correction is the whole reason the graph has a cycle. It names the
        # field and quotes the value rather than saying "do not invent things"
        # again -- the first prompt already said that, and repeating an
        # instruction the model has already disregarded is not a correction.
        correction = ''

        if findings:
            listed = '\n'.join(
                f'- `{one.field}` said {one.value!r}: {one.reason}' for one in findings
            )
            correction = f"""

YOUR PREVIOUS ANSWER WAS REJECTED. These claims are not in the material:
{listed}

Write it again without them. Do not soften them, do not rephrase them -- remove
the claim, or replace it with something the material actually supports."""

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
{state['job_posting']}{extra}{correction}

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
