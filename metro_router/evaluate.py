"""Evaluation: writes reports/evaluation.md (python -m metro_router evaluate).

Sections: coverage, brute-force oracle, hand routes (R2), baseline planner, TMB agreement,
interpretation sensitivity, leave-one-transfer-out, prospective predictions. No network calls.
"""
from __future__ import annotations

import csv
import itertools
import json
import random
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from typing import Optional

from .load import DATA, REPORTS, ROOT, Config, load_stations, load_transfers_json, normalise_name
from .network import Network, build_network, direction_towards, line_sequences
from .profiles import (EPS, Profile, ProfileSet, counts_as_unverified_element, edge_cost,
                       edge_violations, gap_cost, gap_violations, load_profiles)
from .search import Planner
from .transfers import (TOGGLE_CHOICES, all_paths, expand_transfer, load_annotations,
                        resolve_codes, shortest_path, step_free_edge)

HAND_TEMPLATE = DATA / "hand_routes_template.csv"
HAND_FILLED = DATA / "hand_routes.csv"
PREDICTIONS = ROOT / "predictions"
MEASURED_STATIONS = ("Zona Universitària", "Collblanc", "Plaça de Sants", "Espanya", "Sants Estació")

# The sanity-check profile from the task: no stairs, no escalators, no high steps.
SANITY = Profile("sanity_no_stairs_no_escalators_no_high_steps", max_steps_up_per_flight=0,
                 max_steps_down_per_flight=0, escalator_up_ok=False, escalator_down_ok=False,
                 max_step_height_cm=0)


# ------------------------------------------------------------------ oracle

class Oracle:
    """Brute force: enumerate every simple path (no platform node repeated) with at most
    max_transfers transfers on the expanded graph (every internal path of every transfer),
    and keep the cheapest feasible one per destination. Shares only the per-element cost and
    feasibility rules with the planner, none of its search logic."""

    def __init__(self, net: Network, profile: Profile, mode: str = "platform"):
        self.net, self.p, self.mode = net, profile, mode
        self._paths = {}

    def _internal_paths(self, g) -> list:
        """All feasible internal paths of g as (cost, metres, unverified); exact duplicates merged."""
        if id(g) not in self._paths:
            p = self.p
            seen = set()
            for path in all_paths(g):
                if any(edge_violations(e.attrs, p) for e in path):
                    continue
                m = sum(e.attrs.metres for e in path)
                if p.max_walk_per_transfer_m is not None and m > p.max_walk_per_transfer_m + EPS:
                    continue
                c = sum(edge_cost(e.attrs, p, self.net.unknown_flight_steps) for e in path)
                u = sum(int(counts_as_unverified_element(e.attrs)) for e in path)
                seen.add((round(c, 9), round(m, 9), u))
            self._paths[id(g)] = (g, sorted(seen))
        return self._paths[id(g)][1]

    def _gap(self, key):
        pl = self.net.platforms[key]
        if gap_violations(pl.boarding_gap_cm, pl.gap_provenance, self.p, "gap"):
            return None
        return gap_cost(pl.boarding_gap_cm, pl.gap_provenance, self.p)

    def _access(self, code):
        out = []
        for a in self.net.access.get(code, ()):
            if not edge_violations(a, self.p):
                out.append((edge_cost(a, self.p, self.net.unknown_flight_steps), a.metres,
                            int(counts_as_unverified_element(a))))
        return out

    def best_from(self, origin_group: int) -> dict:
        """dest_group -> (cost, unverified, transfers) of the cheapest feasible route."""
        net, p = self.net, self.p
        best = {}

        def walk_ok(w):
            return p.max_walk_total_m is None or w <= p.max_walk_total_m + EPS

        def record(key, cost, walk, transfers, unv):
            group = net.platforms[key].group_code
            if group == origin_group:
                return
            alight = self._gap(key)
            if alight is None:
                return
            ends = [(alight[0], 0.0, alight[1])]
            if self.mode == "street":
                ends = [(alight[0] + c, m, alight[1] + u) for c, m, u in self._access(key[0])]
            for c, m, u in ends:
                if not walk_ok(walk + m):
                    continue
                cand = (round(cost + c, 6), unv + u, transfers)
                if group not in best or cand < best[group]:
                    best[group] = cand

        def dfs(key, onboard, cost, walk, transfers, unv, visited):
            if onboard:
                record(key, cost, walk, transfers, unv)
            for r in net.ride_out.get(key, ()):
                if r.to_key in visited:
                    continue
                visited.add(r.to_key)
                dfs(r.to_key, True, cost + p.w_ride_second * r.seconds, walk, transfers, unv, visited)
                visited.discard(r.to_key)
            if not onboard or transfers >= p.max_transfers:
                return
            alight = self._gap(key)
            if alight is None:
                return
            for to_key, g in net.transfer_out.get(key, ()):
                if to_key in visited:
                    continue
                board = self._gap(to_key)
                if board is None:
                    continue
                for c, m, u in self._internal_paths(g):
                    if not walk_ok(walk + m):
                        continue
                    visited.add(to_key)
                    dfs(to_key, False, cost + c + p.w_transfer + alight[0] + board[0], walk + m,
                        transfers + 1, unv + u + alight[1] + board[1], visited)
                    visited.discard(to_key)

        for key in net.group_platforms(origin_group):
            if not net.departing(key):
                continue
            board = self._gap(key)
            if board is None:
                continue
            starts = [(board[0], 0.0, board[1])]
            if self.mode == "street":
                starts = [(board[0] + c, m, board[1] + u) for c, m, u in self._access(key[0])]
            for c, m, u in starts:
                if walk_ok(m):
                    dfs(key, False, c, m, 0, u, {key})
        return best


# ------------------------------------------------------------------ helpers

