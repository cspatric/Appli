"""Runs the suite and prints the table.

Exits non-zero when a case fails, so it can become a CI step on the day the model
bill allows running it on every commit.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

from app.application.container import build_services
from app.application.judge_resume import JudgeResume
from app.domain.judgement import PASSING_FLOOR
from app.domain.models import ResumeContent
from app.infrastructure.llm.factory import build_provider_chain

from .metrics import Score, score_case

CASES = Path(__file__).parent / 'postings.yaml'

#: ``pdfinfo`` ships with poppler and not every machine has it. Without it the
#: page count stays blank instead of failing the case.
PAGE_COUNT = re.compile(r'^Pages:\s+(\d+)', re.MULTILINE)


def count_pages(pdf: Path) -> int | None:
    try:
        # Fixed argv, a read-only tool, and the only variable is a path this
        # process just wrote. Naming it by absolute path would tie the suite to
        # one distribution's layout.
        output = subprocess.run(  # noqa: S603
            ['pdfinfo', str(pdf)],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None

    found = PAGE_COUNT.search(output)

    return int(found.group(1)) if found else None


def run(names: list[str] | None, *, judging: bool = False) -> list[Score]:
    services = build_services()

    # Built only when asked for. It is the one metric here that spends money,
    # and an eval that costs a model call per case by default is an eval nobody
    # runs while iterating.
    judge = JudgeResume(build_provider_chain(services.settings)) if judging else None

    if judge is not None and not judge.is_available:
        print('No model is configured to judge with; running the free metrics only.')
        judge = None
    has_latex = services.compiler.is_available()
    cases = yaml.safe_load(CASES.read_text(encoding='utf-8'))
    scores = []

    for case in cases:
        if names and case['name'] not in names:
            continue

        print(f"· {case['name']} ({case['language']})… ", end='', flush=True)
        started = time.time()

        try:
            content = services.selector.select(case['posting'], case['language'])
            pages = None

            if has_latex:
                pdf = services.compiler.compile(services.renderer.render(content, case['language']))
                pages = count_pages(pdf)

            score = score_case(
                case,
                content,
                seconds=time.time() - started,
                pages=pages,
                judgement=(
                    judge(content=content, job_posting=case['posting'], language=case['language'])
                    if judge is not None
                    else None
                ),
            )
        except Exception as error:  # noqa: BLE001 - a case that explodes is a case that failed
            score = score_case(
                case,
                ResumeContent(),
                seconds=time.time() - started,
                pages=None,
            )
            score.error = str(error)[:200]

        print('ok' if score.passed else 'failed')
        scores.append(score)

    return scores


def report(scores: list[Score]) -> None:
    print()
    print(
        f"{'case':<22}{'model':<9}{'sec':>5}{'pages':>7}  "
        f"{'faithful':<10}{'relevant':<10}{'judged':<8}"
    )
    print('-' * 74)

    for score in scores:
        pages = str(score.pages) if score.pages else '—'
        # An em dash, not a zero: no judge ran, and a zero would read as a
        # resume that scored nothing.
        judged = f'{score.judgement.average:.1f}' if score.judgement else '—'
        print(
            f'{score.name:<22}{score.provider:<9}{score.seconds:>5.0f}{pages:>7}  '
            f"{'yes' if score.is_faithful else 'NO':<10}"
            f"{'yes' if score.is_relevant else 'NO':<10}{judged:<8}"
        )

    print()

    for score in scores:
        if score.error:
            print(f'{score.name}: failed — {score.error}')

            continue

        for finding in score.findings:
            print(f'{score.name}: invented {finding.value!r} in {finding.field} — {finding.reason}')

        if score.missing:
            print(f"{score.name}: never mentioned {', '.join(score.missing)}")

        if score.intruding:
            print(f"{score.name}: mentioned what the posting did not ask for: {', '.join(score.intruding)}")

        if score.pages and score.pages > 2:
            print(f'{score.name}: the PDF came out with {score.pages} pages')

        if score.judgement:
            # Only the criteria that cost it a pass. Four scores per case buries
            # the one that is wrong under three that are fine.
            for entry in score.judgement.scores:
                if entry.score < PASSING_FLOOR + 1:
                    print(f'{score.name}: {entry.key} scored {entry.score}/5 — {entry.reason}')

            if score.judgement.summary:
                print(f'{score.name}: judge ({score.judgement.judge}) — {score.judgement.summary}')

    passed = sum(1 for score in scores if score.passed)
    print()
    print(f'{passed}/{len(scores)} passed.')


def main() -> int:
    parser = argparse.ArgumentParser(prog='evaluation', description=__doc__)
    parser.add_argument('--case', action='append', help='run only this case (repeatable)')
    parser.add_argument(
        '--judge',
        action='store_true',
        help='also score each resume with a second model against the rubric (costs tokens)',
    )
    chosen = parser.parse_args()

    scores = run(chosen.case, judging=chosen.judge)

    if not scores:
        print('No case by that name.')

        return 2

    report(scores)

    return 0 if all(score.passed for score in scores) else 1


if __name__ == '__main__':
    sys.exit(main())
