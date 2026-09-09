"""Whether there is anything to build a resume out of.

A generation reads the profile, asks a model to choose from it, and charges a
credit for the trip. With an empty profile the model is being asked to select
from nothing: the honest outcomes are a page with a name on it or an invention,
and the second is the one thing this application must never produce.

So it is refused before the record exists and before the credit moves. The check
is here rather than in the route because both ends need it -- the page greys the
button and says why, the API refuses the request that arrives anyway -- and two
copies of "what counts as empty" would eventually disagree about somebody's
account.

**Empty means empty, not thin.** One job and nothing else is a resume; a first
job with only a degree behind it is a resume. The bar is that *something* about
this person exists to be chosen from, which is also the bar the fidelity check
holds every claim to afterwards.
"""

from __future__ import annotations

from .models import ProfileMaterial


def has_material(material: ProfileMaterial, skills: dict[str, str] | None = None) -> bool:
    """Whether this profile can back a resume at all.

    Skills count on their own: somebody who has listed what they work with and
    nothing else has said something true that a page can be built around, and
    telling them otherwise would be this application deciding their career has
    not started.
    """
    return bool(
        material.experience
        or material.education
        or material.courses
        or material.certificates
        or material.projects
        or (skills or {})
    )
