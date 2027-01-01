"""Fail-closed preflight for every ZDI automatic Paper entry."""
from __future__ import annotations

from typing import Any

from zdi.paper_risk_guardian import RiskGuardianError, entry_allowed


def require_entry_permission(s3: Any, bucket: str) -> None:
    """Raise unless the durable S3 lockout object explicitly permits entries."""
    if not bucket or not bucket.strip():
        raise RiskGuardianError("ZDI_STATE_BUCKET is missing; Paper entries are blocked.")
    try:
        allowed = entry_allowed(s3, bucket.strip())
    except Exception as exc:
        raise RiskGuardianError("Unable to verify ZDI entry lockout; Paper entries are blocked.") from exc
    if not allowed:
        raise RiskGuardianError("ZDI persistent entry lockout is active; Paper entries are blocked.")
