"""Parser: every segment/option is represented; hand-computed regression values hold."""
import pytest

from metro_router.load import Config, load_transfers_json
from metro_router.network import build_network
from metro_router.transfers import (EXPECTED_CODES, expand_transfer, load_annotations,
                                    shortest_path, step_free_edge)

# Hand-calculated from the JSON (max distances, default interpretations), WITHOUT the team's
# estimates in config/estimates.yaml (test_estimates_on_top checks what those add).
REGRESSION = {
    "zona_universitaria_L3_L9": (56, 110, 175),   # segment 4 walk of 50 m (correction 2026-12-10)
    "collblanc_L9_L5": (75, 77, 77),              # lift to each L5 platform (correction 2026-12-12)
    "placa_de_sants_L5_L1": (253, 284.2, None),
    "espanya_L1_L3": (189, 225, 240),
    "sants_estacio_L3_L5": (189, 250, 265),
}

# Options deliberately left out by a default interpretation toggle.
EXCLUDED_BY_DEFAULT = {"espanya_L1_L3#2.3": "interp.espanya.seg2_elevator_on_route"}


def expected_refs(t):
    refs = set()
    for s in t["segments"]:
        if s["options"]:
            refs |= {f"{t['id']}#{s['order']}.{i}" for i in range(1, len(s["options"]) + 1)}
        else:
            refs.add(f"{t['id']}#{s['order']}")
    return refs


def test_codes_resolve(measured):
    for tid, (_t, codes, _g) in measured.items():
        assert codes == EXPECTED_CODES[tid]


def test_every_segment_and_option_represented(measured):
    for tid, (t, _codes, g) in measured.items():
        got = {e.attrs.source_ref for e in g.edges}
        want = expected_refs(t) - set(EXCLUDED_BY_DEFAULT)
        assert want <= got, f"{tid} missing {want - got}"
        assert not (got - expected_refs(t)), f"{tid} unexpected {got - expected_refs(t)}"


def test_excluded_option_appears_when_toggled(cfg):
    c = cfg.with_overrides({"interp.espanya.seg2_elevator_on_route": True})
    t = next(t for t in load_transfers_json()["transfers"] if t["id"] == "espanya_L1_L3")
    g = expand_transfer(t, c, load_annotations())
    assert {e.attrs.source_ref for e in g.edges} == expected_refs(t)


def walkthrough_only(cfg):
    """Config without the team's estimates (config/estimates.yaml)."""
    return Config({k: v for k, v in cfg.params.items() if not k.startswith("est.")})


@pytest.mark.parametrize("tid", sorted(REGRESSION))
def test_regression_values(network, cfg, tid):
    from metro_router.transfers import load_measured
    straight, shortest, stepfree = REGRESSION[tid]
    row = network.ratio_rows[tid]
    assert round(row["straight_line_m"]) == straight
    g = load_measured(walkthrough_only(cfg))[tid][2]
    assert shortest_path(g)[0] == pytest.approx(shortest)
    sf = shortest_path(g, step_free_edge)
    if stepfree is None:
        assert sf is None
    else:
        assert sf[0] == pytest.approx(stepfree)


def test_estimates_on_top(network, measured):
    """With the team's estimates: Zona segment-1 lift 40 m (step-free 175 -> 215 m), Espanya
    incline 20 m (225 -> 245 m, 240 -> 260 m)."""
    rows = network.ratio_rows
    assert (rows["zona_universitaria_L3_L9"]["shortest_m"], rows["zona_universitaria_L3_L9"]["step_free_m"]) == (110, 215)
    assert (rows["espanya_L1_L3"]["shortest_m"], rows["espanya_L1_L3"]["step_free_m"]) == (245, 260)


def test_ratio_ranges(network):
    rs = [r["ratio_shortest"] for r in network.ratio_rows.values()]
    rf = [r["ratio_step_free"] for r in network.ratio_rows.values() if r["ratio_step_free"]]
    assert 1.02 <= min(rs) and max(rs) <= 1.98
    assert 1.02 <= min(rf) and max(rf) <= 3.87


def test_transfer_counts(network):
    provs = [dt.provenance for dt in network.transfers.values()]
    assert len(provs) == 26
    assert provs.count("measured") == 5
    assert provs.count("derived_reverse") == 5
    assert sum(p.startswith("imputed") for p in provs) == 16


