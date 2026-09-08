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
from app.domain.models import ResumeContent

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


def run(names: list[str] | None) -> list[Score]:
    services = build_services()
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

            score = score_case(case, content, seconds=time.time() - started, pages=pages)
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
    print(f"{'case':<22}{'model':<9}{'sec':>5}{'pages':>7}  {'faithful':<10}{'relevant':<9}")
    print('-' * 66)

    for score in scores:
        pages = str(score.pages) if score.pages else '—'
        print(
            f'{score.name:<22}{score.provider:<9}{score.seconds:>5.0f}{pages:>7}  '
            f"{'yes' if score.is_faithful else 'NO':<10}{'yes' if score.is_relevant else 'NO':<9}"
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

    passed = sum(1 for score in scores if score.passed)
    print()
    print(f'{passed}/{len(scores)} passed.')


def main() -> int:
    parser = argparse.ArgumentParser(prog='evaluation', description=__doc__)
    parser.add_argument('--case', action='append', help='run only this case (repeatable)')
    chosen = parser.parse_args()

    scores = run(chosen.case)

    if not scores:
        print('No case by that name.')

        return 2

    report(scores)

    return 0 if all(score.passed for score in scores) else 1


if __name__ == '__main__':
    sys.exit(main())
