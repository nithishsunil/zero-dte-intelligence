"""Local risk-selection settings for research candidate filtering."""
from __future__ import annotations

import configparser
import math
import os
from pathlib import Path

DEFAULT_MAX_RISK_PER_SPREAD = 500.0


def load_max_risk_per_spread() -> float:
    """Load the per-spread estimated-loss ceiling; default conservatively to $500.

    Environment override: ZDI_MAX_RISK_PER_SPREAD.
    Local properties: [RISK] MAX_RISK_PER_SPREAD in auth.properties.
    """
    raw = os.getenv("ZDI_MAX_RISK_PER_SPREAD")
    if raw is None:
        properties_path = Path(__file__).resolve().parents[2] / "auth.properties"
        if properties_path.is_file():
            parser = configparser.ConfigParser()
            parser.read(properties_path, encoding="utf-8")
            raw = parser.get("RISK", "MAX_RISK_PER_SPREAD", fallback=None)
    if raw is None or not raw.strip():
        return DEFAULT_MAX_RISK_PER_SPREAD
    try:
        value = float(raw.strip().strip('"').strip("'"))
    except ValueError as exc:
        raise ValueError("ZDI_MAX_RISK_PER_SPREAD / [RISK] MAX_RISK_PER_SPREAD must be numeric.") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Maximum risk per spread must be a finite amount greater than zero.")
    return value
