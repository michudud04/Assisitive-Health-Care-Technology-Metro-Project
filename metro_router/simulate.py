"""Simulation: robustness, value of information, measurement perturbation and lift outages.

Simulated transfers exist only inside these analyses. They are never reported as data about
real stations; every simulated element carries SIM_WARNING. All runs are seeded.

Prior for a plausible unmeasured transfer (every parameter derived at runtime from the walked
transfers and written to reports/prior_params.json):
  number of staircases   resampled from the measured transfers
  steps per flight       resampled from the measured flights
  walker direction       platform rule: first flight up, last flight down; middle flights up
                         with the measured share of middle flights going up; a single flight
                         50/50 (sim.single_flight_up_share)
  escalator              present with the measured share of flights that have one; running
                         direction drawn from the recorded directions
  lift option            present with p_lift_given_tmb_accessible if TMB flags both
                         station-lines "Accessible"; absent otherwise
  metres                 straight-line x ratio drawn uniformly between the measured min and max
                         (shortest-walk ratios for the stairs path, step-free ratios for the lift)
"""
from __future__ import annotations

import itertools
import random
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from typing import Optional

from .explain import route_summary
from .impute import write_prior_params
from .load import REPORTS, Config
from .model import WARN_LIFT, EdgeAttrs, TEdge, TransferGraph, straight_line_m
from .network import Network, build_network
from .profiles import EPS, ProfileSet, edge_violations, load_profiles
from .search import Planner, Route
from .transfers import level_change_positions, load_measured

SIM_WARNING = "SIMULATED element: not data about a real station"


# ------------------------------------------------------------------ prior

@dataclass
class Prior:
    n_flights: list
    steps_per_flight: list
    p_escalator: float
    escalator_flight_counts: tuple        # (flights with an escalator, flights)
    escalator_running: dict               # running direction -> count (recorded only)
    p_lift_given_tmb_accessible: float
    lift_counts: tuple                    # (TMB-accessible transfers with a step-free route, all)
    ratio_shortest: tuple                 # (min, max)
    ratio_stepfree: tuple
    middle_up_share: float
    middle_counts: tuple                  # (middle flights going up, middle flights)
    single_flight_up_share: float

    def as_dict(self) -> dict:
        d = asdict(self)
        d["note"] = (f"Derived from n = {len(self.n_flights)} measured transfers "
                     f"({len(self.steps_per_flight)} flights). p_lift_given_tmb_accessible rests on "
                     f"{self.lift_counts[1]} transfers only: tiny n, treat as a rough guess.")
        return d


def derive_prior(net: Network) -> Prior:
    cfg = net.cfg
    measured = load_measured(cfg)
    n_flights, steps, esc_flights = [], [], 0
    running = Counter()
    mid_up = mid_n = 0
    for tid, (t, _codes, g) in measured.items():
        by_seg = defaultdict(list)
        for e in g.edges:
            if e.attrs.provenance == "measured":
                by_seg[int(e.attrs.source_ref.split("#")[1].split(".")[0])].append(e.attrs)
        flights = [o for o, attrs in sorted(by_seg.items()) if any(a.mode == "stairs" for a in attrs)]
        n_flights.append(len(flights))
        pos = level_change_positions(t)
        for o in flights:
            attrs = by_seg[o]
            stairs = [a for a in attrs if a.mode == "stairs"]
            steps.extend(a.steps for a in stairs)
            esc_flights += any(a.mode == "escalator" for a in attrs)
            first, last = pos.get(o, (False, False))
            if not first and not last and stairs[0].walker_vertical in ("up", "down"):
                mid_n += 1
                mid_up += stairs[0].walker_vertical == "up"
        for attrs in by_seg.values():
            running.update(a.escalator_running for a in attrs
                           if a.mode == "escalator" and a.escalator_running is not None)
    rows = net.ratio_rows
    tmb = [r for r in rows.values() if r["tmb_both_accessible"]]
    with_sf = sum(r["step_free_m"] is not None for r in tmb)
    rs = [r["ratio_shortest"] for r in rows.values()]
    rf = [r["ratio_step_free"] for r in rows.values() if r["ratio_step_free"] is not None]
    return Prior(
        n_flights=n_flights, steps_per_flight=sorted(steps),
        p_escalator=esc_flights / len(steps), escalator_flight_counts=(esc_flights, len(steps)),
        escalator_running=dict(sorted(running.items())),
        p_lift_given_tmb_accessible=with_sf / len(tmb), lift_counts=(with_sf, len(tmb)),
        ratio_shortest=(min(rs), max(rs)), ratio_stepfree=(min(rf), max(rf)),
        middle_up_share=mid_up / mid_n, middle_counts=(mid_up, mid_n),
        single_flight_up_share=float(cfg.get("sim.single_flight_up_share", 0.5)),
    )