def _md(x) -> str:
    """Escape a value for a Markdown table cell (station names can contain '|')."""
    return str(x).replace("|", "\\|")


def _pct(x) -> str:
    return "–" if x is None else f"{100 * x:.1f} %"


def measured_groups(net: Network) -> list:
    names = {normalise_name(n) for n in MEASURED_STATIONS}
    return sorted(g for g, n in net.group_names.items() if normalise_name(n) in names)


def all_pairs(net: Network) -> list:
    return [(o, d) for o in net.groups for d in net.groups if o != d]


def feasible_pairs(net: Network, profile: Profile, mode: str) -> set:
    planner = Planner(net, profile, mode)
    out = set()
    for o in net.groups:
        for d, r in planner.routes_from(o).items():
            if r is not None:
                out.add((o, d))
    return out


def git_hash() -> tuple:
    try:
        h = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                           timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                                    capture_output=True, text=True, timeout=10).stdout.strip())
        return h or "unknown", dirty
    except (OSError, subprocess.SubprocessError):
        return "unknown", True


# ------------------------------------------------------------------ 1. coverage

def coverage(cfg: Config, profiles: ProfileSet) -> dict:
    rows = []
    n = None
    for policy in ("conservative", "tmb_trust"):
        net = build_network(cfg.with_overrides({}), policy=policy)
        n = len(all_pairs(net))
        for mode in ("platform", "street"):
            for name, p in list(profiles.profiles.items()) + [(SANITY.name, SANITY)]:
                k = len(feasible_pairs(net, p, mode))
                rows.append({"profile": name, "policy": policy, "mode": mode, "feasible": k,
                             "pairs": n, "share": k / n})
    # Sanity check as defined in the task: street mode with the per-station-line TMB flags
    # (not the per-entrance files), and the same with the Espanya step on both platforms.
    sanity, explain = [], []
    for policy in ("conservative", "tmb_trust"):
        net = build_network(cfg.with_overrides({}), policy=policy, street_access="tmb_flags")
        k = len(feasible_pairs(net, SANITY, "street"))
        sanity.append({"policy": policy, "feasible": k, "share": k / n})
        net = build_network(cfg.with_overrides({"interp.espanya.gap_platform": "both"}), policy=policy,
                            street_access="tmb_flags")
        k = len(feasible_pairs(net, SANITY, "street"))
        explain.append({"policy": policy, "feasible": k, "share": k / n})
    source = build_network(cfg.with_overrides({})).access_source
    return {"rows": rows, "sanity_tmb_flags": sanity, "sanity_espanya_gap_both": explain, "pairs": n,
            "street_access_source": source}


# ------------------------------------------------------------------ 2. oracle

def oracle_check(cfg: Config, profiles: ProfileSet, seed, n_sample: int) -> dict:
    t0 = time.time()
    out = {"policies": {}, "mismatches": []}
    for policy in ("conservative", "tmb_trust"):
        net = build_network(cfg.with_overrides({}), policy=policy)
        mg = set(measured_groups(net))
        touching = {(o, d) for o, d in all_pairs(net) if o in mg or d in mg}
        others = sorted(set(all_pairs(net)) - touching)
        sample = set(random.Random(f"{seed}:oracle:{policy}").sample(others, min(n_sample, len(others))))
        tested = touching | sample
        by_origin = defaultdict(set)
        for o, d in tested:
            by_origin[o].add(d)
        checks = 0
        for mode in ("platform", "street"):
            for name, p in profiles.profiles.items():
                planner = Planner(net, p, mode)
                for o, dests in sorted(by_origin.items()):
                    routes = planner.routes_from(o, sorted(dests))
                    best = Oracle(net, p, mode).best_from(o)
                    for d in dests:
                        r = routes[d]
                        got = None if r is None else (round(r.cost, 6), r.unverified, r.transfers)
                        want = best.get(d)
                        checks += 1
                        if got != want:
                            out["mismatches"].append({"policy": policy, "mode": mode, "profile": name,
                                                      "from": net.group_names[o], "to": net.group_names[d],
                                                      "planner": got, "oracle": want})
        out["policies"][policy] = {"pairs_touching_measured": len(touching), "sampled_other_pairs": len(sample),
                                   "checks": checks}
    out["seconds"] = round(time.time() - t0, 1)
    return out


# ------------------------------------------------------------------ 3. hand routes (R2)

def r2_pairs(net: Network) -> list:
    """The R2 set: every directed transfer at the 5 walked stations, split by the platform
    direction where the walk-through distinguishes it (Collblanc L5)."""
    seqs = line_sequences(load_stations())
    out = []
    for (a, b), dt in sorted(net.transfers.items(), key=lambda kv: (kv[1].station, kv[0])):
        if dt.provenance not in ("measured", "derived_reverse"):
            continue
        sa, sb = net.stations[a], net.stations[b]
        variants = {}
        for (da, db), g in sorted(dt.variants.items()):
            variants.setdefault(g.variant, []).append((da, db, g))
        if len(variants) == 1:
            da, db, g = next(iter(variants.values()))[0]
            out.append({"from": f"{sa.name} {sa.line}", "to": f"{sb.name} {sb.line}", "key": (a, b),
                        "combo": (da, db)})
            continue
        # direction matters: label the L5 platform by the terminus its trains run towards
        for _variant, items in sorted(variants.items()):
            da, db, g = items[0]
            if dt.provenance == "measured":
                tow = [s.name for s in seqs[sb.line]][-1 if db == "+" else 0]
                out.append({"from": f"{sa.name} {sa.line}", "to": f"{sb.name} {sb.line} platform towards {tow}",
                            "key": (a, b), "combo": (da, db)})
            else:
                tow = [s.name for s in seqs[sa.line]][-1 if da == "+" else 0]
                out.append({"from": f"{sa.name} {sa.line} platform towards {tow}", "to": f"{sb.name} {sb.line}",
                            "key": (a, b), "combo": (da, db)})
    return out


