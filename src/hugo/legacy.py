"""The stored names from before Hugo was user-agnostic, and what each one is now.

Early versions wrote the first owner's name where they meant the owner's role: as an actor, a
fact source, a promoter of lessons, a decision status, a sender-history column, and metric
keys. Migration 4 in `brain/db.py` rewrites `state.db` with this mapping, and `evals/run.py`
applies it when it reads an eval run saved before then. Nothing writes the old names any more,
and this is the one place outside the applied migrations that spells them.
"""

from collections.abc import Mapping

OLD_OWNER = "zoe"
OLD_NEEDS_OWNER = "needs_zoe"

# Stored values: actors, fact sources, promoters, statuses, and log kinds.
VALUES: Mapping[str, str] = {OLD_OWNER: "owner", OLD_NEEDS_OWNER: "needs_owner"}

# Keys and column names that held the old name.
KEYS: Mapping[str, str] = {
    OLD_NEEDS_OWNER: "needs_owner",
    "hidden_from_zoe": "hidden_from_owner",
    "must_reach_zoe": "must_reach_owner",
    "zoe_wrote_to": "owner_wrote_to",
    "zoe_has_written_to_sender": "owner_has_written_to_sender",
}