def sample_transfer(prior: Prior, a, b, rng: random.Random, tag: str = "") -> TransferGraph:
    """One plausible transfer a -> b (StationLines) drawn from the prior."""
    sl = straight_line_m(a, b)
    tid = f"sim_{a.line}_{a.station_code}_{b.line}_{b.station_code}{tag}"
    k = rng.choice(prior.n_flights)
    nodes = ["SRC"] + [f"{tid}:n{i}" for i in range(k)] + ["SNK"]
    common = dict(provenance="imputed_default", warnings=(SIM_WARNING,), vertical_confirmed=True,
                  vertical_basis="simulated")
    edges = [TEdge(nodes[0], nodes[1], EdgeAttrs(
        metres=round(sl * rng.uniform(*prior.ratio_shortest), 1), steps=0, walker_vertical="unknown",
        mode="walk", source_ref=f"{tid}#walk", **common))]
    for i in range(k):
        if k == 1:
            v = "up" if rng.random() < prior.single_flight_up_share else "down"
        elif i == 0:
            v = "up"
        elif i == k - 1:
            v = "down"
        else:
            v = "up" if rng.random() < prior.middle_up_share else "down"
        u_n, v_n = nodes[i + 1], nodes[i + 2]
        edges.append(TEdge(u_n, v_n, EdgeAttrs(
            metres=0.0, steps=rng.choice(prior.steps_per_flight), walker_vertical=v, mode="stairs",
            annotated_vertical=v, source_ref=f"{tid}#f{i + 1}.stairs", **common)))
        if rng.random() < prior.p_escalator:
            dirs = list(prior.escalator_running)
            running = rng.choices(dirs, weights=[prior.escalator_running[d] for d in dirs])[0]
            edges.append(TEdge(u_n, v_n, EdgeAttrs(
                metres=0.0, steps=0, walker_vertical=v, mode="escalator", escalator_running=running,
                annotated_vertical=v, source_ref=f"{tid}#f{i + 1}.escalator", **common)))
    if a.tmb_accessible and b.tmb_accessible and rng.random() < prior.p_lift_given_tmb_accessible:
        edges.append(TEdge("SRC", "SNK", EdgeAttrs(
            metres=round(sl * rng.uniform(*prior.ratio_stepfree), 1), steps=0,
            walker_vertical="unknown", mode="elevator", source_ref=f"{tid}#lift",
            **{**common, "warnings": (SIM_WARNING, WARN_LIFT)})))
    return TransferGraph(transfer_id=tid, station=a.name, from_code=a.station_code,
                         to_code=b.station_code, source="SRC", sink="SNK", edges=tuple(edges),
                         provenance="imputed_default", variant="simulated")


def imputed_pairs(net: Network) -> list:
    """Directed imputed transfers, sorted."""
    return sorted(k for k, dt in net.transfers.items() if dt.provenance.startswith("imputed"))


def world(net: Network, prior: Prior, rng: random.Random, only: Optional[tuple] = None) -> Network:
    """A simulated network: every imputed transfer (or only `only`, a directed pair) replaced by
    a sample. Both directions of a physical transfer share one sample (reversed)."""
    repl = {}
    pairs = [only] if only else [k for k in imputed_pairs(net) if k[0] < k[1]]
    for a, b in pairs:
        g = sample_transfer(prior, net.stations[a], net.stations[b], rng)
        repl[(a, b)] = {combo: g for combo in net.transfers[(a, b)].variants}
        if only is None:
            gr = g.reversed()
            repl[(b, a)] = {combo: gr for combo in net.transfers[(b, a)].variants}
    return net.with_transfers(repl)


