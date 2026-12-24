from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, Field

from .policy_ir import Contract, ErrorCode, Identifier, PolicyError, RevocationState


class ConsentSnapshot(Contract):
    consent_id: Identifier
    sequence: Annotated[int, Field(ge=1, le=2**53 - 1)]
    status: RevocationState
    occurred_at: AwareDatetime
    verified_until: AwareDatetime


def require_active(snapshot: ConsentSnapshot | None, now: datetime) -> ConsentSnapshot:
    if snapshot is None:
        raise PolicyError(ErrorCode.STALE_STATUS)
    if snapshot.status in {RevocationState.REVOKED, RevocationState.PAUSED}:
        raise PolicyError(ErrorCode.CONSENT_REVOKED)
    if snapshot.status is not RevocationState.ACTIVE or now >= snapshot.verified_until:
        raise PolicyError(ErrorCode.STALE_STATUS)
    return snapshot


def next_snapshot(current: ConsentSnapshot | None, new: ConsentSnapshot) -> ConsentSnapshot:
    if current is None or current == new:
        return new
    if current.status is RevocationState.REVOKED:
        return current
    if new.status is RevocationState.REVOKED:
        return (
            new
            if new.sequence >= current.sequence
            else new.model_copy(update={"sequence": current.sequence})
        )
    if new.sequence < current.sequence:
        return current
    if new.sequence == current.sequence or new.occurred_at < current.occurred_at:
        return current.model_copy(
            update={"sequence": new.sequence, "status": RevocationState.UNKNOWN}
        )
    return new