def write_hand_template(net: Network, profiles: ProfileSet, path: Path = HAND_TEMPLATE) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["from", "to", "profile", "expected_route", "steps_up", "steps_down", "metres", "chooser"])
        for pair in r2_pairs(net):
            for name in profiles.profiles:
                w.writerow([pair["from"], pair["to"], name, "", "", "", "", ""])


def r2_answer(net: Network, planner: Planner, pair: dict) -> dict:
    a, b = pair["key"]
    da, db = pair["combo"]
    g = net.transfers[(a, b)].variants[(da, db)]
    ga = planner._gap((a, da), "alight")
    gb = planner._gap((b, db), "board")
    l1 = planner.l1(g)
    if ga is None or gb is None or not l1:
        reasons = []
        if ga is None:
            reasons.append("train-platform step at the arrival platform")
        if gb is None:
            reasons.append("train-platform step at the departure platform")
        if not l1:
            reasons.append("no allowed path through the transfer")
        return {"feasible": False, "route": "NO ROUTE", "why": "; ".join(reasons)}
    best = l1[0]
    up = sum(e.attrs.steps or 0 for e in best.edges if e.attrs.mode == "stairs" and e.attrs.walker_vertical == "up")
    down = sum(e.attrs.steps or 0 for e in best.edges if e.attrs.mode == "stairs" and e.attrs.walker_vertical == "down")
    return {"feasible": True, "route": ";".join(r.split("#")[1] for r in best.refs), "steps_up": up,
            "steps_down": down, "metres": round(best.metres, 1)}


def r2_answers(net: Network, profiles: ProfileSet) -> dict:
    out = {}
    for name, p in profiles.profiles.items():
        planner = Planner(net, p)
        for pair in r2_pairs(net):
            out[(pair["from"], pair["to"], name)] = r2_answer(net, planner, pair)
    return out


def _hand_path(g, refs: list):
    """Edges of g that follow the walk-through refs in order from SRC to SNK, or None."""
    node, edges = g.source, []
    for ref in refs:
        nxt = [e for e in g.edges if e.u == node and e.attrs.source_ref.split("#")[1].upper() == ref.upper()]
        if not nxt:
            return None
        edges.append(nxt[0])
        node = nxt[0].v
    return edges if node == g.sink else None


def explain_disagreement(net: Network, profile: Profile, pair: dict, refs: list, ans: dict) -> tuple:
    """(category, detail) for a hand route that differs from the planner's answer."""
    a, b = pair["key"]
    da, db = pair["combo"]
    g = net.transfers[(a, b)].variants[(da, db)]
    planner = Planner(net, profile)
    if refs == ["NO ROUTE"]:
        return ("hand: no route; planner: an allowed route",
                f"planner's route {ans['route']} passes every limit of the profile")
    path = _hand_path(g, refs)
    if path is None:
        return ("hand route is not a path in the data", "segments do not connect as written")
    reasons = []
    for key, what in (((a, da), "arrival platform"), ((b, db), "departure platform")):
        pl = net.platforms[key]
        reasons += [f"{what}: {r}" for r in gap_violations(pl.boarding_gap_cm, pl.gap_provenance, profile, "step")]
    for e in path:
        reasons += [f"{e.attrs.source_ref.split('#')[1]}: {r}" for r in edge_violations(e.attrs, profile)]
    metres = sum(e.attrs.metres for e in path)
    if profile.max_walk_per_transfer_m is not None and metres > profile.max_walk_per_transfer_m + EPS:
        reasons.append(f"walk {metres:g} m > {profile.max_walk_per_transfer_m:g} m")
    if reasons:
        return ("hand route breaks the profile's limits", "; ".join(dict.fromkeys(reasons)))
    if not ans["feasible"]:
        return ("planner missed an allowed route (bug)", "")
    cost = sum(edge_cost(e.attrs, profile, net.unknown_flight_steps) for e in path)
    best = planner.l1(g)[0].cost
    return ("both allowed; the planner's is cheaper under the cost weights",
            f"cost {cost:.0f} (hand) vs {best:.0f} (planner)")


def hand_route_agreement(net: Network, profiles: ProfileSet, path: Path = HAND_FILLED) -> dict:
    if not path.exists():
        return {"filled": False}
    answers = r2_answers(net, profiles)
    pairs = {(p["from"], p["to"]): p for p in r2_pairs(net)}
    rows, agree_route, agree_numbers, n = [], 0, 0, 0
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if not (r.get("expected_route") or "").strip():
                continue
            key = (r["from"].strip(), r["to"].strip(), r["profile"].strip())
            ans = answers.get(key)
            if ans is None:
                rows.append({**r, "status": "row does not match an R2 pair"})
                continue
            n += 1
            exp = [x.strip() for x in r["expected_route"].replace(",", ";").split(";") if x.strip()]
            got = ans["route"].split(";") if ans["feasible"] else ["NO ROUTE"]
            same = [x.upper() for x in exp] == [x.upper() for x in got]
            agree_route += same
            ok_numbers = None
            if same and ans["feasible"] and r.get("metres"):
                try:
                    ok_numbers = (abs(int(r["steps_up"] or 0) - ans["steps_up"]) <= 1
                                  and abs(int(r["steps_down"] or 0) - ans["steps_down"]) <= 1
                                  and abs(float(r["metres"]) - ans["metres"]) <= 0.1 * max(float(r["metres"]), 1e-9))
                except ValueError:
                    ok_numbers = None
            agree_numbers += bool(ok_numbers)
            why = ("", "")
            if not same:
                why = explain_disagreement(net, profiles[key[2]], pairs[key[:2]], exp, ans)
            rows.append({**r, "planner": ans["route"], "same_route": same, "numbers_within_R2_tolerance": ok_numbers,
                         "category": why[0], "detail": why[1]})
    cats = Counter(r["category"] for r in rows if r.get("category"))
    n_feasible = sum(1 for r in rows if r.get("numbers_within_R2_tolerance") is not None)
    return {"filled": True, "rows": rows, "n": n, "same_route": agree_route, "numbers_ok": agree_numbers,
            "numbers_compared": n_feasible, "categories": dict(cats.most_common())}