# ------------------------------------------------------------------ helpers

def macro_cost(planner: Planner, route: Route) -> Optional[float]:
    """Cheapest way to follow the same rides and transfers as `route` in planner.net
    (internal paths may differ). None if that macro route is infeasible there."""
    p, net = planner.p, planner.net
    cost, walk = 0.0, 0.0
    options = []
    for s in route.steps:
        kind = s[0]
        if kind == "ride":
            cost += p.w_ride_second * s[1].seconds
        elif kind in ("board", "alight", "entry", "exit"):
            gap = planner._gap(s[1], kind)
            if gap is None:
                return None
            cost += gap[0]
            if kind in ("entry", "exit"):
                if edge_violations(s[2], p, planner.disabled):
                    return None
                opt = [x for x in planner._access_options(s[1][0]) if x[0].source_ref == s[2].source_ref]
                if not opt:
                    return None
                cost += opt[0][1]
                walk += s[2].metres
        elif kind == "transfer":
            _, a, b, _g, _l1 = s
            g = net.transfers[(a[0], b[0])].variants[(a[1], b[1])]
            ga, gb = planner._gap(a, "alight"), planner._gap(b, "board")
            l1 = planner.l1(g)
            if ga is None or gb is None or not l1:
                return None
            cost += p.w_transfer + ga[0] + gb[0]
            options.append(l1)
    best = None
    for combo in itertools.product(*options):
        w = walk + sum(x.metres for x in combo)
        if p.max_walk_total_m is not None and w > p.max_walk_total_m + EPS:
            continue
        c = cost + sum(x.cost for x in combo)
        best = c if best is None else min(best, c)
    if not options:
        if p.max_walk_total_m is not None and walk > p.max_walk_total_m + EPS:
            return None
        best = cost
    return best


def uses_imputed(route: Route) -> bool:
    return any(s[0] == "transfer" and s[3].provenance.startswith("imputed") for s in route.steps)


def nominal_routes(net: Network, profiles: ProfileSet, origins: list, mode: str) -> dict:
    out = {}
    for name, p in profiles.profiles.items():
        planner = Planner(net, p, mode)
        for o in origins:
            out[(name, o)] = planner.routes_from(o)
    return out


def sample_origins(net: Network, n: int, seed) -> list:
    rng = random.Random(f"{seed}:origins")
    return sorted(rng.sample(net.groups, min(n, len(net.groups))))


# ------------------------------------------------------------------ robustness

def robustness(net: Network, profiles: ProfileSet, prior: Prior, n_worlds: int, origins: list,
               seed, mode: str = "platform", nominal: Optional[dict] = None) -> dict:
    nominal = nominal or nominal_routes(net, profiles, origins, mode)
    rng = random.Random(f"{seed}:robustness:{net.policy}:{mode}")
    stats = {name: Counter() for name in profiles.profiles}
    for _w in range(n_worlds):
        net_w = world(net, prior, rng)
        for name, p in profiles.profiles.items():
            planner = Planner(net_w, p, mode)
            st = stats[name]
            for o in origins:
                routes_w = planner.routes_from(o)
                for d, r0 in nominal[(name, o)].items():
                    rw = routes_w[d]
                    if r0 is None:
                        st["nominal_infeasible"] += 1
                        st["became_feasible"] += rw is not None
                        continue
                    st["nominal_feasible"] += 1
                    exposed = uses_imputed(r0)
                    st["exposed"] += exposed
                    kept = macro_cost(planner, r0) is not None
                    st["stays_feasible"] += kept
                    st["exposed_stays_feasible"] += exposed and kept
                    st["stays_optimal"] += rw is not None and rw.macro_signature() == r0.macro_signature()
    out = {}
    for name, st in stats.items():
        nf, ni = st["nominal_feasible"], st["nominal_infeasible"]
        out[name] = {
            "pairs_x_worlds_nominal_feasible": nf,
            "p_stays_feasible": st["stays_feasible"] / nf if nf else None,
            "p_stays_optimal": st["stays_optimal"] / nf if nf else None,
            "share_using_imputed_transfer": st["exposed"] / nf if nf else None,
            "p_stays_feasible_if_using_imputed": (st["exposed_stays_feasible"] / st["exposed"]
                                                  if st["exposed"] else None),
            "p_nominal_infeasible_becomes_feasible": st["became_feasible"] / ni if ni else None,
        }
    return out


