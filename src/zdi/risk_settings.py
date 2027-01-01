"""Configurable per-strategy risk ceilings for research candidate filtering."""
from __future__ import annotations

import configparser
import math
import os
from pathlib import Path

DEFAULT_RISK_LIMITS = {
    "credit_spread": 500.0,
    "iron_condor": 500.0,
    "iron_butterfly": 500.0,
    "long_call": None,
    "long_put": None,
}
LEGACY_ENV = "ZDI_MAX_RISK_PER_SPREAD"
LEGACY_PROPERTY = "MAX_RISK_PER_SPREAD"


def _parse_limit(raw: str, name: str) -> float:
    try:
        value = float(raw.strip().strip('"').strip("'"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric.") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite amount greater than zero.")
    return value


def load_strategy_risk_limits() -> dict[str, float]:
    """Load per-strategy limits; strategy-specific env vars override properties.

    Legacy ZDI_MAX_RISK_PER_SPREAD / MAX_RISK_PER_SPREAD remains supported
    as the fallback for credit spreads, iron condors and iron butterflies.
    Long options default to full-premium risk: the debit paid is the maximum loss.
    An optional explicit long-option ceiling may be configured by the operator.
    """
    properties_path = Path(__file__).resolve().parents[2] / "auth.properties"
    parser = configparser.ConfigParser()
    if properties_path.is_file():
        parser.read(properties_path, encoding="utf-8")
    limits = dict(DEFAULT_RISK_LIMITS)
    legacy_raw = os.getenv(LEGACY_ENV)
    if legacy_raw is None:
        legacy_raw = parser.get("RISK", LEGACY_PROPERTY, fallback=None)
    if legacy_raw is not None and legacy_raw.strip():
        legacy = _parse_limit(legacy_raw, LEGACY_ENV)
        for key in ("credit_spread", "iron_condor", "iron_butterfly"):
            limits[key] = legacy

    properties = {
        "credit_spread": "MAX_RISK_PER_CREDIT_SPREAD",
        "iron_condor": "MAX_RISK_PER_IRON_CONDOR",
        "iron_butterfly": "MAX_RISK_PER_IRON_BUTTERFLY",
        "long_call": "MAX_RISK_PER_LONG_CALL",
        "long_put": "MAX_RISK_PER_LONG_PUT",
    }
    for strategy, property_name in properties.items():
        env_name = f"ZDI_{property_name}"
        raw = os.getenv(env_name)
        if raw is None:
            raw = parser.get("RISK", property_name, fallback=None)
        if raw is not None and raw.strip():
            limits[strategy] = _parse_limit(raw, env_name)
    return limits


def load_max_risk_per_spread() -> float:
    """Backward-compatible loader for the legacy shared spread limit."""
    return load_strategy_risk_limits()["credit_spread"]