# ------------------------------------------------------------------ 4. baseline

def baseline_profile(cfg: Config) -> Profile:
    return Profile("baseline_standard_planner", w_metre=0, w_step_up=0, w_step_down=0, w_escalator=0,
                   w_lift=0, w_transfer=float(cfg.get("eval.baseline_transfer_penalty_s")),
                   w_ride_second=1.0, w_unverified=0)


def _failure_causes(planner: Planner, route) -> set:
    net, p = planner.net, planner.p
    causes = set()

    def gap(key):
        if planner._gap(key, "gap") is None:
            prov = net.platforms[key].gap_provenance
            causes.add("train-platform step (measured)" if prov == "measured"
                       else "train-platform step (TMB 'No accessible', imputed)")
    walk = 0.0
    for s in route.steps:
        if s[0] in ("board", "alight", "entry", "exit"):
            gap(s[1])
        elif s[0] == "transfer":
            _, a, b, g, _l1 = s
            gap(a)
            gap(b)
            l1 = planner.l1(g)
            if not l1:
                kind = {"measured": "measured", "derived_reverse": "derived (reverse of measured)"}.get(
                    g.provenance, "imputed")
                causes.add(f"transfer: {kind}")
            else:
                walk += min(x.metres for x in l1)
    if p.max_walk_total_m is not None and walk > p.max_walk_total_m + EPS:
        causes.add("total walk limit")
    if not causes:
        causes.add("combination of walk limits")
    return causes


def baseline_eval(cfg: Config, profiles: ProfileSet, mode: str = "platform") -> dict:
    from .simulate import macro_cost
    out = {}
    base = baseline_profile(cfg)
    for policy in ("conservative", "tmb_trust"):
        net = build_network(cfg.with_overrides({}), policy=policy)
        b_planner = Planner(net, base, mode)
        routes = {}
        for o in net.groups:
            for d, r in b_planner.routes_from(o).items():
                routes[(o, d)] = r
        res = {}
        for name, p in profiles.profiles.items():
            planner = Planner(net, p, mode)
            n = infeasible = 0
            causes = Counter()
            for (o, d), r in routes.items():
                if r is None:
                    continue
                n += 1
                if macro_cost(planner, r) is None:
                    infeasible += 1
                    for c in _failure_causes(planner, r):
                        causes[c] += 1
            res[name] = {"routes": n, "infeasible": infeasible, "share": infeasible / n if n else None,
                         "causes": dict(causes.most_common())}
        out[policy] = res
    return out


# ------------------------------------------------------------------ 5. TMB agreement

def tmb_agreement(net: Network) -> list:
    data = {t["id"]: t for t in load_transfers_json()["transfers"]}
    rows = []
    for tid, r in net.ratio_rows.items():
        t = data[tid]
        gap = (t.get("platform") or {}).get("train_gap")
        gap_cm = gap["height_cm"] if gap else None
        internal = r["step_free_m"] is not None
        walk_sf = internal and not (gap_cm and gap_cm > 0)
        rows.append({"transfer": tid, "step_free_internal_path": internal, "recorded_gap_cm": gap_cm,
                     "walkthrough_step_free": walk_sf, "tmb_both_accessible": r["tmb_both_accessible"],
                     "agree": walk_sf == r["tmb_both_accessible"]})
    return rows


# ------------------------------------------------------------------ 6. interpretation sensitivity

def toggle_combinations() -> list:
    keys = list(TOGGLE_CHOICES)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(TOGGLE_CHOICES[k] for k in keys))]


def _feasibility_signature(net: Network, planner: Planner) -> tuple:
    """Everything the coverage of this profile depends on that a toggle can change."""
    p = planner.p
    sig = [round(net.cfg.get("imputation.detour_shortest"), 6), round(net.cfg.get("imputation.detour_stepfree"), 6)]
    for key in sorted(net.platforms):
        pl = net.platforms[key]
        if pl.gap_provenance == "measured" or pl.open_question_ids:
            sig.append((key, planner._gap(key, "gap") is not None))
    for k in sorted(net.transfers):
        dt = net.transfers[k]
        if dt.provenance not in ("measured", "derived_reverse"):
            continue
        for combo in sorted(dt.variants):
            l1 = planner.l1(dt.variants[combo])
            if not l1:
                sig.append((k, combo, None))
            elif p.max_walk_total_m is not None:
                sig.append((k, combo, round(min(x.metres for x in l1), 6)))
            else:
                sig.append((k, combo, True))
    return tuple(sig)


def _diff(combo: dict, default: dict) -> str:
    return ", ".join(f"{k.split('.', 1)[1]}={v}" for k, v in combo.items() if v != default[k]) or "defaults"