# ------------------------------------------------------------------ value of information

def value_of_information(net: Network, profiles: ProfileSet, prior: Prior, n_samples: int,
                         origins: list, seed, mode: str = "platform",
                         nominal: Optional[dict] = None) -> list:
    """For each imputed directed transfer: vary only it; share of (pair, profile) combinations
    whose route (rides and transfers) or feasibility changes, averaged over samples."""
    nominal = nominal or nominal_routes(net, profiles, origins, mode)
    rows = []
    for a, b in imputed_pairs(net):
        rng = random.Random(f"{seed}:voi:{net.policy}:{a}:{b}")
        changed = total = feas_changed = 0
        for _s in range(n_samples):
            net_s = world(net, prior, rng, only=(a, b))
            for name, p in profiles.profiles.items():
                planner = Planner(net_s, p, mode)
                for o in origins:
                    routes_s = planner.routes_from(o)
                    for d, r0 in nominal[(name, o)].items():
                        rs = routes_s[d]
                        total += 1
                        if (r0 is None) != (rs is None):
                            changed += 1
                            feas_changed += 1
                        elif r0 is not None and r0.macro_signature() != rs.macro_signature():
                            changed += 1
        sa, sb = net.stations[a], net.stations[b]
        rows.append({"from": f"{sa.line} {a}", "to": f"{sb.line} {b}", "station": sa.name,
                     "share_changed": changed / total, "share_feasibility_changed": feas_changed / total,
                     "tmb_both_accessible": bool(sa.tmb_accessible and sb.tmb_accessible),
                     "straight_line_m": round(straight_line_m(sa, sb), 1)})
    rows.sort(key=lambda r: (-r["share_changed"], -r["share_feasibility_changed"], r["station"], r["from"]))
    return rows


# ------------------------------------------------------------------ perturbation (R2 tolerances)

def perturbed(net: Network, steps_delta, metre_factor) -> Network:
    """Measured and derived transfers with steps +delta(ref) and metres *factor(ref). The
    perturbation is a function of source_ref, so both directions stay consistent."""
    repl = {}
    for k, dt in net.transfers.items():
        if dt.provenance not in ("measured", "derived_reverse"):
            continue
        variants = {}
        for combo, g in dt.variants.items():
            edges = []
            for e in g.edges:
                a = e.attrs
                steps = a.steps
                if a.mode == "stairs" and steps is not None:
                    steps = max(1, steps + steps_delta(a.source_ref))
                edges.append(TEdge(e.u, e.v, replace(a, steps=steps,
                                                     metres=round(a.metres * metre_factor(a.source_ref), 3))))
            variants[combo] = replace(g, edges=tuple(edges))
        repl[k] = variants
    return net.with_transfers(repl)