def test_collblanc_direction_variants(network):
    dt = network.transfers[(916, 515)]
    vdh = dt.variants[("+", "+")]       # L5 "+" = towards Vall d'Hebron
    cor = dt.variants[("+", "-")]       # towards Cornellà
    assert vdh.variant == "default" and cor.variant == "other_direction"
    assert shortest_path(vdh)[0] == 77
    assert shortest_path(cor)[0] == 40 + 18
    refs = {e.attrs.source_ref for e in cor.edges}
    assert "collblanc_L9_L5#4" not in refs and "collblanc_L9_L5#5" not in refs
    assert all("variant derived from notes" in e.attrs.warnings for e in cor.edges)
    # every other measured transfer: same graph for every direction combination
    for key in [(314, 918), (517, 120), (122, 321), (319, 518)]:
        gs = list(network.transfers[key].variants.values())
        assert all(g.edges == gs[0].edges for g in gs)


def test_seg6_off_cornella_variant(cfg):
    c = cfg.with_overrides({"interp.collblanc.seg6_on_route": False})
    net = build_network(c)
    cor = net.transfers[(916, 515)].variants[("+", "-")]
    assert {e.attrs.source_ref for e in cor.edges} == {
        "collblanc_L9_L5#1", "collblanc_L9_L5#2.1", "collblanc_L9_L5#2.2", "collblanc_L9_L5#3"}


def test_edge_rules(measured):
    edges = [e for _t, _c, g in measured.values() for e in g.edges]
    for e in edges:
        a = e.attrs
        if a.mode == "elevator":
            assert "lift status not checked" in a.warnings
        if a.mode == "escalator" and a.escalator_running is None:
            assert not a.escalator_usable
        assert a.provenance == "measured"
    inc = [e for e in edges if e.attrs.mode == "incline"]
    assert len(inc) == 1 and any("gradient" in w for w in inc[0].attrs.warnings)
    door = [e for e in edges if e.attrs.barriers]
    assert [e.attrs.source_ref for e in door] == ["placa_de_sants_L5_L1#4"]
    assert door[0].attrs.barriers == ("push_door",)


def test_boarding_gaps(network, cfg):
    p = network.platforms
    for code in (122, 517, 120):
        assert p[(code, "+")].boarding_gap_cm == 40 and p[(code, "+")].gap_provenance == "measured"
    assert p[(321, "+")].boarding_gap_cm == 0 and p[(321, "+")].gap_provenance == "imputed_tmb"
    for code in (127, 522, 528, 529):        # TMB "No accessible", not measured
        assert p[(code, "+")].boarding_gap_cm is None
        assert p[(code, "+")].gap_provenance == "imputed_tmb"
    assert p[(315, "+")].boarding_gap_cm == 0 and p[(315, "+")].gap_provenance == "imputed_tmb"
    net = build_network(cfg.with_overrides({"interp.espanya.gap_platform": "both"}))
    assert net.platforms[(122, "+")].boarding_gap_cm == 40
    assert net.platforms[(321, "+")].boarding_gap_cm == 40
    assert net.platforms[(321, "+")].gap_provenance == "measured"


def test_imputation_policies(cfg):
    cons = build_network(cfg, policy="conservative")
    trust = build_network(cfg, policy="tmb_trust")
    for key, dt in cons.transfers.items():
        if not dt.provenance.startswith("imputed"):
            continue
        g = next(iter(dt.variants.values()))
        assert len(g.edges) == 1
        e = g.edges[0].attrs
        assert e.mode == "stairs" and e.steps is None and e.walker_vertical == "unknown"
        assert e.provenance == "imputed_default"
        a, b = cons.stations[key[0]], cons.stations[key[1]]
        g2 = next(iter(trust.transfers[key].variants.values()))
        lifts = [x for x in g2.edges if x.attrs.mode == "elevator"]
        assert len(lifts) == (1 if a.tmb_accessible and b.tmb_accessible else 0)
        for x in lifts:
            assert x.attrs.provenance == "imputed_tmb" and x.attrs.steps == 0
            assert "not walked; TMB lists both platforms as accessible" in x.attrs.warnings


def test_ride_edges(network):
    # 102 undirected ride edges -> 204 directed
    assert len(network.rides) == 204
    # L5 towards Vall d'Hebron is "+"
    r = [r for r in network.rides if r.from_key == (515, "+")]
    assert len(r) == 1 and r[0].to_key == (516, "+")
    # termini: nothing beyond the end
    assert not [r for r in network.rides if r.from_key == (534, "+")]
    assert not [r for r in network.rides if r.from_key == (509, "-")]
