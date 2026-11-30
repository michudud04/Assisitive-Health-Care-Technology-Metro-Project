"""Imputation of unmeasured transfers, and detour ratios derived from the measured ones.

Policies (config/imputation.yaml):
  conservative  one option: stairs, step count unknown, walker_vertical unknown,
                metres = straight-line x detour_shortest. Provenance imputed_default.
  tmb_trust     the conservative option, plus a lift option (0 steps,
                metres = straight-line x detour_stepfree, provenance imputed_tmb) if TMB flags
                both station-lines "Accessible".

detour_shortest / detour_stepfree are ASSUMPTIONS: the maximum ratio of (shortest | step-free)
walk to straight-line distance among the measured transfers, computed at runtime.
"""
from __future__ import annotations

import json
from pathlib import Path

from .load import REPORTS, Config
from .model import (WARN_LIFT, EdgeAttrs, StationLine, TEdge, TransferGraph,
                    straight_line_m)
from .transfers import shortest_path, step_free_edge

POLICIES = ("conservative", "tmb_trust")


def detour_ratios(measured: dict, stations_by_code: dict) -> dict:
    """Per measured transfer: straight-line, shortest and step-free metres and ratios."""
    rows = {}
    for tid, (t, codes, g) in measured.items():
        a = stations_by_code[codes[0][1]]
        b = stations_by_code[codes[1][1]]
        sl = straight_line_m(a, b)
        sp = shortest_path(g)
        sf = shortest_path(g, step_free_edge)
        rows[tid] = {
            "straight_line_m": round(sl, 1),
            "shortest_m": sp[0] if sp else None,
            "step_free_m": sf[0] if sf else None,
            "ratio_shortest": round(sp[0] / sl, 4) if sp else None,
            "ratio_step_free": round(sf[0] / sl, 4) if sf else None,
            "tmb_both_accessible": bool(a.tmb_accessible and b.tmb_accessible),
        }
    return rows


def summarise_ratios(rows: dict) -> dict:
    rs = [r["ratio_shortest"] for r in rows.values() if r["ratio_shortest"] is not None]
    rf = [r["ratio_step_free"] for r in rows.values() if r["ratio_step_free"] is not None]
    return {
        "detour_shortest": max(rs),
        "detour_stepfree": max(rf),
        "ratio_shortest_min": min(rs),
        "ratio_shortest_max": max(rs),
        "ratio_stepfree_min": min(rf),
        "ratio_stepfree_max": max(rf),
        "n_shortest": len(rs),
        "n_stepfree": len(rf),
    }


def register_ratios(cfg: Config, summary: dict) -> None:
    cfg.set_runtime(
        "imputation.detour_shortest", round(summary["detour_shortest"], 4), "ASSUMPTION",
        f"max shortest-walk / straight-line ratio among {summary['n_shortest']} measured transfers")
    cfg.set_runtime(
        "imputation.detour_stepfree", round(summary["detour_stepfree"], 4), "ASSUMPTION",
        f"max step-free-walk / straight-line ratio among {summary['n_stepfree']} measured transfers "
        f"that have a step-free route")


def write_prior_params(rows: dict, summary: dict, path: Path = REPORTS / "prior_params.json",
                       extra: dict = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = {}
    existing.update({
        "note": "Derived at runtime from the measured transfers (n = 5; step-free n = "
                f"{summary['n_stepfree']}). Interpretation defaults from config/interpretations.yaml.",
        "measured_transfers": rows,
        "detour": summary,
    })
    if extra:
        existing.update(extra)
    path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def imputed_graph(a: StationLine, b: StationLine, policy: str, cfg: Config) -> TransferGraph:
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy}")
    sl = straight_line_m(a, b)
    tid = f"imputed_{a.line}_{a.station_code}_{b.line}_{b.station_code}"
    edges = [TEdge("SRC", "SNK", EdgeAttrs(
        metres=round(sl * cfg.get("imputation.detour_shortest"), 1),
        steps=None, walker_vertical="unknown", mode="stairs", provenance="imputed_default",
        source_ref=f"{tid}#stairs",
        warnings=("not walked; stairs of unknown size and direction assumed",),
        assumptions=("imputation.policy", "imputation.detour_shortest"),
    ))]
    prov = "imputed_default"
    if policy == "tmb_trust" and a.tmb_accessible and b.tmb_accessible:
        edges.append(TEdge("SRC", "SNK", EdgeAttrs(
            metres=round(sl * cfg.get("imputation.detour_stepfree"), 1),
            steps=0, walker_vertical="unknown", mode="elevator", provenance="imputed_tmb",
            source_ref=f"{tid}#lift",
            warnings=("not walked; TMB lists both platforms as accessible", WARN_LIFT),
            assumptions=("imputation.policy", "imputation.detour_stepfree"),
        )))
        prov = "imputed_tmb"
    return TransferGraph(
        transfer_id=tid, station=a.name, from_code=a.station_code, to_code=b.station_code,
        source="SRC", sink="SNK", edges=tuple(edges), provenance=prov,
    )