def perturb(net: Network, profiles: ProfileSet, n_random: int, seed, mode: str = "platform",
            origins: Optional[list] = None) -> dict:
    origins = origins or net.groups
    nominal = nominal_routes(net, profiles, origins, mode)
    scenarios = [("all flights +1 step", lambda r: 1, lambda r: 1.0),
                 ("all flights -1 step", lambda r: -1, lambda r: 1.0),
                 ("all metres +10 %", lambda r: 0, lambda r: 1.1),
                 ("all metres -10 %", lambda r: 0, lambda r: 0.9)]
    for i in range(n_random):
        def sd(ref, i=i):
            return random.Random(f"{seed}:perturb:{i}:steps:{ref}").choice((-1, 0, 1))

        def mf(ref, i=i):
            return random.Random(f"{seed}:perturb:{i}:metres:{ref}").uniform(0.9, 1.1)
        scenarios.append((f"random #{i + 1} (each flight ±1, each walk ±10 %)", sd, mf))
    summary, flips = [], {}
    for label, sd, mf in scenarios:
        net_p = perturbed(net, sd, mf)
        counts = Counter()
        for name, p in profiles.profiles.items():
            planner = Planner(net_p, p, mode)
            for o in origins:
                routes_p = planner.routes_from(o)
                for d, r0 in nominal[(name, o)].items():
                    rp = routes_p[d]
                    counts["pairs"] += 1
                    if (r0 is None) != (rp is None):
                        counts[f"{name}: feasibility"] += 1
                        kind = "feasibility"
                    elif r0 is not None and r0.signature() != rp.signature():
                        counts[f"{name}: route"] += 1
                        kind = "route"
                    else:
                        continue
                    key = (name, o, d)
                    flips.setdefault(key, {"profile": name, "from": net.group_names[o],
                                           "to": net.group_names[d], "kind": kind,
                                           "nominal": route_summary(net, r0) if r0 else "no route",
                                           "perturbed": route_summary(net_p, rp) if rp else "no route",
                                           "scenarios": []})["scenarios"].append(label)
        summary.append({"scenario": label, **counts})
    return {"summary": summary, "flips": sorted(flips.values(), key=lambda f: (-len(f["scenarios"]),
                                                                              f["profile"], f["from"], f["to"]))}


# ------------------------------------------------------------------ outages

def lift_refs_on(route: Route) -> list:
    refs = []
    for s in route.steps:
        if s[0] == "transfer":
            refs += [e.attrs.source_ref for e in s[4].edges if e.attrs.mode == "elevator"]
        elif s[0] in ("entry", "exit") and s[2].mode == "elevator":
            refs.append(s[2].source_ref)
    return refs


def all_lift_refs(net: Network, mode: str) -> list:
    refs = {e.attrs.source_ref for dt in net.transfers.values() for g in dt.variants.values()
            for e in g.edges if e.attrs.mode == "elevator"}
    if mode == "street":
        refs |= {a.source_ref for opts in net.access.values() for a in opts if a.mode == "elevator"}
    return sorted(refs)


def targeted_outages(net: Network, profiles: ProfileSet, seed, mode: str = "platform",
                     n_cases: int = 10) -> dict:
    """(a) For each lift on a returned route: remove it and replan (R3)."""
    nominal = nominal_routes(net, profiles, net.groups, mode)
    users = defaultdict(list)          # (profile, lift) -> [(o, d, route)]
    for (name, o), routes in nominal.items():
        for d, r in routes.items():
            if r is not None:
                for ref in dict.fromkeys(lift_refs_on(r)):
                    users[(name, ref)].append((o, d, r))
    per_lift, cases = [], []
    for (name, ref), affected in sorted(users.items()):
        planner = Planner(net, profiles[name], mode, frozenset([ref]))
        by_origin = defaultdict(list)
        for o, d, r in affected:
            by_origin[o].append((d, r))
        rerouted = infeasible = 0
        extra_cost, extra_walk = [], []
        for o, items in sorted(by_origin.items()):
            new = planner.routes_from(o, [d for d, _ in items])
            for d, r in items:
                n = new[d]
                if n is None:
                    infeasible += 1
                else:
                    rerouted += 1
                    extra_cost.append(n.cost - r.cost)
                    extra_walk.append(n.walk - r.walk)
                cases.append({"profile": name, "lift": ref, "from": net.group_names[o],
                              "to": net.group_names[d], "planned": route_summary(net, r),
                              "replanned": route_summary(net, n) if n else "NO ROUTE",
                              "extra_walk_m": round(n.walk - r.walk, 1) if n else None})
        per_lift.append({"profile": name, "lift": ref, "routes_using_it": len(affected),
                         "rerouted": rerouted, "no_route": infeasible,
                         "mean_extra_cost": round(sum(extra_cost) / len(extra_cost), 1) if extra_cost else None,
                         "mean_extra_walk_m": round(sum(extra_walk) / len(extra_walk), 1) if extra_walk else None})
    rng = random.Random(f"{seed}:outage-cases:{net.policy}:{mode}")
    chosen = rng.sample(cases, min(n_cases, len(cases))) if cases else []
    return {"per_lift": per_lift, "cases": sorted(chosen, key=lambda c: (c["lift"], c["profile"], c["from"]))}


