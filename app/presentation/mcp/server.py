"""Appli as an MCP server.

    .venv/bin/python mcp_server.py

It exists because the web page is not the most natural place for this. Someone
reading a job posting is usually inside an assistant -- that is where the advert
was pasted, and where "is this worth applying to?" gets asked. Over MCP, building
the resume is a tool right there instead of a site to open in another tab.

The server reimplements nothing: it builds the same services as the web
application (``build_services``), and therefore uses the same prompt, the same
provider chain and the same fidelity check. Generation is synchronous here on
purpose -- an MCP client already waits for a tool to return, and there is no HTTP
request to time out; the thread queue exists for the page, not for this path.

To register it with an MCP client, run it as a stdio server:

    /path/Resume.io/.venv/bin/python \\
        /path/Resume.io/mcp_server.py
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from ...application.billing import LOCAL_OWNER
from ...application.container import Services, build_services
from ...config import LANGUAGES
from ...domain.models import ResumeStatus

MIN_POSTING_LENGTH = 40

server = MCPServer(
    name='appli',
    instructions=(
        'Builds a resume as a PDF, tailored to one job posting, from a fixed profile. '
        'Call `profile_material` to learn what exists before promising anything, and '
        '`build_resume` with the text of the advert. The model never adds a new fact: '
        'what comes out is always a selection of what the profile already holds.'
    ),
)

#: Built on first use rather than at import.
#:
#: Importing a module should not open a database or read a profile off disk. It
#: also made this file impossible to exercise from a test, which is the practical
#: half of the same complaint.
_services: Services | None = None


def services() -> Services:
    global _services  # noqa: PLW0603 - a process-wide singleton, built once

    if _services is None:
        _services = build_services()

    return _services


@server.tool(
    description=(
        'What the profile holds and may enter a resume: experience, education, '
        'certificates, projects and skill families. Consult this before claiming the '
        'candidate does or does not have something.'
    ),
)
def profile_material(language: str = 'en') -> dict[str, Any]:
    resolved = _language(language)
    # Bound to the local account, explicitly. This server runs on one person's
    # machine over stdio: there is no session to ask, and the profile it should
    # answer with is the one the seeded account holds — the id every row written
    # before accounts existed is filed under. It was bound to ``None`` at first,
    # which read the rows the owner column left behind and is now nobody's.
    profile = services().profile.for_owner(LOCAL_OWNER)
    material = profile.material(resolved)

    return {
        'header': profile.header(resolved),
        'skills': profile.skills(),
        'experience': [f"{e['organization']} — {e['title']} ({e['period']})" for e in material.experience],
        'education': [f"{e['title']} — {e['organization']} ({e['period']})" for e in material.education],
        'certificates': [
            f"{e['title']} — {e['organization']} ({e['period']})" for e in material.certificates
        ],
        'projects': [f"{p['title']} ({p['date']})" for p in material.projects],
    }


@server.tool(
    description=(
        'Builds the resume for a job posting and returns the path to the PDF, what was '
        'prioritised, and anything that does not line up with the profile. Takes 15 to '
        '90 seconds: it calls a model and compiles LaTeX.'
    ),
)
def build_resume(job_posting: str, language: str = 'en', notes: str = '') -> dict[str, Any]:
    if len(job_posting.strip()) < MIN_POSTING_LENGTH:
        return {'ok': False, 'error': 'Pass the text of the posting (at least 40 characters).'}

    created = services().repository.create(
        title=job_posting.strip().splitlines()[0][:120] or 'Resume',
        language=_language(language),
        job_posting=job_posting,
        notes=notes.strip() or None,
    )

    services().queue.run_now(created.id)

    resume = services().repository.find(created.id)

    if resume is None or resume.status is not ResumeStatus.READY:
        return {
            'ok': False,
            'id': created.public_id,
            'error': (resume.error if resume else None) or 'The generation did not finish.',
        }

    pdf = services().compiler.find_pdf(resume.token)

    return {
        'ok': True,
        'id': created.public_id,
        'title': resume.title,
        'model': resume.content.provider,
        'rationale': resume.content.rationale,
        'summary': resume.content.summary,
        'experience': [entry.get('role') for entry in resume.content.experience],
        'projects': [entry.get('name') for entry in resume.content.projects],
        # What the profile does not support travels with the result rather than
        # in a separate warning: whoever reads the answer has to see both in the
        # same glance, or the PDF goes out with the error inside it.
        'unsupported_claims': [finding.as_dict() for finding in resume.content.findings],
        'pdf': str(pdf) if pdf else None,
    }


@server.tool(description='The resumes built so far, newest first.')
def list_resumes(how_many: int = 10) -> dict[str, Any]:
    # An object with the list inside rather than a bare list: a client that reads
    # only the first content block would see just the newest resume and believe
    # it was the only one.
    resumes = [
        {
            'id': resume.id,
            'title': resume.title,
            'language': resume.language,
            'status': resume.status.value,
            'created_at': resume.created_display,
            'unsupported_claims': len(resume.content.findings),
        }
        for resume in services().repository.latest(max(1, min(how_many, 50)))
    ]

    return {'count': len(resumes), 'resumes': resumes}


def _language(requested: str) -> str:
    """An unknown language falls back to English instead of failing the tool."""
    cleaned = (requested or '').strip().lower()[:2]

    return cleaned if cleaned in LANGUAGES else 'en'


def run() -> None:
    """Serve over stdio, which is how an MCP client launches this."""
    server.run(transport='stdio')
