"""Search: exactness (oracle, Level 1 brute force), safety and monotonicity properties."""
import functools
import random

from hypothesis import HealthCheck, given, settings, strategies as st

from metro_router.evaluate import Oracle
from metro_router.load import Config
from metro_router.network import build_network
from metro_router.profiles import EPS, Profile, edge_cost, load_profiles
from metro_router.search import Planner, k_cheapest_routes, route_violations, transfer_pareto
from metro_router.transfers import all_paths


@functools.lru_cache(maxsize=None)
def net_for(policy):
    return build_network(Config.load(), policy=policy)


PROFILES = load_profiles()

# ------------------------------------------------------------------ independent safety checker
# Written from the task rules, not from metro_router.profiles, so it can catch rule bugs.


def _stairs_ok(steps, vertical, p):
    for d, lim in (("up", p.max_steps_up_per_flight), ("down", p.max_steps_down_per_flight)):
        if lim is None:
            continue
        if vertical in (d, "unknown"):
            if steps is None or steps > lim:
                return False
    return True


def _gap_ok(cm, prov, p):
    if not p.allow_unverified and prov != "measured":
        return False
    if cm == 0:
        return True
    if (p.max_steps_up_per_flight is not None and p.max_steps_up_per_flight < 1) or \
            (p.max_steps_down_per_flight is not None and p.max_steps_down_per_flight < 1):
        return False
    if p.max_step_height_cm is not None and (cm is None or cm > p.max_step_height_cm):
        return False
    return True


def _edge_ok(a, p):
    if not p.allow_unverified and a.provenance != "measured":
        return False
    if a.mode == "stairs" and not _stairs_ok(a.steps, a.walker_vertical, p):
        return False
    if a.mode == "escalator":
        if a.escalator_running is None:
            return False
        if a.escalator_running != "both" and a.escalator_running != a.walker_vertical:
            return False
        dirs = ("up", "down") if a.walker_vertical == "unknown" else (a.walker_vertical,)
        if ("up" in dirs and not p.escalator_up_ok) or ("down" in dirs and not p.escalator_down_ok):
            return False
    if a.mode == "incline" and not p.unknown_inclines_ok:
        return False
    if a.barriers and not p.push_doors_ok:
        return False
    return True


def independent_check(net, route, p):
    bad = []
    walk = 0.0
    for s in route.steps:
        if s[0] in ("board", "alight", "entry", "exit"):
            pl = net.platforms[s[1]]
            if not _gap_ok(pl.boarding_gap_cm, pl.gap_provenance, p):
                bad.append(("gap", s[1]))
            if s[0] in ("entry", "exit"):
                walk += s[2].metres
                if not _edge_ok(s[2], p):
                    bad.append(("access", s[2].source_ref))
        elif s[0] == "transfer":
            for key in (s[1], s[2]):
                pl = net.platforms[key]
                if not _gap_ok(pl.boarding_gap_cm, pl.gap_provenance, p):
                    bad.append(("gap", key))
            m = sum(e.attrs.metres for e in s[4].edges)
            walk += m
            if p.max_walk_per_transfer_m is not None and m > p.max_walk_per_transfer_m + EPS:
                bad.append(("transfer walk", m))
            for e in s[4].edges:
                if not _edge_ok(e.attrs, p):
                    bad.append(("edge", e.attrs.source_ref))
                if e.attrs.mode == "stairs" and e.attrs.walker_vertical == "unknown" and \
                        0 in (p.max_steps_up_per_flight, p.max_steps_down_per_flight):
                    bad.append(("unknown-direction stairs", e.attrs.source_ref))
    if p.max_walk_total_m is not None and walk > p.max_walk_total_m + EPS:
        bad.append(("total walk", walk))
    if route.transfers > p.max_transfers:
        bad.append(("transfers", route.transfers))
    return bad


