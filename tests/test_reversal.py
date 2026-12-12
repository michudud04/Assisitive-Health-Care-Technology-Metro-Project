"""Reverse derivation and the escalator usability rule."""
from dataclasses import replace

from hypothesis import given, strategies as st

from metro_router.model import EdgeAttrs, WARN_REVERSE
from metro_router.profiles import Profile, edge_cost
from metro_router.transfers import load_measured


def test_double_reverse_identity(network):
    for dt in network.transfers.values():
        for g in dt.variants.values():
            assert g.reversed().reversed() == g


def test_derived_reverse_properties(network, cfg):
    from metro_router.load import load_stations
    from metro_router.network import line_sequences, measured_variant
    from metro_router.transfers import load_annotations
    seqs = line_sequences(load_stations())
    measured = {(c[0][1], c[1][1]): (t, c) for t, c, _g in load_measured(network.cfg).values()}
    for (a, b), dt in network.transfers.items():
        if dt.provenance != "derived_reverse":
            continue
        t, codes = measured[(b, a)]
        for (da, db), g in dt.variants.items():
            assert g.from_code == a and g.to_code == b
            src = measured_variant(t, codes, db, da, network.cfg, load_annotations(), seqs)
            assert g == src.reversed()
            assert sorted(e.attrs.metres for e in g.edges) == sorted(e.attrs.metres for e in src.edges)
            for e, f in zip(g.edges, src.edges):
                assert e.attrs.provenance == "derived_reverse"
                assert WARN_REVERSE in e.attrs.warnings
                assert e.attrs.escalator_running == f.attrs.escalator_running
                assert e.attrs.barriers == f.attrs.barriers
                assert (e.u, e.v) == (f.v, f.u)


def test_escalator_chain_costs_every_escalator(cfg):
    """Escalators in a row are all ridden (Collblanc, 6); parallel ones count once."""
    m = load_measured(cfg)
    p = Profile("only_escalators", w_metre=0, w_step_up=0, w_step_down=0, w_escalator=10, w_unverified=0)
    cost = {e.attrs.source_ref: edge_cost(e.attrs, p, 0)
            for t in m.values() for h in (t[2], t[2].reversed())
            for e in h.edges if e.attrs.mode == "escalator"}
    assert cost.pop("collblanc_L9_L5#2.1") == 60
    assert cost and set(cost.values()) == {10}


def test_escalator_usability_trusted(cfg):
    c = cfg.with_overrides({"network.trust_unconfirmed_directions": True})
    m = load_measured(c)
    g = m["zona_universitaria_L3_L9"][2]
    esc = {e.attrs.source_ref: e.attrs for e in g.edges if e.attrs.mode == "escalator"}
    # Zona seg 4: the walker goes down from L3 to L9S (Person 5, confirmed 2026-12-12); it runs up
    assert not esc["zona_universitaria_L3_L9#4.2"].escalator_usable
    assert esc["zona_universitaria_L3_L9#1.2"].escalator_usable           # walker up, runs up (estimate)
    rev = {e.attrs.source_ref: e.attrs for e in g.reversed().edges if e.attrs.mode == "escalator"}
    assert rev["zona_universitaria_L3_L9#4.2"].escalator_usable           # reversed: walker up, runs up
    assert rev["zona_universitaria_L3_L9#1.2"].escalator_usable is False  # reversed: walker down, runs up
    col = {e.attrs.source_ref: e.attrs for e in m["collblanc_L9_L5"][2].edges}
    assert col["collblanc_L9_L5#2.1"].escalator_running == "both" and col["collblanc_L9_L5#2.1"].escalator_usable
    pds = m["placa_de_sants_L5_L1"][2]
    both = [e for e in pds.edges if e.attrs.escalator_running == "both"][0]
    assert both.attrs.escalator_usable
    assert [e for e in pds.reversed().edges if e.attrs.escalator_running == "both"][0].attrs.escalator_usable
    # default config: seg8 'down' + up escalator -> unusable either way
    s8 = [e for e in pds.edges if e.attrs.source_ref == "placa_de_sants_L5_L1#8.2"][0]
    assert not s8.attrs.escalator_usable


def test_unconfirmed_is_unknown(cfg):
    from metro_router.transfers import load_annotations
    ann = {k: {**v, "confirmed": False} for k, v in load_annotations().items()}
    m = load_measured(cfg, annotations=ann)
    for _t, _c, g in m.values():
        for e in g.edges:
            assert e.attrs.walker_vertical == "unknown"
            if e.attrs.mode == "escalator" and e.attrs.escalator_running != "both":
                assert not e.attrs.escalator_usable


attrs_strategy = st.builds(
    EdgeAttrs,
    metres=st.floats(0, 500, allow_nan=False),
    steps=st.one_of(st.none(), st.integers(0, 60)),
    walker_vertical=st.sampled_from(["up", "down", "unknown"]),
    mode=st.sampled_from(["walk", "stairs", "escalator", "elevator", "ramp", "incline", "exit"]),
    escalator_running=st.sampled_from([None, "up", "down", "both"]),
    provenance=st.sampled_from(["measured", "derived_reverse", "imputed_tmb", "imputed_default"]),
    annotated_vertical=st.sampled_from(["up", "down", "unknown"]),
    warnings=st.lists(st.sampled_from(["a", "b", "lift status not checked"]), max_size=3).map(tuple),
)


@given(attrs_strategy)
def test_reverse_involution_property(a):
    if a.provenance == "derived_reverse" and WARN_REVERSE not in a.warnings:
        a = replace(a, warnings=a.warnings + (WARN_REVERSE,))
    assert a.reversed().reversed() == a
    r = a.reversed()
    assert r.escalator_running == a.escalator_running
    assert r.metres == a.metres and r.barriers == a.barriers
    if a.mode == "escalator" and a.escalator_running in ("up", "down"):
        # a one-way escalator is never usable in both directions of travel
        assert not (a.escalator_usable and r.escalator_usable)