def random_outages(net: Network, profiles: ProfileSet, p_out: float, n_worlds: int, origins: list,
                   seed, mode: str = "platform") -> dict:
    """(b) Each lift out of service independently with probability p_out (no live feed)."""
    nominal = nominal_routes(net, profiles, origins, mode)
    lifts = all_lift_refs(net, mode)
    rng = random.Random(f"{seed}:random-outages:{net.policy}:{mode}")
    stats = {name: Counter() for name in profiles.profiles}
    for _w in range(n_worlds):
        down = frozenset(r for r in lifts if rng.random() < p_out)
        for name, p in profiles.profiles.items():
            planner = Planner(net, p, mode, down)
            st = stats[name]
            for o in origins:
                hit = {d: r for d, r in nominal[(name, o)].items()
                       if r is not None and set(lift_refs_on(r)) & down}
                st["routes"] += sum(r is not None for r in nominal[(name, o)].values())
                if not hit:
                    continue
                new = planner.routes_from(o, list(hit))
                for d in hit:
                    st["hit"] += 1
                    st["replan_feasible"] += new[d] is not None
    return {name: {"routes": st["routes"], "share_hitting_an_out_of_service_lift":
                   st["hit"] / st["routes"] if st["routes"] else None,
                   "share_of_those_with_a_replan": st["replan_feasible"] / st["hit"] if st["hit"] else None}
            for name, st in stats.items()}


# ------------------------------------------------------------------ driver and report

def run_all(cfg: Optional[Config] = None, which=("robustness", "voi", "perturb", "outages"),
            n_worlds=None, n_voi=None, n_origins=None, n_perturb=None, n_outage_worlds=None,
            policies=("conservative", "tmb_trust"), mode: str = "platform", write: bool = True) -> dict:
    cfg = cfg or Config.load()
    seed = cfg.get("sim.seed")
    n_worlds = n_worlds or cfg.get("sim.n_worlds")
    n_voi = n_voi or cfg.get("sim.n_voi_samples")
    n_origins = n_origins or cfg.get("sim.n_origins")
    n_perturb = cfg.get("sim.n_perturb_samples") if n_perturb is None else n_perturb
    n_outage_worlds = n_outage_worlds or cfg.get("sim.n_outage_worlds")
    profiles = load_profiles()
    results = {"seed": seed, "mode": mode}
    prior = None
    for policy in policies:
        net = build_network(cfg.with_overrides({}), policy=policy)
        prior = prior or derive_prior(net)
        origins = sample_origins(net, n_origins, seed)
        res = results.setdefault(policy, {})
        nominal = nominal_routes(net, profiles, origins, mode) if {"robustness", "voi"} & set(which) else None
        if "robustness" in which:
            res["robustness"] = robustness(net, profiles, prior, n_worlds, origins, seed, mode, nominal)
        if "voi" in which:
            res["voi"] = value_of_information(net, profiles, prior, n_voi, origins, seed, mode, nominal)
        if "perturb" in which:
            res["perturb"] = perturb(net, profiles, n_perturb, seed, mode)
        if "outages" in which:
            res["targeted_outages"] = targeted_outages(net, profiles, seed, mode)
            res["random_outages"] = random_outages(net, profiles, cfg.get("sim.p_lift_out"),
                                                   n_outage_worlds, origins, seed, mode)
        res["origins"] = [net.group_names[o] for o in origins]
    results["prior"] = prior.as_dict()
    results["settings"] = {"n_worlds": n_worlds, "n_voi_samples": n_voi, "n_origins": n_origins,
                           "n_perturb_samples": n_perturb, "n_outage_worlds": n_outage_worlds,
                           "p_lift_out": cfg.get("sim.p_lift_out")}
    if write:
        net = build_network(cfg)
        write_prior_params(net.ratio_rows, _detour(net), extra={"simulation_prior": prior.as_dict()})
        write_reports(results)
    return results


