"""Simulation: prior derived from the data, seeded reproducibility, analyses behave."""
import random

from metro_router.profiles import load_profiles
from metro_router.search import Planner
from metro_router.simulate import (SIM_WARNING, derive_prior, imputed_pairs, lift_refs_on, macro_cost,
                                   perturb, perturbed, run_all, sample_transfer, targeted_outages, world)


def test_prior_matches_the_walked_transfers(network):
    pr = derive_prior(network)
    assert len(pr.steps_per_flight) == 13 and min(pr.steps_per_flight) == 4 and max(pr.steps_per_flight) == 45
    assert sorted(pr.n_flights) == [1, 1, 2, 3, 6]
    # 6 recorded + zona#1.2 (up, Person 5) + collblanc#2.1 (both, Trenscat) from config/estimates.yaml
    assert pr.escalator_running == {"up": 7, "both": 2}
    assert pr.middle_counts == (3, 6)        # Zona seg 4 goes down (confirmed 2026-12-12)
    assert pr.lift_counts == (3, 3)          # Zona, Collblanc, Sants Estació
    assert abs(pr.ratio_shortest[0] - 1.0247) < 1e-3 and abs(pr.ratio_shortest[1] - 1.9797) < 1e-3
    assert abs(pr.ratio_stepfree[0] - 1.0247) < 1e-3 and abs(pr.ratio_stepfree[1] - 3.8695) < 1e-3


def test_samples_are_marked_and_follow_the_prior(network):
    pr = derive_prior(network)
    rng = random.Random(1)
    a, b = network.stations[126], network.stations[326]          # Catalunya L1 -> L3
    for _ in range(200):
        g = sample_transfer(pr, a, b, rng)
        assert all(SIM_WARNING in e.attrs.warnings for e in g.edges)
        assert all(e.attrs.provenance != "measured" for e in g.edges)
        flights = [e.attrs for e in g.edges if e.attrs.mode == "stairs"]
        assert all(f.steps in pr.steps_per_flight for f in flights)
        if len(flights) > 1:
            assert flights[0].walker_vertical == "up" and flights[-1].walker_vertical == "down"
    c, d = network.stations[122], network.stations[321]          # Espanya: L1 not TMB accessible
    assert not any(e.attrs.mode == "elevator" for _ in range(100)
                   for e in sample_transfer(pr, c, d, rng).edges)


def test_world_replaces_only_imputed(network):
    pr = derive_prior(network)
    w = world(network, pr, random.Random(3))
    for k, dt in network.transfers.items():
        same = all(w.transfers[k].variants[c] is g for c, g in dt.variants.items())
        assert same == (not dt.provenance.startswith("imputed")), k
    # both directions of a physical transfer share one (reversed) sample
    for a, b in imputed_pairs(network):
        if a < b:
            g = next(iter(w.transfers[(a, b)].variants.values()))
            gr = next(iter(w.transfers[(b, a)].variants.values()))
            assert gr == g.reversed()


def test_macro_cost_reproduces_route_cost(network):
    profiles = load_profiles()
    for name in profiles.profiles:
        planner = Planner(network, profiles[name])
        for o in network.groups[::15]:
            for r in planner.routes_from(o).values():
                if r is not None:
                    assert abs(macro_cost(planner, r) - r.cost) < 1e-6


def test_seeded_runs_are_reproducible():
    kw = dict(which=("robustness", "voi"), n_worlds=2, n_voi=1, n_origins=3,
              policies=("tmb_trust",), write=False)
    a, b = run_all(**kw), run_all(**kw)
    assert a["tmb_trust"]["robustness"] == b["tmb_trust"]["robustness"]
    assert a["tmb_trust"]["voi"] == b["tmb_trust"]["voi"]


def test_identity_perturbation_flips_nothing(network):
    net_p = perturbed(network, lambda r: 0, lambda r: 1.0)
    profiles = load_profiles()
    for name in profiles.profiles:
        a, b = Planner(network, profiles[name]), Planner(net_p, profiles[name])
        for o in network.groups[::20]:
            ra, rb = a.routes_from(o), b.routes_from(o)
            assert {d: r and r.signature() for d, r in ra.items()} == \
                   {d: r and r.signature() for d, r in rb.items()}


def test_targeted_outages_avoid_the_removed_lift(network):
    out = targeted_outages(network, load_profiles(), seed=1, n_cases=10)
    assert len(out["cases"]) == 10
    for c in out["cases"]:
        assert c["lift"].split("#")[1] in c["planned"]
    profiles = load_profiles()
    row = next(r for r in out["per_lift"] if r["profile"] == "walker_or_rollator")
    planner = Planner(network, profiles["walker_or_rollator"], disabled=frozenset([row["lift"]]))
    for o in network.groups[::10]:
        for r in planner.routes_from(o).values():
            if r is not None:
                assert row["lift"] not in lift_refs_on(r)
