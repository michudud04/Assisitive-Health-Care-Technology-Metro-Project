"""Each interpretation toggle changes only the edges it is meant to change."""
import pytest

from metro_router.network import build_platforms
from metro_router.load import load_stations
from metro_router.transfers import (PARSING_CHOICES, TOGGLE_AFFECTS, TOGGLE_CHOICES,
                                    load_measured)


def _seg(ref):
    return int(ref.split("#")[1].split(".")[0])


def _edges(m):
    return {tid: {e.attrs.source_ref: e for e in g.edges} for tid, (_t, _c, g) in m.items()}


CASES = [(k, v) for k, vs in TOGGLE_CHOICES.items() for v in vs]


def test_defaults_are_listed_choices(cfg):
    for k, vs in {**TOGGLE_CHOICES, **PARSING_CHOICES}.items():
        assert cfg.get(k) == vs[0], k


@pytest.mark.parametrize("key,value", CASES)
def test_toggle_locality(cfg, measured, key, value):
    if value == cfg.get(key):
        return
    c = cfg.with_overrides({key: value})
    base, new = _edges(measured), _edges(load_measured(c))
    target, segs = TOGGLE_AFFECTS[key]
    changed = False
    for tid in base:
        if tid != target:
            assert base[tid] == new[tid], f"{key}={value} changed {tid}"
            continue
        for ref in set(base[tid]) | set(new[tid]):
            b, n = base[tid].get(ref), new[tid].get(ref)
            if _seg(ref) in segs:
                changed |= (b != n)
            else:
                assert b is not None and n is not None, f"{key}={value}: {ref} appeared/vanished"
                assert b.attrs == n.attrs, f"{key}={value}: {ref} attrs changed"
    if target == "platform":
        stations = load_stations()
        pb, pn = build_platforms(stations, measured, cfg), build_platforms(stations, load_measured(c), c)
        for k in pb:
            if pb[k].name == segs:
                changed |= pb[k] != pn[k]
            else:
                assert pb[k] == pn[k]
    assert changed, f"{key}={value} changed nothing"


@pytest.mark.parametrize("key,value,expected", [
    ("interp.parsing.distance_choice", "min",
     {"zona_universitaria_L3_L9#4.1", "zona_universitaria_L3_L9#4.2", "zona_universitaria_L3_L9#4.3",
      "collblanc_L9_L5#1", "collblanc_L9_L5#5"}),
    ("interp.parsing.extra_steps_as_steps", False,
     {"zona_universitaria_L3_L9#1.1", "collblanc_L9_L5#6.1", "placa_de_sants_L5_L1#2.1",
      "placa_de_sants_L5_L1#8.1"}),
])
def test_parsing_toggles(cfg, measured, key, value, expected):
    new = _edges(load_measured(cfg.with_overrides({key: value})))
    base = _edges(measured)
    changed = {ref for tid in base for ref in base[tid] if base[tid][ref].attrs != new[tid][ref].attrs}
    assert changed == expected
