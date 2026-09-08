"""What gets embedded, and what comes back.

The whole profile used to go into every prompt. That works and it is wasteful in
a way that gets worse as the profile grows: a senior Python posting pays for the
tokens of every certificate and every C++ internship, and the model has to
decide what is relevant while reading things that plainly are not.

Retrieval turns that around. Each record becomes a chunk, the chunks are
embedded once, and a posting arrives as a query against them. What the model then
receives is the same material, ranked and trimmed.

Two rules shape the design, and both are about what retrieval must NOT do:

**It ranks, it does not invent.** A match is an id, never text. The selector
takes the ids and filters the material it already had, so what reaches the
prompt is the same localised record the profile returned -- retrieval cannot
paraphrase a company name on the way through, and the fidelity check still
compares against the untouched profile.

**It never has the last word on relevance.** Reordering and trimming are two
operations, and only the second can lose information, so only the second has a
floor. Every section is reordered; a section is trimmed only when it has a
surplus, and never below the floor. A profile with four jobs keeps all four --
a retrieval that returned two of them would be deciding, on a similarity score,
that the other two do not exist. A profile with thirty comes down to a
considered handful, and that is where the prompt stops growing with the
profile.

Chunks are built from the English rendering even when the resume is Portuguese.
That is deliberate and it is why the embedding model is a multilingual one: one
index serves every language, a posting in Portuguese matches experience written
in English, and a re-index is not needed per translation.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

#: The fewest records a section is ever trimmed to, and the size below which it
#: is not trimmed at all. Reordering has no floor -- see ``keep_relevant``.
RELEVANCE_FLOOR = 6

#: How many profile chunks a query asks for. Generous on purpose -- the model is
#: still the one choosing, and this only decides what it gets to choose from.
DEFAULT_TOP_K = 16

#: The chunk kinds that come from the profile, and the material key each one
#: filters. ``skills`` is separate because it is a mapping, not a list of rows.
PROFILE_KINDS = ('experience', 'education', 'courses', 'certificates', 'projects')


@dataclass(frozen=True)
class Chunk:
    """One embeddable piece of the corpus.

    ``id`` is derived from what the chunk is, never generated: ``experience:12``
    is the same id next time, so re-indexing a profile updates its vectors in
    place instead of accumulating a copy per save.
    """

    id: str
    kind: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def row_id(self) -> int | None:
        """The profile row this came from, when it came from one."""
        raw = self.metadata.get('row_id')

        return int(raw) if isinstance(raw, (int, str)) and str(raw).isdigit() else None


@dataclass(frozen=True)
class Match:
    """A chunk the store thinks is relevant, and how relevant."""

    id: str
    kind: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def row_id(self) -> int | None:
        raw = self.metadata.get('row_id')

        return int(raw) if isinstance(raw, (int, str)) and str(raw).isdigit() else None


def _entry_text(kind: str, entry: dict[str, Any]) -> str:
    """One record as the sentence it would be if somebody described it out loud.

    Labelled rather than concatenated: an embedding of "Backend Engineer Acme
    2023-2024" and one of "Acme Backend Engineer 2023-2024" should land in the
    same place, and naming the fields is what makes that reliable rather than
    lucky.
    """
    parts = [
        f'{kind}.',
        str(entry.get('title') or ''),
        f"at {entry.get('organization')}" if entry.get('organization') else '',
        str(entry.get('period') or entry.get('date') or ''),
        str(entry.get('description') or ''),
    ]
    tags = entry.get('tags') or entry.get('technologies') or []

    if isinstance(tags, (list, tuple)) and tags:
        parts.append('Technologies: ' + ', '.join(str(tag) for tag in tags) + '.')

    return ' '.join(part.strip() for part in parts if str(part).strip())


def chunk_profile(material: dict[str, Any], skills: dict[str, str]) -> list[Chunk]:
    """Every profile record as a chunk, ids derived from the rows.

    ``material`` is a ``ProfileMaterial.as_dict()``: the same shape the prompt
    used to receive whole.
    """
    chunks: list[Chunk] = []

    for kind in PROFILE_KINDS:
        for position, entry in enumerate(material.get(kind) or []):
            row_id = entry.get('id')
            # Position is the fallback identity for a record with no row id,
            # which is what the YAML seed produces before a first save.
            identity = row_id if row_id else f'p{position}'
            chunks.append(Chunk(
                id=f'{kind}:{identity}',
                kind=kind,
                text=_entry_text(kind.rstrip('s'), entry),
                metadata={'row_id': row_id, 'position': position, 'kind': kind},
            ))

    for label, technologies in (skills or {}).items():
        chunks.append(Chunk(
            id=f'skills:{label}',
            kind='skills',
            text=f'Technical skills, {label}: {technologies}.',
            metadata={'label': label, 'kind': 'skills'},
        ))

    return chunks


def posting_chunk(resume_id: int, job_posting: str, title: str) -> Chunk:
    """A posting this application has already answered.

    Indexed so that the next similar posting can be recognised as similar. The
    resume it produced is not embedded -- it is reachable by id, and embedding a
    generated document would put the model's own words back into the retrieval
    that feeds the model.
    """
    return Chunk(
        id=f'posting:{resume_id}',
        kind='posting',
        text=job_posting.strip()[:8000],
        metadata={'resume_id': resume_id, 'title': title, 'kind': 'posting'},
    )


def keep_relevant(
    entries: Sequence[dict[str, Any]],
    matches: Iterable[Match],
    kind: str,
    *,
    floor: int = RELEVANCE_FLOOR,
) -> list[dict[str, Any]]:
    """One section, reordered by relevance and -- above the floor -- trimmed.

    Two separate operations with two different risk profiles, so they have two
    different rules.

    **Reordering is always safe**, so it has no floor. Every entry is still
    there; the prompt just sees the relevant ones first, and the model is told
    to read the order as a hint rather than an instruction. Reordering four jobs
    costs nothing and is worth doing.

    **Trimming drops records, so it only happens when there is a surplus.**
    Above ``floor`` entries, the ones retrieval said nothing about are cut --
    and never below ``floor``, so a section of thirty comes down to a
    considered handful while a section of four stays whole. This is where the
    cost saving is: a profile that grows keeps its prompt the same size.

    Entries that matched keep score order. Entries that did not keep the
    profile's own order behind them, because a record retrieval was silent about
    is not a record retrieval ruled out.
    """
    ranked = [match for match in matches if match.kind == kind]

    if not ranked or not entries:
        return list(entries)

    # Two dictionaries, not one, and that is the whole of a bug worth recording.
    # A record is identified by its row id when it has one and by its position
    # when it does not -- the seeded profile has no ids until a first save. Held
    # in one dictionary those keys collide: row id 8 and index 8 are the same
    # key, so the ninth entry in a list inherited the eighth record's rank and
    # was "matched" by a query that never mentioned it.
    by_row_id: dict[int, int] = {}
    by_position: dict[int, int] = {}

    for rank, match in enumerate(sorted(ranked, key=lambda one: -one.score)):
        if match.row_id is not None:
            by_row_id.setdefault(match.row_id, rank)
        elif isinstance(match.metadata.get('position'), int):
            by_position.setdefault(int(match.metadata['position']), rank)

    total = len(by_row_id) + len(by_position)

    def rank_of(index: int, entry: dict[str, Any]) -> int | None:
        row_id = entry.get('id')

        # An entry with an id is only ever matched by that id. Falling back to
        # the position for it is what let the two keyspaces cross.
        if row_id is not None:
            return by_row_id.get(int(row_id)) if str(row_id).isdigit() else None

        return by_position.get(index)

    def sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        index, entry = item
        rank = rank_of(index, entry)

        # Unmatched records sort after every matched one, in the order the
        # profile gave them.
        return (rank, index) if rank is not None else (total + index, index)

    ordered = sorted(enumerate(entries), key=sort_key)

    if len(entries) <= floor:
        return [entry for _, entry in ordered]

    matched = [pair for pair in ordered if rank_of(*pair) is not None]

    # Never below the floor. When too little matched, the shortfall is made up
    # from ``ordered`` -- which already has whatever did match at the front, so
    # topping up takes the profile's own next-best rather than a random record.
    kept = matched if len(matched) >= floor else ordered[:floor]

    return [entry for _, entry in kept]