profile_st = st.builds(
    Profile,
    name=st.just("random"),
    max_steps_up_per_flight=st.one_of(st.none(), st.integers(0, 50)),
    max_steps_down_per_flight=st.one_of(st.none(), st.integers(0, 50)),
    escalator_up_ok=st.booleans(),
    escalator_down_ok=st.booleans(),
    max_step_height_cm=st.one_of(st.none(), st.sampled_from([0, 20, 40, 60])),
    push_doors_ok=st.booleans(),
    unknown_inclines_ok=st.booleans(),
    max_walk_per_transfer_m=st.one_of(st.none(), st.floats(40, 400)),
    max_walk_total_m=st.one_of(st.none(), st.floats(60, 1200)),
    max_transfers=st.integers(0, 3),
    allow_unverified=st.booleans(),
    w_metre=st.floats(0.1, 3), w_step_up=st.floats(0, 5), w_step_down=st.floats(0, 5),
    w_escalator=st.floats(0, 50), w_lift=st.floats(0, 80), w_transfer=st.floats(0, 200),
    w_ride_second=st.floats(0, 2), w_unverified=st.floats(0, 60),
)
groups_st = st.sampled_from(net_for("conservative").groups)
mode_st = st.sampled_from(["platform", "street"])
policy_st = st.sampled_from(["conservative", "tmb_trust"])


# ------------------------------------------------------------------ Level 1 exactness

def _pareto(points):
    pts = sorted(set(points))
    return {a for a in pts if not any(
        b != a and b[0] <= a[0] + EPS and b[1] <= a[1] + EPS and b[2] <= a[2] for b in pts)}


def test_level1_matches_bruteforce():
    rng = random.Random(7)
    profs = list(PROFILES.profiles.values())
    profs += [Profile("r1", max_steps_up_per_flight=20, max_steps_down_per_flight=0,
                      max_walk_per_transfer_m=130, escalator_down_ok=False),
              Profile("r2", max_steps_up_per_flight=0, escalator_up_ok=True,
                      max_walk_per_transfer_m=250, allow_unverified=False),
              Profile("r3", w_step_up=rng.uniform(0, 5), w_lift=rng.uniform(0, 80))]
    from metro_router.profiles import counts_as_unverified_element, edge_violations
    for policy in ("conservative", "tmb_trust"):
        net = net_for(policy)
        graphs = {id(g): g for dt in net.transfers.values() for g in dt.variants.values()}
        for g in graphs.values():
            for p in profs:
                got = {(round(l.cost, 6), round(l.metres, 6), l.unverified)
                       for l in transfer_pareto(g, p, net.unknown_flight_steps)}
                pts = []
                for path in all_paths(g):
                    if any(edge_violations(e.attrs, p) for e in path):
                        continue
                    m = sum(e.attrs.metres for e in path)
                    if p.max_walk_per_transfer_m is not None and m > p.max_walk_per_transfer_m + EPS:
                        continue
                    pts.append((round(sum(edge_cost(e.attrs, p, net.unknown_flight_steps) for e in path), 6),
                                round(m, 6), sum(int(counts_as_unverified_element(e.attrs)) for e in path)))
                assert got == _pareto(pts), (g.transfer_id, p.name)


# ------------------------------------------------------------------ oracle

def test_oracle_seeded_sample():
    rng = random.Random(2026)
    for policy in ("conservative", "tmb_trust"):
        net = net_for(policy)
        origins = rng.sample(net.groups, 3)
        for mode in ("platform", "street"):
            for p in PROFILES.profiles.values():
                planner = Planner(net, p, mode)
                for o in origins:
                    routes = planner.routes_from(o)
                    best = Oracle(net, p, mode).best_from(o)
                    for d, r in routes.items():
                        want = best.get(d)
                        got = None if r is None else (round(r.cost, 6), r.unverified, r.transfers)
                        assert got == want, (policy, mode, p.name, o, d, got, want)


# ------------------------------------------------------------------ safety

@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(p=profile_st, o=groups_st, d=groups_st, mode=mode_st, policy=policy_st)
def test_safety_property(p, o, d, mode, policy):
    if o == d:
        return
    net = net_for(policy)
    r = Planner(net, p, mode).route(o, d)
    if r is None:
        return
    assert independent_check(net, r, p) == []
    for s in r.steps:
        if s[0] == "transfer":
            for e in s[4].edges:
                a = e.attrs
                if a.mode == "stairs" and a.walker_vertical == "unknown":
                    assert p.max_steps_up_per_flight != 0 and p.max_steps_down_per_flight != 0
                if not p.allow_unverified:
                    assert a.provenance == "measured"


