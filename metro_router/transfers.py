"""Parse the hand-measured transfers (data/barcelona_metro_transfers.json) into subgraphs.

Expansion rules:
  * Segments are in series, in `order`.
  * Each option of a segment is a parallel edge; a plain walk/exit/incline segment is one edge.
  * Segment distance_m is shared walking (added to every option); option distance_m is extra
    walking for that option only.
  * A segment with alternative_to [i..j] (as set in config/interpretations.yaml) runs from the
    node before segment min(i) to the node after segment max(j), in parallel with those segments.
  * Distance ranges use distance_choice (default max); '+N extra steps' count as steps by
    default.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Callable, Optional

import heapq
import yaml

from .load import DATA, Config, load_stations, load_transfers_json, normalise_name
from .model import (WARN_LIFT, WARN_VARIANT, EdgeAttrs, TEdge, TransferGraph,
                    StationLine)

ANNOTATIONS_PATH = DATA / "level_change_annotations.yaml"

# Station codes the JSON transfers must resolve to (from the task table).
EXPECTED_CODES = {
    "zona_universitaria_L3_L9": (("L3", 314), ("L9S", 918)),
    "collblanc_L9_L5": (("L9S", 916), ("L5", 515)),
    "placa_de_sants_L5_L1": (("L5", 517), ("L1", 120)),
    "espanya_L1_L3": (("L1", 122), ("L3", 321)),
    "sants_estacio_L3_L5": (("L3", 319), ("L5", 518)),
}

# interpretations.yaml namespace -> transfer id
NAMESPACE = {
    "collblanc": "collblanc_L9_L5",
    "placa_de_sants": "placa_de_sants_L5_L1",
    "espanya": "espanya_L1_L3",
    "sants_estacio": "sants_estacio_L3_L5",
}

# Allowed values per toggle. Evaluation runs every combination.
TOGGLE_CHOICES = {
    "interp.collblanc.seg5_replaces": [[3, 4], [3], [4], None],
    "interp.collblanc.seg6_on_route": [True, False],
    "interp.placa_de_sants.seg8_walker_vertical": ["down", "up", "unknown"],
    "interp.placa_de_sants.seg9_seg11_alternatives": ["none", "unrecorded"],
    "interp.placa_de_sants.gap_platform": ["both", "L5", "L1"],
    "interp.espanya.seg6_replaces": [[5, 7], [5], [7], None],
    "interp.espanya.seg2_elevator_on_route": [False, True],
    "interp.espanya.gap_platform": ["both", "L1", "L3"],
    "interp.sants_estacio.seg2_replaces": [[3], None],
    "interp.sants_estacio.seg5_lift_on_route": [False, True],
}
PARSING_CHOICES = {
    "interp.parsing.distance_choice": ["max", "min"],
    "interp.parsing.extra_steps_as_steps": [True, False],
}

# What each toggle may change: (transfer_id, segment orders) or ("platform", station name).
TOGGLE_AFFECTS = {
    "interp.collblanc.seg5_replaces": ("collblanc_L9_L5", {5}),
    "interp.collblanc.seg6_on_route": ("collblanc_L9_L5", {6}),
    "interp.placa_de_sants.seg8_walker_vertical": ("placa_de_sants_L5_L1", {8}),
    "interp.placa_de_sants.seg9_seg11_alternatives": ("placa_de_sants_L5_L1", {9, 11}),
    "interp.placa_de_sants.gap_platform": ("platform", "Plaça de Sants"),
    "interp.espanya.seg6_replaces": ("espanya_L1_L3", {6}),
    "interp.espanya.seg2_elevator_on_route": ("espanya_L1_L3", {2}),
    "interp.espanya.gap_platform": ("platform", "Espanya"),
    "interp.sants_estacio.seg2_replaces": ("sants_estacio_L3_L5", {2}),
    "interp.sants_estacio.seg5_lift_on_route": ("sants_estacio_L3_L5", {5}),
}

# Open questions ("<id>#q<n>", 1-based index into the JSON list) -> segments they concern.
# "platform" = the train-platform gap / boarding point; "all" = every edge of the transfer.
OPEN_QUESTION_SEGMENTS = {
    "collblanc_L9_L5#q1": {3, 4, 5},
    "collblanc_L9_L5#q2": {2, 6},
    "collblanc_L9_L5#q3": "platform",
    "placa_de_sants_L5_L1#q1": {8},
    "placa_de_sants_L5_L1#q2": {9, 11},
    "placa_de_sants_L5_L1#q3": "platform",
    "espanya_L1_L3#q1": "all",
    "espanya_L1_L3#q2": {5, 6, 7},
    "espanya_L1_L3#q3": "platform",
    "espanya_L1_L3#q4": "platform",
    "espanya_L1_L3#x1": {2},
    "sants_estacio_L3_L5#q1": "all",
    "sants_estacio_L3_L5#q2": {2, 3},
    "sants_estacio_L3_L5#q3": {3},
    "sants_estacio_L3_L5#q4": {5},
}
# Open questions raised while parsing, not present in the JSON.
EXTRA_OPEN_QUESTIONS = {
    "espanya_L1_L3#x1": "Segment 2 mentions a lift that 'isn't needed'; its location and walking "
                        "distance were not recorded, so it is not used as a route option by default.",
}

# Best inference of the walker's vertical direction per level-change segment.
INFERRED_VERTICAL = {
    ("zona_universitaria_L3_L9", 1): ("up", "37 steps leaving the L3 platform; the route climbs to "
                                      "the top of the level-3 lift (segment 6: elevator 3 -> -1)"),
    ("zona_universitaria_L3_L9", 3): ("up", "between segment 1 and segment 4 ('escalator going up'), "
                                      "before the level-3 lift top"),
    ("zona_universitaria_L3_L9", 4): ("up", "'escalator going up' offered as the step-free option "
                                      "suggests the walker goes up"),
    ("zona_universitaria_L3_L9", 6): ("down", "elevator 3 -> -1"),
    ("collblanc_L9_L5", 2): ("up", "WEAK: chain of 6 escalators from the L9S platform, followed by "
                             "'escalator up' in segment 6; assumes L9S is below L5 here"),
    ("collblanc_L9_L5", 6): ("up", "'Escalator up or stairs' suggests the walker goes up"),
    ("placa_de_sants_L5_L1", 2): ("up", "'Escalator up or stairs' suggests the walker goes up"),
    ("placa_de_sants_L5_L1", 3): ("up", "after segment 2 (up), before the exit (segment 4); the "
                                  "route leaves the station"),
    ("placa_de_sants_L5_L1", 6): ("up", "last staircase before the outdoor walk; the route leaves "
                                  "the station towards street level"),
    ("placa_de_sants_L5_L1", 8): ("down", "after the outdoor walk the route re-enters and goes down to "
                                  "L1 (JSON open question 1); the escalator is listed as 'up'"),
    ("placa_de_sants_L5_L1", 9): ("down", "after re-entering, on the way down to the L1 platform"),
    ("placa_de_sants_L5_L1", 11): ("down", "last staircase before the L1 platform, after re-entering"),
    ("espanya_L1_L3", 2): ("unknown", "no cue: 4 steps or a ramp, direction not recorded"),
    ("espanya_L1_L3", 6): ("up", "lift branch replacing segment 7 ('Escalator up or stairs')"),
    ("espanya_L1_L3", 7): ("up", "'Escalator up or stairs' suggests the walker goes up"),
    ("sants_estacio_L3_L5", 2): ("up", "lift branch replacing segment 3 ('Escalator up or stairs')"),
    ("sants_estacio_L3_L5", 3): ("up", "'Escalator up or stairs' suggests the walker goes up"),
}


# ------------------------------------------------------------------ resolving codes

def json_line_to_line(json_line: str) -> str:
    """'L9' in the JSON means L9S at both of its stations."""
    return "L9S" if json_line == "L9" else json_line


def resolve_codes(t: dict, stations: list) -> tuple:
    """((from_line, from_code), (to_line, to_code)) resolved by (name, line) from stations.csv."""
    out = []
    for key in ("from_line", "to_line"):
        line = json_line_to_line(t[key])
        hits = [s for s in stations
                if s.line == line and normalise_name(s.name) == normalise_name(t["station"])]
        assert len(hits) == 1, f"{t['id']}: cannot resolve {t['station']} on {line}: {hits}"
        out.append((line, hits[0].station_code))
    res = tuple(out)
    assert res == EXPECTED_CODES[t["id"]], f"{t['id']}: resolved {res}, expected {EXPECTED_CODES[t['id']]}"
    return res


# ------------------------------------------------------------------ annotations

def default_annotations(transfers_json: dict) -> list:
    entries = []
    for t in transfers_json["transfers"]:
        for s in t["segments"]:
            if s["type"] != "level_change":
                continue
            vert, cue = INFERRED_VERTICAL.get((t["id"], s["order"]), ("unknown", "no cue"))
            entries.append({
                "transfer_id": t["id"],
                "order": s["order"],
                "description": s["description"],
                "walker_vertical": vert,
                "inferred_from": cue,
                "confirmed": False,
            })
    return entries


ANNOTATION_HEADER = """\
# Direction of travel of the WALKER (not the escalator) at every level-change segment,
# in the measured direction of each transfer (from_line -> to_line).
# Generated by `python -m metro_router annotations`. Edit by hand:
#   walker_vertical: up | down | unknown
#   confirmed: true once a team member has checked it (on site or in the original notes).
# While network.trust_unconfirmed_directions is false, unconfirmed entries count as "unknown".
"""


def write_annotations(path: Path = ANNOTATIONS_PATH, force: bool = False) -> bool:
    if path.exists() and not force:
        return False
    entries = default_annotations(load_transfers_json())
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(ANNOTATION_HEADER)
        yaml.safe_dump({"annotations": entries}, fh, sort_keys=False, allow_unicode=True, width=100)
    return True


def load_annotations(path: Path = ANNOTATIONS_PATH) -> dict:
    """(transfer_id, order) -> entry. Falls back to the inferred defaults if the file is absent."""
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            entries = (yaml.safe_load(fh) or {}).get("annotations", [])
    else:
        entries = default_annotations(load_transfers_json())
    return {(e["transfer_id"], int(e["order"])): e for e in entries}


# ------------------------------------------------------------------ expansion helpers

def _dist(d: Optional[dict], choice: str) -> tuple:
    """(metres, warnings, used_range) for a {min,max,approx} distance or None."""
    if not d:
        return 0.0, (), False
    lo, hi = float(d["min"]), float(d["max"])
    m = hi if choice == "max" else lo
    warns = []
    if d.get("approx"):
        warns.append("distance approximate (≈)")
    if lo != hi:
        warns.append(f"distance recorded as {lo:g}-{hi:g} m; using {choice}")
    return m, tuple(warns), lo != hi


def _segment_question_ids(tid: str, order: int) -> tuple:
    out = []
    for qid, segs in OPEN_QUESTION_SEGMENTS.items():
        if not qid.startswith(tid + "#"):
            continue
        if segs == "all" or (isinstance(segs, set) and order in segs):
            out.append(qid)
    return tuple(out)


def platform_question_ids(tid: str) -> tuple:
    return tuple(q for q, s in OPEN_QUESTION_SEGMENTS.items()
                 if q.startswith(tid + "#") and s == "platform")


def open_question_text(transfers_json: dict) -> dict:
    out = dict(EXTRA_OPEN_QUESTIONS)
    for t in transfers_json["transfers"]:
        for i, q in enumerate(t["open_questions"], 1):
            out[f"{t['id']}#q{i}"] = q
    return out


def _toggle_keys_for(tid: str, order: int) -> tuple:
    return tuple(k for k, (t, segs) in TOGGLE_AFFECTS.items()
                 if t == tid and isinstance(segs, set) and order in segs)


def _apply_toggles(t: dict, cfg: Config, variant: str) -> list:
    """Return the segment list after applying interpretation toggles. Each seg gets 'alt'."""
    tid = t["id"]
    segs = copy.deepcopy(sorted(t["segments"], key=lambda s: s["order"]))
    for s in segs:
        s["alt"] = s.get("alternative_to")
        s["extra_warnings"] = []
    by = {s["order"]: s for s in segs}

    if tid == "collblanc_L9_L5":
        by[5]["alt"] = cfg.get("interp.collblanc.seg5_replaces")
        if not cfg.get("interp.collblanc.seg6_on_route"):
            segs = [s for s in segs if s["order"] != 6]
        if variant == "other_direction":
            keep = {1, 2, 3, 6}
            alt5 = by[5]["alt"]
            if alt5 and set(alt5) <= keep:
                keep.add(5)
            segs = [s for s in segs if s["order"] in keep]
            for s in segs:
                s["extra_warnings"].append(WARN_VARIANT)
    elif tid == "espanya_L1_L3":
        by[6]["alt"] = cfg.get("interp.espanya.seg6_replaces")
        if not cfg.get("interp.espanya.seg2_elevator_on_route"):
            by[2]["options"] = [o for o in by[2]["options"] if o["mode"] != "elevator"]
        else:
            by[2]["extra_warnings"].append("lift location and walking distance not recorded")
    elif tid == "sants_estacio_L3_L5":
        by[2]["alt"] = cfg.get("interp.sants_estacio.seg2_replaces")
        if cfg.get("interp.sants_estacio.seg5_lift_on_route"):
            by[5]["options"] = [{"mode": "elevator"}]
            by[5]["type"] = "level_change"
    elif tid == "placa_de_sants_L5_L1":
        if cfg.get("interp.placa_de_sants.seg9_seg11_alternatives") == "unrecorded":
            for o in (9, 11):
                by[o]["options"] = by[o]["options"] + [{"mode": "elevator", "_hypothetical": True}]
    for s in segs:
        if s["alt"] is not None:
            s["alt"] = [int(x) for x in s["alt"]]
    return segs


def _vertical(tid: str, order: int, annotations: dict, cfg: Config) -> tuple:
    """(effective, annotated, confirmed, assumption_ids)."""
    entry = annotations.get((tid, order))
    if entry is None:
        return "unknown", "unknown", False, ()
    annotated = entry["walker_vertical"]
    assumptions = []
    if tid == "placa_de_sants_L5_L1" and order == 8:
        annotated = cfg.get("interp.placa_de_sants.seg8_walker_vertical")
        assumptions.append("interp.placa_de_sants.seg8_walker_vertical")
    confirmed = bool(entry.get("confirmed"))
    trust = bool(cfg.get("network.trust_unconfirmed_directions"))
    if confirmed or annotated == "unknown":
        effective = annotated
    else:
        assumptions.append("network.trust_unconfirmed_directions")
        effective = annotated if trust else "unknown"
    return effective, annotated, confirmed, tuple(assumptions)


# ------------------------------------------------------------------ expansion

def expand_transfer(t: dict, cfg: Config, annotations: dict, variant: str = "default",
                    codes: Optional[tuple] = None) -> TransferGraph:
    """Expand one JSON transfer into a TransferGraph (measured direction)."""
    tid = t["id"]
    choice = cfg.get("interp.parsing.distance_choice", "max")
    count_extra = cfg.get("interp.parsing.extra_steps_as_steps", True)
    segs = _apply_toggles(t, cfg, variant)

    main = [s for s in segs if s["alt"] is None]
    main_orders = [s["order"] for s in main]
    node_before, node_after = {}, {}
    prev = "SRC"
    for i, s in enumerate(main):
        node_before[s["order"]] = prev
        nxt = "SNK" if i == len(main) - 1 else f"{tid}:after{s['order']}"
        node_after[s["order"]] = nxt
        prev = nxt

    base_warn = []
    if not t.get("lines_verified", True):
        base_warn.append("lines deduced from route order, not written in the notes")

    edges = []
    for s in segs:
        order = s["order"]
        if s["alt"] is None:
            u, v = node_before[order], node_after[order]
        else:
            if not set(s["alt"]) <= set(main_orders):
                continue  # replaced segments not on this variant
            idx = [main_orders.index(o) for o in s["alt"]]
            if sorted(idx) != list(range(min(idx), max(idx) + 1)):
                raise ValueError(f"{tid} segment {order}: alternative_to {s['alt']} not contiguous")
            u = node_before[main_orders[min(idx)]]
            v = node_after[main_orders[max(idx)]]

        shared, shared_warn, shared_range = _dist(s.get("distance_m"), choice)
        eff, annotated, confirmed, v_assump = _vertical(tid, order, annotations, cfg)
        qids = _segment_question_ids(tid, order)
        toggles = _toggle_keys_for(tid, order)
        barriers = tuple(b["type"] for b in s.get("barriers", []))
        seg_warn = list(base_warn) + list(s["extra_warnings"]) + list(shared_warn)
        if s["type"] == "level_change" and not confirmed and annotated != "unknown":
            seg_warn.append("walker direction inferred, not confirmed"
                            + ("" if eff != "unknown" else " (treated as unknown)"))
        for b in s.get("barriers", []):
            seg_warn.append(f"barrier: {b['type']}" + (f" ({b['notes']})" if b.get("notes") else ""))
        if s.get("outdoor"):
            seg_warn.append("outdoor walk")
        common = dict(barriers=barriers, outdoor=bool(s.get("outdoor")), provenance="measured",
                      open_question_ids=qids, annotated_vertical=annotated,
                      vertical_confirmed=confirmed)
        base_assump = list(toggles) + (["interp.parsing.distance_choice"] if shared_range else [])

        options = s.get("options") or []
        if not options:
            mode = {"walk": "walk", "exit": "exit", "incline": "incline",
                    "arrival": "walk"}.get(s["type"], "walk")
            w = list(seg_warn)
            if mode == "incline":
                w.append("incline: gradient and length not recorded")
            edges.append(TEdge(u, v, EdgeAttrs(
                metres=shared, steps=0, walker_vertical=eff if mode == "incline" else "unknown",
                mode=mode, source_ref=f"{tid}#{order}", warnings=tuple(w),
                assumptions=tuple(base_assump) + (v_assump if mode == "incline" else ()), **common)))
            continue

        for i, o in enumerate(options, 1):
            extra, extra_warn, extra_range = _dist(o.get("distance_m"), choice)
            w = list(seg_warn) + list(extra_warn)
            assump = list(base_assump) + list(v_assump)
            if extra_range and "interp.parsing.distance_choice" not in assump:
                assump.append("interp.parsing.distance_choice")
            mode = o["mode"]
            steps, running = 0, None
            prov = "measured"
            ref = f"{tid}#{order}.{i}"
            if mode == "stairs":
                steps = int(o["steps"])
                if o.get("extra_steps"):
                    assump.append("interp.parsing.extra_steps_as_steps")
                    if count_extra:
                        steps += int(o["extra_steps"])
                    w.append(f"'+{o['extra_steps']}' recorded as extra step(s)/paces; "
                             f"{'counted' if count_extra else 'not counted'} as steps")
            elif mode == "escalator":
                running = o.get("direction")
                if running is None:
                    w.append("escalator running direction not recorded (unusable)")
                if o.get("count", 1) > 1 and "chain" in s["description"].lower():
                    w.append(f"chain of {o['count']} escalators")
            elif mode == "elevator":
                w.append(WARN_LIFT)
                if o.get("_hypothetical"):
                    prov = "imputed_default"
                    ref = f"{tid}#{order}.h"
                    w.append("hypothetical step-free option: not recorded (sensitivity only)")
            edges.append(TEdge(u, v, EdgeAttrs(
                metres=shared + extra, steps=steps, walker_vertical=eff, mode=mode,
                escalator_running=running, source_ref=ref, warnings=tuple(w),
                assumptions=tuple(dict.fromkeys(assump)),
                **{**common, "provenance": prov})))

    from_code = codes[0][1] if codes else EXPECTED_CODES[tid][0][1]
    to_code = codes[1][1] if codes else EXPECTED_CODES[tid][1][1]
    return TransferGraph(
        transfer_id=tid, station=t["station"], from_code=from_code, to_code=to_code,
        source="SRC", sink="SNK", edges=tuple(edges), provenance="measured", variant=variant,
        warnings=tuple(base_warn) + ((WARN_VARIANT,) if variant != "default" else ()),
    )


# ------------------------------------------------------------------ path helpers

def step_free_edge(e: TEdge) -> bool:
    """No stairs and no escalators (the regression 'step-free walk')."""
    return e.attrs.mode not in ("stairs", "escalator") and not e.attrs.high_step_cm


def shortest_path(g: TransferGraph, edge_ok: Callable = lambda e: True) -> Optional[tuple]:
    """(metres, [TEdge]) of the shortest SRC->SNK path using only edges with edge_ok, or None."""
    dist = {g.source: 0.0}
    prev = {}
    heap = [(0.0, 0, g.source)]
    tie = 0
    while heap:
        d, _, n = heapq.heappop(heap)
        if d > dist.get(n, float("inf")):
            continue
        if n == g.sink:
            path, cur = [], n
            while cur != g.source:
                e = prev[cur]
                path.append(e)
                cur = e.u
            return d, path[::-1]
        for e in g.out_edges(n):
            if not edge_ok(e):
                continue
            nd = d + e.attrs.metres
            if nd < dist.get(e.v, float("inf")):
                dist[e.v] = nd
                prev[e.v] = e
                tie += 1
                heapq.heappush(heap, (nd, tie, e.v))
    return None


def all_paths(g: TransferGraph) -> list:
    """Every SRC->SNK path (transfer subgraphs are small DAGs)."""
    out = []

    def rec(n, acc):
        if n == g.sink:
            out.append(list(acc))
            return
        for e in g.out_edges(n):
            acc.append(e)
            rec(e.v, acc)
            acc.pop()
    rec(g.source, [])
    return out


def load_measured(cfg: Config, annotations: Optional[dict] = None,
                  stations: Optional[list] = None) -> dict:
    """transfer_id -> (json transfer, codes, default TransferGraph)."""
    data = load_transfers_json()
    stations = stations if stations is not None else load_stations()
    annotations = annotations if annotations is not None else load_annotations()
    out = {}
    for t in data["transfers"]:
        codes = resolve_codes(t, stations)
        out[t["id"]] = (t, codes, expand_transfer(t, cfg, annotations, codes=codes))
    return out
