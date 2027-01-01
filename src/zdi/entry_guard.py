"""Fail-closed preflight for every ZDI automatic Paper entry."""
from __future__ import annotations

import json
from typing import Any

LOCKOUT_KEY = "zdi/risk/entry-lockout.json"


class EntryGuardError(RuntimeError):
    """Raised whenever persistent entry permission cannot be verified."""


def require_entry_permission(s3: Any, bucket: str) -> None:
    """Permit entry only when an existing, valid S3 object explicitly says unlocked."""
    if not bucket or not bucket.strip():
        raise EntryGuardError("ZDI_STATE_BUCKET is missing; Paper entries are blocked.")
    try:
        body = s3.get_object(Bucket=bucket.strip(), Key=LOCKOUT_KEY)["Body"].read()
        state = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise EntryGuardError(
            "Unable to verify ZDI entry lockout; Paper entries are blocked."
        ) from exc
    if not isinstance(state, dict) or not isinstance(state.get("locked"), bool):
        raise EntryGuardError("ZDI entry lockout state is malformed; Paper entries are blocked.")
    if state["locked"]:
        raise EntryGuardError("ZDI persistent entry lockout is active; Paper entries are blocked.")