def sensitivity(cfg: Config, profiles: ProfileSet) -> dict:
    t0 = time.time()
    combos = toggle_combinations()
    default = {k: cfg.get(k) for k in TOGGLE_CHOICES}
    result = {"n_combinations": len(combos), "coverage": [], "r2_changes": [], "one_at_a_time": []}
    for policy in ("conservative", "tmb_trust"):
        base_net = build_network(cfg.with_overrides({}), policy=policy)
        r2_default = r2_answers(base_net, profiles)
        r2_seen = defaultdict(dict)                  # key -> answer-str -> [combo diffs]
        classes = {name: defaultdict(list) for name in profiles.profiles}
        for combo in combos:
            net = build_network(cfg.with_overrides(combo), policy=policy)
            for name, p in profiles.profiles.items():
                classes[name][_feasibility_signature(net, Planner(net, p))].append(combo)
            for key, ans in r2_answers(net, profiles).items():
                if ans != r2_default.get(key):
                    label = (ans["route"] + (f" ({ans['steps_up']} up, {ans['steps_down']} down, "
                                             f"{ans['metres']:g} m)" if ans["feasible"] else f" ({ans['why']})"))
                    r2_seen[key].setdefault(label, []).append(_diff(combo, default))
        for key, alts in sorted(r2_seen.items()):
            d = r2_default[key]
            dl = d["route"] + (f" ({d['steps_up']} up, {d['steps_down']} down, {d['metres']:g} m)"
                               if d["feasible"] else f" ({d['why']})")
            for label, diffs in alts.items():
                result["r2_changes"].append({"policy": policy, "from": key[0], "to": key[1], "profile": key[2],
                                             "default": dl, "changed_to": label, "n_combinations": len(diffs),
                                             "example_toggles": min(diffs, key=len)})
        for name, p in profiles.profiles.items():
            for mode in ("platform", "street"):
                base = feasible_pairs(base_net, p, mode)
                values = []
                for sig, members in classes[name].items():
                    net = build_network(cfg.with_overrides(members[0]), policy=policy)
                    fp = feasible_pairs(net, p, mode)
                    values.append((len(fp), len(members), len(fp - base), len(base - fp), _diff(members[0], default)))
                n = len(all_pairs(base_net))
                lo, hi = min(values), max(values)
                result["coverage"].append({
                    "policy": policy, "mode": mode, "profile": name, "classes": len(values),
                    "default_share": len(base) / n, "min_share": lo[0] / n, "max_share": hi[0] / n,
                    "min_example": lo[4], "max_example": hi[4],
                    "max_pairs_gained": max(v[2] for v in values), "max_pairs_lost": max(v[3] for v in values)})
        # one toggle at a time: which routes change (any profile, both modes)
        base_routes = {(name, mode, o): Planner(base_net, p, mode).routes_from(o)
                       for name, p in profiles.profiles.items() for mode in ("platform", "street")
                       for o in base_net.groups}
        for key, choices in TOGGLE_CHOICES.items():
            for value in choices:
                if value == default[key]:
                    continue
                net = build_network(cfg.with_overrides({key: value}), policy=policy)
                changed, examples = 0, []
                for name, p in profiles.profiles.items():
                    for mode in ("platform", "street"):
                        b = Planner(net, p, mode)
                        for o in base_net.groups:
                            ra, rb = base_routes[(name, mode, o)], b.routes_from(o)
                            for d in ra:
                                x, y = ra[d], rb[d]
                                if (x is None) != (y is None) or (x and x.signature() != y.signature()):
                                    changed += 1
                                    if len(examples) < 3:
                                        from .explain import route_summary
                                        examples.append(f"{name}/{mode} {base_net.group_names[o]} → "
                                                        f"{base_net.group_names[d]}: "
                                                        f"{route_summary(base_net, x) if x else 'no route'} ⇒ "
                                                        f"{route_summary(net, y) if y else 'no route'}")
                result["one_at_a_time"].append({"policy": policy, "toggle": key.split(".", 1)[1], "value": value,
                                                "changed": changed, "of": len(all_pairs(base_net)) * 6,
                                                "examples": examples})
    result["seconds"] = round(time.time() - t0, 1)
    return result


# ------------------------------------------------------------------ 7. leave one transfer out

def leave_one_out(net: Network) -> list:
    rows = net.ratio_rows
    out = []
    for tid, r in rows.items():
        others = [x for k, x in rows.items() if k != tid]
        for what, key, actual in (("shortest", "ratio_shortest", r["shortest_m"]),
                                  ("step-free", "ratio_step_free", r["step_free_m"])):
            if actual is None:
                continue
            ratios = [x[key] for x in others if x[key] is not None]
            for rule, ratio in (("max (imputation rule)", max(ratios)), ("mean", mean(ratios))):
                pred = r["straight_line_m"] * ratio
                out.append({"transfer": tid, "walk": what, "rule": rule, "n_others": len(ratios),
                            "predicted_m": round(pred, 1), "actual_m": actual,
                            "error_m": round(pred - actual, 1), "error_pct": round(100 * (pred - actual) / actual, 1)})
    return out


# ------------------------------------------------------------------ 8. prospective predictions

