"""Raw TMB files are cp1252; both encodings must load."""
import importlib.util
import json

from metro_router.load import RAW, load_raw_json, load_tmb_flags


def _fetch_module():
    spec = importlib.util.spec_from_file_location("fetch_tmb_metro", RAW.parent / "fetch_tmb_metro.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)   # must not need requests / network at import time
    return mod


def test_raw_files_load():
    files = sorted(RAW.glob("stations_*.json"))
    assert len(files) == 5
    names = {f["properties"]["NOM_ESTACIO"] for p in files for f in load_raw_json(p)["features"]}
    assert "Zona Universitària" in names and "Plaça de Sants" in names


def test_cp1252_and_utf8_equivalent(tmp_path):
    data = {"name": "Zona Universitària · Plaça de Sants"}
    text = json.dumps(data, ensure_ascii=False)
    (tmp_path / "a.json").write_bytes(text.encode("cp1252"))
    (tmp_path / "b.json").write_bytes(text.encode("utf-8"))
    fetch = _fetch_module()
    for loader in (load_raw_json, fetch.load_raw_json):
        assert loader(tmp_path / "a.json") == data == loader(tmp_path / "b.json")


def test_tmb_flags():
    flags = load_tmb_flags()
    no = sorted(k for k, v in flags.items() if not v)
    assert no == [("L1", 120), ("L1", 122), ("L1", 127), ("L5", 517), ("L5", 522),
                  ("L5", 528), ("L5", 529)]
