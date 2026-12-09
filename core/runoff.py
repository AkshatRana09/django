"""
Core hydrological runoff module (pure Python, no Django imports).

Implements:
- SCS Curve Number (CN) runoff with AMC I / II / III moisture adjustments
- Initial abstraction (Ia = ratio * S) tracked across cumulative storm steps
- Rational Method fallback (Q = C * i * A / 360)
- Kirpich time-of-concentration lag
- Triangular unit hydrograph convolution to produce per-subcatchment discharge (m³/s)
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger("core.runoff")


@dataclass(frozen=True)
class SubcatchmentParams:
    """Hydrological parameters for a single urban subcatchment."""

    subcatchment_id: int | str
    area_ha: float
    imperviousness: float  # 0.0 to 1.0
    curve_number: float    # AMC II CN (30 to 99)
    slope: float           # dimensionless (m/m)
    flow_length_m: float | None = None  # estimated from sqrt(area) if omitted


def adjust_cn_amc(cn_ii: float, amc: int = 2) -> float:
    """
    Adjust SCS Curve Number for Antecedent Moisture Condition (AMC).

    AMC 1: Dry conditions
    AMC 2: Normal conditions (reference CN_II)
    AMC 3: Wet / saturated conditions
    """
    cn = float(np.clip(cn_ii, 1.0, 99.5))
    if amc == 2:
        return cn
    if amc == 1:
        return float(np.clip(cn / (2.281 - 0.01281 * cn), 1.0, 99.5))
    if amc == 3:
        return float(np.clip(cn / (0.427 + 0.00573 * cn), 1.0, 99.9))
    raise ValueError(f"AMC must be 1, 2, or 3; got {amc}.")


def scs_potential_retention_mm(cn: float) -> float:
    """Maximum potential retention S (mm) = 25400 / CN - 254."""
    cn_clamped = float(np.clip(cn, 1.0, 99.9))
    return (25400.0 / cn_clamped) - 254.0


def scs_cumulative_runoff_mm(
    cumulative_precip_mm: np.ndarray | float,
    cn_ii: float,
    amc: int = 2,
    ia_ratio: float = 0.2,
    imperviousness: float = 0.0,
) -> np.ndarray:
    """
    Compute cumulative runoff depth Q (mm) from cumulative precipitation P (mm)
    using the SCS Curve Number equation, blended with directly connected impervious area.

    For pervious area:
        Q_perv = (P - Ia)^2 / (P - Ia + S)   if P > Ia else 0
    For impervious area (fraction `imperviousness`):
        Q_imp = max(0, P - 1.0) (minimal depression storage of 1 mm)
    """
    p = np.maximum(np.asarray(cumulative_precip_mm, dtype=float), 0.0)
    cn = adjust_cn_amc(cn_ii, amc=amc)
    s = scs_potential_retention_mm(cn)
    ia = ia_ratio * s

    excess = np.maximum(p - ia, 0.0)
    denom = excess + s
    q_perv = np.where(excess > 0.0, (excess**2) / np.maximum(denom, 1e-9), 0.0)

    imp = float(np.clip(imperviousness, 0.0, 1.0))
    if imp > 0.0:
        # Directly connected impervious area has small depression storage (~1.0 mm)
        q_imp = np.maximum(p - 1.0, 0.0)
        return (1.0 - imp) * q_perv + imp * q_imp
    return q_perv


def kirpich_tc_min(flow_length_m: float, slope: float) -> float:
    """
    Estimate time of concentration tc (minutes) using the metric Kirpich formula:
        tc = 0.01947 * L^0.77 * S^(-0.385)
    where L is hydraulic flow length (m) and S is dimensionless slope (m/m).
    """
    length = max(float(flow_length_m), 10.0)
    s = max(float(slope), 0.0005)
    tc = 0.01947 * (length**0.77) * (s ** (-0.385))
    return max(tc, 2.0)


def triangular_unit_hydrograph(tc_min: float, dt_min: float) -> np.ndarray:
    """
    Build a discrete normalized SCS dimensionless triangular unit hydrograph.

    Time to peak tp = 0.5 * dt + 0.6 * tc
    Base time tb = 2.67 * tp
    Returns discrete kernel weights summing to 1.0 so runoff volume is conserved.
    """
    tp = 0.5 * dt_min + 0.6 * max(tc_min, 1.0)
    tb = 2.67 * tp
    n_bins = max(1, int(math.ceil(tb / dt_min)))

    weights = np.zeros(n_bins, dtype=float)
    for i in range(n_bins):
        t_mid = (i + 0.5) * dt_min
        if t_mid <= tp:
            weights[i] = t_mid / tp
        elif t_mid < tb:
            weights[i] = max(0.0, (tb - t_mid) / (tb - tp))

    total = float(np.sum(weights))
    if total <= 0.0:
        return np.array([1.0], dtype=float)
    return weights / total


def rational_runoff_m3s(
    intensity_mm_hr: np.ndarray | float,
    area_ha: float,
    imperviousness: float,
    base_pervious_c: float = 0.25,
) -> np.ndarray:
    """
    Rational method fallback: Q (m³/s) = C * i (mm/hr) * A (ha) / 360.

    Composite runoff coefficient C blends pervious C and impervious (0.95).
    """
    i = np.maximum(np.asarray(intensity_mm_hr, dtype=float), 0.0)
    imp = float(np.clip(imperviousness, 0.0, 1.0))
    c = imp * 0.95 + (1.0 - imp) * base_pervious_c
    return c * i * max(area_ha, 0.0) / 360.0


def compute_subcatchment_hydrograph(
    subcatchment: SubcatchmentParams,
    rainfall_intensities_mm_hr: list[float] | np.ndarray,
    dt_min: float = 10.0,
    amc: int = 2,
    ia_ratio: float = 0.2,
    prior_precip_mm: float = 0.0,
    method: str = "scs",
) -> np.ndarray:
    """
    Generate a runoff discharge hydrograph (m³/s) for a subcatchment.

    Args:
        subcatchment: Subcatchment physical parameters.
        rainfall_intensities_mm_hr: Rainfall intensity per timestep (mm/hr).
        dt_min: Timestep duration in minutes.
        amc: Antecedent Moisture Condition (1, 2, or 3).
        ia_ratio: SCS initial abstraction ratio (Ia = ia_ratio * S).
        prior_precip_mm: Antecedent storm rainfall already accumulated (mm).
        method: "scs" (default) or "rational" (fallback).

    Returns:
        1D numpy array of discharge (m³/s) of same length as input rainfall.
    """
    intensities = np.maximum(np.asarray(rainfall_intensities_mm_hr, dtype=float), 0.0)
    n_steps = len(intensities)
    if n_steps == 0:
        return np.array([], dtype=float)

    if method == "rational" or subcatchment.curve_number <= 0:
        return rational_runoff_m3s(
            intensities,
            area_ha=subcatchment.area_ha,
            imperviousness=subcatchment.imperviousness,
        )

    # Incremental rainfall depth per step (mm)
    dt_hr = dt_min / 60.0
    dt_sec = dt_min * 60.0
    area_m2 = max(subcatchment.area_ha, 0.0) * 10_000.0

    step_depths_mm = intensities * dt_hr
    cum_precip_mm = prior_precip_mm + np.cumsum(step_depths_mm)

    # Evaluate cumulative runoff including prior rainfall baseline
    cum_q_all = scs_cumulative_runoff_mm(
        np.concatenate(([prior_precip_mm], cum_precip_mm)),
        cn_ii=subcatchment.curve_number,
        amc=amc,
        ia_ratio=ia_ratio,
        imperviousness=subcatchment.imperviousness,
    )
    inc_runoff_mm = np.maximum(np.diff(cum_q_all), 0.0)

    # Convert incremental runoff depth (mm) -> volume (m³) -> instantaneous rate (m³/s)
    inc_vol_m3 = (inc_runoff_mm / 1000.0) * area_m2
    inc_rate_m3s = inc_vol_m3 / dt_sec

    # Lag and attenuate via Kirpich + triangular unit hydrograph
    flow_len = subcatchment.flow_length_m
    if flow_len is None or flow_len <= 0:
        # Approximate overland flow length ~ 1.5 * sqrt(area_m2)
        flow_len = 1.5 * math.sqrt(max(area_m2, 100.0))
    tc = kirpich_tc_min(flow_len, subcatchment.slope)
    uh = triangular_unit_hydrograph(tc, dt_min=dt_min)

    # Convolve and truncate to forecast length (track tail volume if needed, or normalize)
    convolved = np.convolve(inc_rate_m3s, uh)[:n_steps]
    return np.maximum(convolved, 0.0)