def predict_transfer(net: Network, from_code: int, to_code: int, seed, n_mc: int = 2000) -> dict:
    from .impute import imputed_graph
    from .model import straight_line_m
    from .simulate import derive_prior, sample_transfer
    a, b = net.stations[from_code], net.stations[to_code]
    prior = derive_prior(net)
    sl = straight_line_m(a, b)
    ratios = sorted(r["ratio_shortest"] for r in net.ratio_rows.values())
    sf_ratios = sorted(r["ratio_step_free"] for r in net.ratio_rows.values() if r["ratio_step_free"])
    rng = random.Random(f"{seed}:predict:{from_code}:{to_code}")
    shortest, steps_total, flights, step_free = [], [], [], 0
    for _ in range(n_mc):
        g = sample_transfer(prior, a, b, rng)
        sp = shortest_path(g)
        shortest.append(sp[0])
        flights.append(sum(1 for e in g.edges if e.attrs.mode == "stairs"))
        steps_total.append(sum(e.attrs.steps for e in g.edges if e.attrs.mode == "stairs"))
        step_free += shortest_path(g, step_free_edge) is not None

    def q(xs, p):
        xs = sorted(xs)
        return xs[min(len(xs) - 1, int(p * len(xs)))]
    h, dirty = git_hash()
    p_lift = prior.p_lift_given_tmb_accessible if (a.tmb_accessible and b.tmb_accessible) else 0.0
    return {
        "transfer": {"station": a.name, "from_line": a.line, "from_code": a.station_code,
                     "to_line": b.line, "to_code": b.station_code},
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_hash": h, "git_dirty": dirty, "seed": str(seed), "monte_carlo_samples": n_mc,
        "inputs": {"straight_line_m": round(sl, 1), "tmb_both_accessible": bool(a.tmb_accessible and b.tmb_accessible),
                   "measured_shortest_ratios": ratios, "measured_step_free_ratios": sf_ratios},
        "prediction": {
            "shortest_walk_m": {"point": round(sl * mean(ratios), 1), "low": round(sl * ratios[0], 1),
                                "high": round(sl * ratios[-1], 1),
                                "rule": "straight-line x mean / min / max ratio of the measured transfers"},
            "step_free_route_probability": round(p_lift, 3),
            "step_free_walk_m": ({"low": round(sl * sf_ratios[0], 1), "high": round(sl * sf_ratios[-1], 1)}
                                 if p_lift > 0 else None),
            "stair_flights_on_stairs_path": {"mean": round(mean(flights), 2), "p10": q(flights, 0.1), "p90": q(flights, 0.9)},
            "total_steps_on_stairs_path": {"median": q(steps_total, 0.5), "p10": q(steps_total, 0.1), "p90": q(steps_total, 0.9)},
            "imputed_metres": {"conservative": imputed_graph(a, b, "conservative", net.cfg).edges[0].attrs.metres},
        },
        "caveats": ["prior from 5 walked transfers; P(step-free | TMB accessible) rests on n = 3",
                    "walker directions follow the platform rule (first flight up, last down)"],
    }


