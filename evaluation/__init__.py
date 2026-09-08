"""The suite that measures the generator.

    .venv/bin/python -m evaluation                  # every case
    .venv/bin/python -m evaluation --case backend-python-ai

Each run spends one model call and one compilation per case. That is why it is
not a pytest that runs on every commit: it is a measurement you ask for.
"""

from .metrics import Score, score_case

__all__ = ['Score', 'score_case']
