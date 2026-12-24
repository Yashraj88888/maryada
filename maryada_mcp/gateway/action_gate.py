from datetime import UTC, datetime

from maryada_mcp.adapters.sqlite_revocation import SQLiteState


def human_decision(state: SQLiteState, challenge_id: str, *, approved: bool) -> None:
    state.decide(challenge_id, approved, datetime.now(UTC))