def write_prediction(pred: dict, directory: Path = PREDICTIONS) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    t = pred["transfer"]
    stamp = pred["created_utc"].replace("-", "").replace(":", "")
    slug = normalise_name(t["station"]).replace(" ", "_").replace("'", "")
    path = directory / f"{stamp}_{slug}_{t['from_line']}_{t['to_line']}.json"
    path.write_text(json.dumps(pred, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def score_prediction(pred_path: Path, walkthrough_path: Path, transfer_id: Optional[str] = None) -> dict:
    """Compare a stored prediction with a walk-through (same schema as
    data/barcelona_metro_transfers.json: a file with "transfers" or a single transfer object)."""
    pred = json.loads(Path(pred_path).read_text(encoding="utf-8"))
    raw = json.loads(Path(walkthrough_path).read_text(encoding="utf-8"))
    transfers = raw["transfers"] if "transfers" in raw else [raw]
    pt = pred["transfer"]
    if transfer_id:
        t = next(x for x in transfers if x["id"] == transfer_id)
    else:
        t = next(x for x in transfers if normalise_name(x["station"]) == normalise_name(pt["station"]))
    cfg = Config.load()
    stations = load_stations()
    codes = resolve_codes(t, stations)
    g = expand_transfer(t, cfg, load_annotations(), codes=codes)
    sp = shortest_path(g)
    sf = shortest_path(g, step_free_edge)
    p = pred["prediction"]
    actual_sf = sf is not None
    prob = p["step_free_route_probability"]
    steps = sum(e.attrs.steps or 0 for e in sp[1] if e.attrs.mode == "stairs")
    return {
        "transfer": t["id"], "prediction_file": str(pred_path), "prediction_git_hash": pred["git_hash"],
        "actual_shortest_m": sp[0], "predicted_point_m": p["shortest_walk_m"]["point"],
        "abs_error_m": round(abs(sp[0] - p["shortest_walk_m"]["point"]), 1),
        "inside_interval": p["shortest_walk_m"]["low"] <= sp[0] <= p["shortest_walk_m"]["high"],
        "actual_step_free": actual_sf, "predicted_p_step_free": prob,
        "brier": round((prob - float(actual_sf)) ** 2, 4),
        "actual_steps_on_shortest_path": steps,
        "steps_inside_p10_p90": p["total_steps_on_stairs_path"]["p10"] <= steps <= p["total_steps_on_stairs_path"]["p90"],
    }


# ------------------------------------------------------------------ report

def run_evaluation(quick: bool = False, with_simulation: bool = True) -> dict:
    cfg = Config.load()
    profiles = load_profiles()
    seed = cfg.get("eval.seed")
    net = build_network(cfg.with_overrides({}), write_reports=True)
    REPORTS.mkdir(exist_ok=True)
    if not HAND_TEMPLATE.exists():
        write_hand_template(net, profiles)
    t0 = time.time()
    res = {"seed": seed, "quick": quick}
    res["coverage"] = coverage(cfg, profiles)
    res["oracle"] = oracle_check(cfg, profiles, seed, 50 if quick else cfg.get("eval.oracle_sample_pairs"))
    res["hand"] = hand_route_agreement(net, profiles)
    res["baseline"] = baseline_eval(cfg, profiles)
    res["tmb"] = tmb_agreement(net)
    res["sensitivity"] = sensitivity(cfg, profiles) if not quick else None
    res["loo"] = leave_one_out(net)
    res["predictions"] = sorted(p.name for p in PREDICTIONS.glob("*.json")) if PREDICTIONS.exists() else []
    if with_simulation:
        from .simulate import run_all
        sim = dict(n_worlds=3, n_voi=2, n_origins=6, n_perturb=1, n_outage_worlds=3) if quick else {}
        res["simulation"] = run_all(cfg=Config.load(), **sim)
    res["seconds"] = round(time.time() - t0, 1)
    write_r2_answers(net, profiles)
    write_evaluation(res, net, profiles, cfg)
    return res


def write_r2_answers(net: Network, profiles: ProfileSet) -> None:
    lines = ["# Planner answers for the R2 set", "",
             "**Teammates: fill `data/hand_routes.csv` (a copy of `data/hand_routes_template.csv`) BEFORE",
             "reading this file.** Route = walk-through segment.option numbers in walking order.", "",
             "| from | to | profile | route | steps up | steps down | metres |", "|---|---|---|---|---|---|---|"]
    for (f, t, prof), a in r2_answers(net, profiles).items():
        if a["feasible"]:
            lines.append(f"| {_md(f)} | {_md(t)} | {prof} | {a['route']} | {a['steps_up']} | {a['steps_down']} | {a['metres']:g} |")
        else:
            lines.append(f"| {_md(f)} | {_md(t)} | {prof} | NO ROUTE ({a['why']}) | | | |")
    (REPORTS / "r2_planner_answers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_evaluation(res: dict, net: Network, profiles: ProfileSet, cfg: Config) -> None:
    cov = res["coverage"]
    profile_tag = "PLACEHOLDER" if any(t == "PLACEHOLDER" for t, _ in profiles.tags.values()) else "ASSUMPTION"
    profile_text = ("All profile thresholds and weights are PLACEHOLDERS (`config/profiles.yaml`), "
                    "so every number below changes when the team sets them."
                    if profile_tag == "PLACEHOLDER" else
                    "Profile thresholds and weights are team assumptions, each with its reason in "
                    "`config/profiles.yaml`; none is a clinical value.")
    out = ["# Evaluation", "",
           f"Generated by `python -m metro_router evaluate` (seed {res['seed']}"
           + (", QUICK mode: reduced samples" if res["quick"] else "") + f", {res['seconds']} s). "
           "No network calls. " + profile_text, ""]

    out += ["## 1. Coverage", "",
            f"Share of the {cov['pairs']} ordered station-group pairs with a feasible route.", "",
            "| profile | policy | platform mode | street mode |", "|---|---|---|---|"]
    table = defaultdict(dict)
    for r in cov["rows"]:
        table[(r["profile"], r["policy"])][r["mode"]] = f"{r['feasible']} ({_pct(r['share'])})"
    for (prof, pol), m in table.items():
        out.append(f"| {prof} | {pol} | {m['platform']} | {m['street']} |")
    s = {r["policy"]: r for r in cov["sanity_tmb_flags"]}
    e = {r["policy"]: r for r in cov["sanity_espanya_gap_both"]}
    out += ["", "**Sanity check** (street mode, TMB flags, no stairs / no escalators / no high steps): "
            f"{_pct(s['conservative']['share'])} under `conservative` (expected ≈47 %) and "
            f"{_pct(s['tmb_trust']['share'])} under `tmb_trust` (expected ≈90 %), with the Espanya 40 cm step on "
            "the L1 platform only (`espanya.gap_platform: L1`, team decision). Putting it on both Espanya "
            f"platforms lowers this to {_pct(e['conservative']['share'])} and {_pct(e['tmb_trust']['share'])}. "
            "With TMB flags only, street mode equals platform mode for this profile, because a TMB "
            "\"No accessible\" station-line is excluded in both (unknown gap / stairs entrance). "
            + ("The street-mode column in the table above uses the per-entrance TMB data "
               "(`data/raw/accessos_*.json`) instead, so it differs."
               if cov.get("street_access_source") == "accessos" else ""), ""]

    o = res["oracle"]
    out += ["## 2. Oracle (brute force)", "",
            "Every simple path with at most `max_transfers` transfers on the expanded graph (every internal path "
            "of every transfer) is enumerated; the planner's (cost, unverified, transfers) must equal the "
            "oracle's minimum for every tested (pair, profile). Tested: all pairs touching the 5 walked stations "
            "plus a seeded sample of other pairs, for the 3 profiles × 2 modes × 2 policies.", "",
            "| policy | pairs touching walked stations | sampled other pairs | comparisons |", "|---|---|---|---|"]
    for pol, x in o["policies"].items():
        out.append(f"| {pol} | {x['pairs_touching_measured']} | {x['sampled_other_pairs']} | {x['checks']} |")
    out += ["", f"**Mismatches: {len(o['mismatches'])}** ({o['seconds']} s).", ""]
    for m in o["mismatches"][:10]:
        out.append(f"- {m}")

    h = res["hand"]
    out += ["## 3. Hand-chosen routes (R2)", ""]
    if not h["filled"]:
        out += ["`data/hand_routes.csv` does not exist yet. Teammates copy `data/hand_routes_template.csv` to "
                "`data/hand_routes.csv` and fill `expected_route` (segment.option numbers of the walk-through "
                "in walking order, e.g. `1;2.2;5;6.1`, or `NO ROUTE`), `steps_up`, `steps_down`, `metres` and "
                "`chooser` without looking at the planner. The planner's answers are in "
                "`reports/r2_planner_answers.md` (open it only afterwards).", ""]
    else:
        out += [f"{h['n']} rows filled by teammates without looking at the planner. Same route in "
                f"**{h['same_route']}/{h['n']}**. Where both chose the same route, the steps (±1) and metres (±10 %) "
                f"the planner shows match the hand-calculated ones in {h['numbers_ok']}/{h['numbers_compared']}.", "",
                "Why the others differ (checked automatically against the same data and profile rules; the hand "
                "answers are not edited):", ""]
        out += [f"- {k}: {v}" for k, v in h["categories"].items()] + [""]
        out += ["| from | to | profile | hand | planner | why different |", "|---|---|---|---|---|---|"]
        for r in h["rows"]:
            if r.get("same_route"):
                continue
            why = r.get("category", "") + (f" ({r['detail']})" if r.get("detail") else "")
            out.append(f"| {_md(r['from'])} | {_md(r['to'])} | {r['profile']} | {r.get('expected_route')} | "
                       f"{r.get('planner')} | {_md(why)} |")
        out.append("")

    b = res["baseline"]
    out += ["## 4. Baseline: a standard planner that ignores accessibility", "",
            f"Minimises ride time + {cfg.get('eval.baseline_transfer_penalty_s')} s per change "
            f"({cfg.params['eval.baseline_transfer_penalty_s']['tag']}). A baseline route is infeasible for a profile if no allowed path exists for some "
            "element of it, taking the best allowed path inside each transfer. A route can fail in several places.", "",
            "| policy | profile | baseline routes infeasible | failures by cause |", "|---|---|---|---|"]
    for pol, rows in b.items():
        for prof, r in rows.items():
            causes = "; ".join(f"{k}: {v}" for k, v in r["causes"].items()) or "–"
            out.append(f"| {pol} | {prof} | {r['infeasible']}/{r['routes']} ({_pct(r['share'])}) | {causes} |")
    out.append("")

    out += ["## 5. TMB flags vs the walk-through", "",
            "Walk-through step-free = a path without stairs or escalators exists inside the transfer AND no "
            "train-platform step was recorded. TMB = both station-lines flagged \"Accessible\".", "",
            "| transfer | step-free path inside | recorded step | walk-through step-free | TMB both accessible | agree |",
            "|---|---|---|---|---|---|"]
    for r in res["tmb"]:
        out.append(f"| {r['transfer']} | {r['step_free_internal_path']} | "
                   f"{'≈%g cm' % r['recorded_gap_cm'] if r['recorded_gap_cm'] else '–'} | {r['walkthrough_step_free']} | "
                   f"{r['tmb_both_accessible']} | {'yes' if r['agree'] else '**no**'} |")
    dis = [r["transfer"] for r in res["tmb"] if not r["agree"]]
    out += ["", f"Agreement {len(res['tmb']) - len(dis)}/{len(res['tmb'])}. Disagreements: {', '.join(dis) or 'none'}.", ""]

    sv = res["sensitivity"]
    out += ["## 6. Interpretation sensitivity", ""]
    if sv is None:
        out += ["Skipped in quick mode.", ""]
    else:
        out += [f"All {sv['n_combinations']} combinations of the `config/interpretations.yaml` toggles "
                f"(allowed values in `TOGGLE_CHOICES`), both policies ({sv['seconds']} s). Coverage is computed "
                "once per class of combinations that give the same feasibility inputs (exact).", "",
                "### Coverage across all combinations", "",
                "| policy | mode | profile | default | min | max | classes | most pairs gained / lost | min at | max at |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for r in sv["coverage"]:
            out.append(f"| {r['policy']} | {r['mode']} | {r['profile']} | {_pct(r['default_share'])} | "
                       f"{_pct(r['min_share'])} | {_pct(r['max_share'])} | {r['classes']} | "
                       f"+{r['max_pairs_gained']} / −{r['max_pairs_lost']} | {r['min_example']} | {r['max_example']} |")
        out += ["", "### R2 set: transfer routes that change under some combination", "",
                "| policy | from | to | profile | default | changes to | combinations | e.g. |",
                "|---|---|---|---|---|---|---|---|"]
        for r in sv["r2_changes"]:
            out.append(f"| {r['policy']} | {_md(r['from'])} | {_md(r['to'])} | {r['profile']} | {_md(r['default'])} | "
                       f"{_md(r['changed_to'])} | {r['n_combinations']} | {_md(r['example_toggles'])} |")
        out += ["", "### One toggle at a time: routes that change (3 profiles × 2 modes × all pairs)", "",
                "| policy | toggle | value | routes changed | examples |", "|---|---|---|---|---|"]
        for r in sv["one_at_a_time"]:
            ex = "<br>".join(_md(x) for x in r["examples"]) or "–"
            out.append(f"| {r['policy']} | {r['toggle']} | {r['value']} | {r['changed']} / {r['of']} | {ex} |")
        out.append("")

    out += ["## 7. Leave one transfer out", "",
            "Each walked transfer's walk predicted from the other transfers' detour ratios. **n = 5** (step-free: "
            "n = 3), so these errors say little beyond the order of magnitude.", "",
            "| transfer | walk | rule | predicted | actual | error |", "|---|---|---|---|---|---|"]
    for r in res["loo"]:
        out.append(f"| {r['transfer']} | {r['walk']} | {r['rule']} (n={r['n_others']}) | {r['predicted_m']:g} m | "
                   f"{r['actual_m']:g} m | {r['error_m']:+g} m ({r['error_pct']:+g} %) |")
    errs = [abs(r["error_pct"]) for r in res["loo"] if r["walk"] == "shortest" and r["rule"].startswith("mean")]
    out += ["", f"Mean absolute error of the shortest walk, mean rule: {mean(errs):.1f} %.", ""]

    out += ["## 8. Prospective predictions", "",
            "`python -m metro_router predict --station \"La Sagrera\" --from-line L1 --to-line L5` writes the "
            "model's prediction (with timestamp and git hash) to `predictions/`; commit it before the transfer "
            "is walked. After the walk-through, `python -m metro_router score --prediction <file> --walkthrough "
            "<json>` compares them.", ""]
    out += ([f"- `predictions/{p}`" for p in res["predictions"]] or ["No predictions stored yet."]) + [""]

    if res.get("simulation"):
        out += ["## 9. Simulation", "",
                "See `reports/simulation.md` (robustness, perturbation, lift outages) and "
                "`reports/measure_next.md` (which transfer to walk next).", ""]
    out += ["## Values this evaluation relies on", "",
            "| id | value | tag |", "|---|---|---|"]
    for k, v in sorted(cfg.params.items()):
        out.append(f"| {k} | {v['value']} | {v['tag']} |")
    out.append(f"| profiles | see config/profiles.yaml | {profile_tag} |")
    (REPORTS / "evaluation.md").write_text("\n".join(out) + "\n", encoding="utf-8")