def test_safety_exhaustive_for_configured_profiles():
    for policy in ("conservative", "tmb_trust"):
        net = net_for(policy)
        for mode in ("platform", "street"):
            for p in PROFILES.profiles.values():
                planner = Planner(net, p, mode)
                for o in net.groups:
                    for d, r in planner.routes_from(o).items():
                        if r is not None:
                            assert independent_check(net, r, p) == [], (policy, mode, p.name, o, d)


# ------------------------------------------------------------------ monotonicity

def _tighten(p, which, rng):
    if which == "up":
        return p.with_(max_steps_up_per_flight=rng.randint(0, p.max_steps_up_per_flight)
                       if p.max_steps_up_per_flight is not None else rng.randint(0, 50))
    if which == "down":
        return p.with_(max_steps_down_per_flight=rng.randint(0, p.max_steps_down_per_flight)
                       if p.max_steps_down_per_flight is not None else rng.randint(0, 50))
    if which == "esc_up":
        return p.with_(escalator_up_ok=False)
    if which == "esc_down":
        return p.with_(escalator_down_ok=False)
    if which == "height":
        return p.with_(max_step_height_cm=rng.choice([0, 20, 40]) if p.max_step_height_cm is None
                       else max(0, p.max_step_height_cm - 20))
    if which == "door":
        return p.with_(push_doors_ok=False)
    if which == "incline":
        return p.with_(unknown_inclines_ok=False)
    if which == "walk_transfer":
        cur = p.max_walk_per_transfer_m or 400
        return p.with_(max_walk_per_transfer_m=cur * rng.uniform(0.3, 1.0))
    if which == "walk_total":
        cur = p.max_walk_total_m or 1200
        return p.with_(max_walk_total_m=cur * rng.uniform(0.3, 1.0))
    if which == "transfers":
        return p.with_(max_transfers=rng.randint(0, p.max_transfers))
    if which == "unverified":
        return p.with_(allow_unverified=False)
    raise ValueError(which)


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(p=profile_st, o=groups_st, mode=mode_st, policy=policy_st,
       which=st.sampled_from(["up", "down", "esc_up", "esc_down", "height", "door", "incline",
                              "walk_transfer", "walk_total", "transfers", "unverified"]),
       seed=st.integers(0, 10_000))
def test_monotonicity(p, o, mode, policy, which, seed):
    net = net_for(policy)
    tight = _tighten(p, which, random.Random(seed))
    loose_r = Planner(net, p, mode).routes_from(o)
    tight_r = Planner(net, tight, mode).routes_from(o)
    for d in loose_r:
        lr, tr = loose_r[d], tight_r[d]
        if tr is not None:
            assert lr is not None, f"tightening {which} made {o}->{d} feasible"
            assert tr.cost >= lr.cost - 1e-6, f"tightening {which} lowered the cost {o}->{d}"


# ------------------------------------------------------------------ examples and diagnostics

def _group(net, name):
    return next(g for g, n in net.group_names.items() if n == name)


def test_known_route_direct_ride():
    net = net_for("conservative")
    r = Planner(net, PROFILES["walker_or_rollator"]).route(_group(net, "Zona Universitària"),
                                                          _group(net, "Collblanc"))
    assert r is not None and r.transfers == 0
    rides = [s[1] for s in r.steps if s[0] == "ride"]
    assert [x.line for x in rides] == ["L9S"] and rides[0].from_key == (918, "-")


def test_no_route_diagnostics():
    net = net_for("conservative")
    crutches, free = PROFILES["walker_or_rollator"], PROFILES["no_limitation"]
    o, d = _group(net, "Plaça de Sants"), _group(net, "Hospital Clínic")
    assert Planner(net, crutches).route(o, d) is None        # 40 cm step on both Plaça de Sants lines
    alts = k_cheapest_routes(net, free, o, d, k=3)
    assert len(alts) == 3
    assert len({a.macro_signature() for a in alts}) == 3
    assert alts[0].cost <= alts[1].cost <= alts[2].cost
    best_free = Planner(net, free).route(o, d)
    assert abs(alts[0].cost - best_free.cost) < 1e-6
    for a in alts:
        v = route_violations(net, a, crutches)
        assert any("40" in reason for _w, _e, reason in v)
