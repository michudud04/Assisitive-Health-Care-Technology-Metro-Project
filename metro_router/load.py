"""Loading of repo data and config. No network access anywhere in this module."""
from __future__ import annotations

import copy
import csv
import json
import unicodedata
from pathlib import Path
from typing import Optional

import yaml

from .model import Assumption, StationLine

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
CONFIG = ROOT / "config"
REPORTS = ROOT / "reports"

LINES = ("L1", "L3", "L5", "L9N", "L9S")


def load_raw_json(path) -> dict:
    """Load a raw TMB JSON file: UTF-8 first, then cp1252 (older files were written in cp1252)."""
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return json.loads(text)


def normalise_name(s: str) -> str:
    """Lower-case, strip accents and punctuation variants for name matching."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.replace("·", "").replace("'", "").replace("’", "")
    return " ".join(s.lower().split())


def load_tmb_flags(raw_dir: Path = RAW) -> dict:
    """(line, station_code) -> True if TMB flags the station-line "Accessible"."""
    flags = {}
    for line in LINES:
        path = raw_dir / f"stations_{line}.json"
        if not path.exists():
            continue
        for f in load_raw_json(path)["features"]:
            p = f["properties"]
            flags[(line, int(p["CODI_ESTACIO"]))] = p["NOM_TIPUS_ACCESSIBILITAT"] == "Accessible"
    return flags


def load_stations(path: Path = DATA / "stations.csv", raw_dir: Path = RAW) -> list:
    flags = load_tmb_flags(raw_dir)
    out = []
    with open(path, encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            code = int(r["station_code"])
            out.append(StationLine(
                line=r["line"], station_code=code, group_code=int(r["group_code"]),
                name=r["name"], order=int(r["order"]), lon=float(r["x"]), lat=float(r["y"]),
                tmb_accessible=flags.get((r["line"], code)),
            ))
    return out


def load_transfers_json(path: Path = DATA / "barcelona_metro_transfers.json") -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- config

def _load_yaml(name: str, config_dir: Path = CONFIG) -> dict:
    with open(config_dir / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _is_param(node) -> bool:
    return isinstance(node, dict) and "value" in node and "tag" in node


def flatten_params(tree: dict, prefix: str = "") -> dict:
    """{"a": {"b": {"value":..,"tag":..}}} -> {"a.b": {...}}."""
    out = {}
    for k, v in tree.items():
        key = f"{prefix}{k}"
        if _is_param(v):
            out[key] = v
        elif isinstance(v, dict):
            out.update(flatten_params(v, key + "."))
    return out


class Config:
    """Tagged config values. `get("network.ride_speed_mps")` returns the plain value."""

    def __init__(self, params: dict):
        self.params = params  # id -> {"value", "tag", "note", ...}

    @classmethod
    def load(cls, config_dir: Path = CONFIG) -> "Config":
        params = {}
        for fname, ns in (("network.yaml", "network"), ("imputation.yaml", "imputation"),
                          ("interpretations.yaml", "interp"), ("simulation.yaml", "sim"),
                          ("evaluation.yaml", "eval"), ("estimates.yaml", "est")):
            path = config_dir / fname
            if path.exists():
                params.update(flatten_params(_load_yaml(fname, config_dir), ns + "."))
        return cls(params)

    def get(self, key: str, default=None):
        p = self.params.get(key)
        return default if p is None else p["value"]

    def assumption(self, key: str) -> Assumption:
        p = self.params[key]
        return Assumption(key, p["value"], p["tag"], str(p.get("note", "")).strip())

    def with_overrides(self, overrides: Optional[dict] = None) -> "Config":
        """Copy with some values replaced, e.g. {"interp.collblanc.seg6_on_route": False}."""
        params = copy.deepcopy(self.params)
        for k, v in (overrides or {}).items():
            if k not in params:
                raise KeyError(f"unknown config key {k}")
            params[k]["value"] = v
        return Config(params)

    def set_runtime(self, key: str, value, tag: str, note: str) -> None:
        """Register a value computed at runtime (e.g. detour ratios) so routes can list it."""
        self.params[key] = {"value": value, "tag": tag, "note": note}