def _detour(net: Network) -> dict:
    from .impute import summarise_ratios
    return summarise_ratios(net.ratio_rows)


def _md(x) -> str:
    """Escape a value for a Markdown table cell (station names can contain '|')."""
    return str(x).replace("|", "\\|")


def _pct(x) -> str:
    return "–" if x is None else f"{100 * x:.1f} %"


def write_reports(results: dict) -> None:
    REPORTS.mkdir(exist_ok=True)
    pr = results["prior"]
    s = results["settings"]
    out = ["# Simulation report", "",
           "Generated by `python -m metro_router simulate`. Simulated transfers are hypothetical:",
           "they test how much the planner's answers depend on the 16 unmeasured transfers. They",
           "are **not** data about real stations.", "",
           f"Seed {results['seed']} · mode {results['mode']} · {s['n_origins']} seeded origins × every "
           f"destination · worlds {s['n_worlds']} · VoI samples {s['n_voi_samples']}", "",
           "## Prior (derived from the walked transfers)", "",
           f"- staircases per transfer: resampled from {pr['n_flights']}",
           f"- steps per flight: resampled from {pr['steps_per_flight']} "
           f"({len(pr['steps_per_flight'])} flights, {min(pr['steps_per_flight'])}–{max(pr['steps_per_flight'])} steps)",
           f"- escalator beside a flight: {pr['escalator_flight_counts'][0]}/{pr['escalator_flight_counts'][1]} "
           f"flights; running directions (recorded or team-estimated) {pr['escalator_running']}",
           f"- walker direction: first flight up, last down (platform rule); middle flights up "
           f"{pr['middle_counts'][0]}/{pr['middle_counts'][1]}; single flight up with p = {pr['single_flight_up_share']}",
           f"- lift option if TMB flags both station-lines accessible: p = "
           f"{pr['lift_counts'][0]}/{pr['lift_counts'][1]} = {pr['p_lift_given_tmb_accessible']:.2f} "
           f"(**n = {pr['lift_counts'][1]}: a rough guess, not an estimate**); absent otherwise",
           f"- metres: straight-line × U({pr['ratio_shortest'][0]:.3f}, {pr['ratio_shortest'][1]:.3f}) for the stairs "
           f"path, × U({pr['ratio_stepfree'][0]:.3f}, {pr['ratio_stepfree'][1]:.3f}) for the lift", ""]
    for policy in ("conservative", "tmb_trust"):
        res = results.get(policy)
        if not res:
            continue
        out += [f"## Policy `{policy}`", ""]
        if "robustness" in res:
            out += ["### Robustness: does the nominal route survive the unmeasured transfers?", "",
                    "| profile | P(stays feasible) | P(stays optimal) | routes using an imputed transfer | "
                    "P(feasible) for those | nominally infeasible pairs feasible in a world |",
                    "|---|---|---|---|---|---|"]
            for name, r in res["robustness"].items():
                out.append(f"| {name} | {_pct(r['p_stays_feasible'])} | {_pct(r['p_stays_optimal'])} | "
                           f"{_pct(r['share_using_imputed_transfer'])} | {_pct(r['p_stays_feasible_if_using_imputed'])} | "
                           f"{_pct(r['p_nominal_infeasible_becomes_feasible'])} |")
            out.append("")
        if "voi" in res:
            out += ["### Value of information (top 5; full ranking in `measure_next.md`)", "",
                    "| rank | transfer | share of (pair, profile) whose route or feasibility changes |",
                    "|---|---|---|"]
            for i, r in enumerate(res["voi"][:5], 1):
                out.append(f"| {i} | {_md(r['station'])} {r['from']} → {r['to']} | {_pct(r['share_changed'])} |")
            out.append("")
        if "perturb" in res:
            pt = res["perturb"]
            out += ["### Measurement tolerance (R2: ±1 step, ±10 % metres) on measured and derived transfers", "",
                    "| scenario | changed routes / feasibility (per profile) |", "|---|---|"]
            for row in pt["summary"]:
                bits = [f"{k} {v}" for k, v in row.items() if k not in ("scenario", "pairs")]
                out.append(f"| {row['scenario']} | {', '.join(bits) or 'none'} (of {row.get('pairs', 0)}) |")
            out += ["", f"{len(pt['flips'])} (profile, pair) combinations flip in at least one scenario."]
            if pt["flips"]:
                out += ["", "| profile | from → to | nominal | perturbed | scenarios |", "|---|---|---|---|---|"]
                for f in pt["flips"][:15]:
                    out.append(f"| {f['profile']} | {_md(f['from'])} → {_md(f['to'])} | {_md(f['nominal'])} | {_md(f['perturbed'])} | "
                               f"{len(f['scenarios'])} |")
            out.append("")
        if "targeted_outages" in res:
            to = res["targeted_outages"]
            out += ["### Lift outages (a): remove each lift on a returned route and replan (R3)", "",
                    "| profile | lift | routes using it | rerouted | no route | mean extra walk |",
                    "|---|---|---|---|---|---|"]
            for r in to["per_lift"]:
                out.append(f"| {r['profile']} | `{r['lift']}` | {r['routes_using_it']} | {r['rerouted']} | "
                           f"{r['no_route']} | {r['mean_extra_walk_m'] if r['mean_extra_walk_m'] is not None else '–'} m |")
            out += ["", f"{len(to['cases'])} seeded outage cases for the R3 hand check:", "",
                    "| # | profile | lift out | from → to | planned | replanned |", "|---|---|---|---|---|---|"]
            for i, c in enumerate(to["cases"], 1):
                out.append(f"| {i} | {c['profile']} | `{c['lift']}` | {_md(c['from'])} → {_md(c['to'])} | {_md(c['planned'])} | {_md(c['replanned'])} |")
            out.append("")
        if "random_outages" in res:
            out += [f"### Lift outages (b): each lift out with p = {s['p_lift_out']} (ASSUMPTION; no live feed)", "",
                    "| profile | routes hitting an out-of-service lift | of those, a replan exists |", "|---|---|---|"]
            for name, r in res["random_outages"].items():
                out.append(f"| {name} | {_pct(r['share_hitting_an_out_of_service_lift'])} | "
                           f"{_pct(r['share_of_those_with_a_replan'])} |")
            out.append("")
    (REPORTS / "simulation.md").write_text("\n".join(out) + "\n", encoding="utf-8")

    for policy in ("conservative", "tmb_trust"):
        if results.get(policy, {}).get("voi") is not None:
            break
    else:
        return
    lines = ["# What to measure next", "",
             "Value of information of each of the 16 unmeasured (imputed) directed transfers: the",
             "transfer alone is replaced by plausible versions drawn from the prior (everything else",
             "nominal), and we count the share of (origin–destination pair, profile) combinations whose",
             "route (rides and transfers) or feasibility changes. Higher = walking this transfer is",
             "more likely to change what the planner tells people.", "",
             f"Seed {results['seed']}, {s['n_voi_samples']} samples per transfer, {s['n_origins']} seeded "
             "origins × every destination, 3 profiles. The prior rests on 5 walked transfers.", ""]
    for policy in ("conservative", "tmb_trust"):
        voi = results.get(policy, {}).get("voi")
        if not voi:
            continue
        lines += [f"## Policy `{policy}`", "",
                  "| rank | station | transfer | share changed | feasibility changed | TMB both accessible | straight line |",
                  "|---|---|---|---|---|---|---|"]
        for i, r in enumerate(voi, 1):
            lines.append(f"| {i} | {_md(r['station'])} | {r['from']} → {r['to']} | {_pct(r['share_changed'])} | "
                         f"{_pct(r['share_feasibility_changed'])} | {'yes' if r['tmb_both_accessible'] else 'no'} | "
                         f"{r['straight_line_m']:g} m |")
        lines.append("")
    (REPORTS / "measure_next.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
