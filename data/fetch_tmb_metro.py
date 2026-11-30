"""Fetch Barcelona metro station data from the TMB API.

Default run (no flags): lines + stations per line -> data/raw/*.json, data/stations.csv,
data/edges.csv.

Optional fetches (never run by tests or evaluation; all other code works without them):
  --accessos   GET /v1/transit/estacions/{CODI_GRUP_ESTACIO}/accessos for every group code
               in data/stations.csv -> data/raw/accessos_{group}.json
  --gtfs       GET /v1/static/datasets/gtfs.zip -> data/raw/gtfs.zip

Needs TMB_APP_ID and TMB_APP_KEY in the environment (or a .env file).
"""

import argparse
import csv
import itertools
import json
import os
from pathlib import Path

API = "https://api.tmb.cat/v1"
BASE = f"{API}/transit"
# L9 is split in two disconnected sections in the API: L9N and L9S
WANTED_LINES = {"L1", "L3", "L5", "L9N", "L9S"}
OUT = Path("data")


def load_raw_json(path):
    """Load a raw TMB JSON file. Tries UTF-8 first, then cp1252.

    Older files in data/raw/ were written with the platform default encoding (cp1252)
    because write_text was called without encoding=.
    """
    raw = Path(path).read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return json.loads(text)


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def auth():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    try:
        return {"app_id": os.environ["TMB_APP_ID"], "app_key": os.environ["TMB_APP_KEY"]}
    except KeyError:
        raise SystemExit("Set TMB_APP_ID and TMB_APP_KEY environment variables first.")


def get(path, params, base=BASE):
    import requests
    r = requests.get(f"{base}{path}", params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def field(props, *candidates):
    """Return the first field present. Fails loudly so you see the real field names."""
    for c in candidates:
        if c in props:
            return props[c]
    raise KeyError(f"None of {candidates} in feature. Available fields: {sorted(props)}")


def fetch_accessos(params):
    """(a) Per-entrance accessibility for every station group in data/stations.csv."""
    with open(OUT / "stations.csv", encoding="utf-8") as fh:
        groups = sorted({row["group_code"] for row in csv.DictReader(fh)})
    (OUT / "raw").mkdir(parents=True, exist_ok=True)
    for g in groups:
        data = get(f"/estacions/{g}/accessos", params)
        write_json(OUT / "raw" / f"accessos_{g}.json", data)
        print(f"accessos {g}: {len(data.get('features', []))} entrances")


def fetch_gtfs(params):
    """(b) The TMB GTFS feed (binary zip)."""
    import requests
    (OUT / "raw").mkdir(parents=True, exist_ok=True)
    r = requests.get(f"{API}/static/datasets/gtfs.zip", params=params, timeout=120)
    r.raise_for_status()
    (OUT / "raw" / "gtfs.zip").write_bytes(r.content)
    print(f"gtfs.zip: {len(r.content)} bytes")


def main():
    params = auth()
    (OUT / "raw").mkdir(parents=True, exist_ok=True)

    # 1. All metro lines -> pick the ones we want
    lines = get("/linies/metro", params)
    write_json(OUT / "raw" / "lines.json", lines)

    line_codes = {}
    for f in lines["features"]:
        p = f["properties"]
        name = field(p, "NOM_LINIA")
        if name in WANTED_LINES:
            line_codes[name] = field(p, "CODI_LINIA")
    missing = WANTED_LINES - set(line_codes)
    if missing:
        print(f"Warning: lines not found in API: {missing}")
    print("Lines:", line_codes)

    # 2. Stations per line
    rows = []
    for name, code in sorted(line_codes.items()):
        data = get(f"/linies/metro/{code}/estacions", params)
        write_json(OUT / "raw" / f"stations_{name}.json", data)
        seen = set()
        for f in data["features"]:
            p = f["properties"]
            station_code = field(p, "CODI_ESTACIO")
            if station_code in seen:  # guard against duplicate records per direction
                continue
            seen.add(station_code)
            coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
            rows.append({
                "line": name,
                "station_code": station_code,                       # per-line code
                "group_code": field(p, "CODI_GRUP_ESTACIO"),        # physical station, shared across lines
                "name": field(p, "NOM_ESTACIO"),
                "order": int(field(p, "ORDRE_ESTACIO")),            # position along the line
                "x": coords[0],
                "y": coords[1],
            })
        print(f"{name}: {len(seen)} stations")

    # 3. Write stations
    with open(OUT / "stations.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["line"], r["order"])))

    # 4. Build edges
    edges = []

    # Ride edges: consecutive stations along each line (undirected)
    for name, group in itertools.groupby(
        sorted(rows, key=lambda r: (r["line"], r["order"])), key=lambda r: r["line"]
    ):
        seq = list(group)
        for a, b in zip(seq, seq[1:]):
            edges.append({
                "type": "ride", "line": name,
                "from_station": a["station_code"], "to_station": b["station_code"],
                "from_name": a["name"], "to_name": b["name"],
            })

    # Transfer edges: same physical station (group_code), different lines.
    by_group = {}
    for r in rows:
        by_group.setdefault(r["group_code"], []).append(r)
    for members in by_group.values():
        for a, b in itertools.combinations(members, 2):
            if a["line"] != b["line"]:
                edges.append({
                    "type": "transfer", "line": f"{a['line']}<->{b['line']}",
                    "from_station": a["station_code"], "to_station": b["station_code"],
                    "from_name": a["name"], "to_name": b["name"],
                })

    with open(OUT / "edges.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(edges[0]))
        w.writeheader()
        w.writerows(edges)

    n_ride = sum(e["type"] == "ride" for e in edges)
    print(f"Wrote {len(rows)} station rows, {n_ride} ride edges, "
          f"{len(edges) - n_ride} transfer edges to {OUT}/")


def cli():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--accessos", action="store_true", help="fetch per-entrance accessibility only")
    ap.add_argument("--gtfs", action="store_true", help="fetch the GTFS zip only")
    args = ap.parse_args()
    if args.accessos or args.gtfs:
        params = auth()
        if args.accessos:
            fetch_accessos(params)
        if args.gtfs:
            fetch_gtfs(params)
    else:
        main()


if __name__ == "__main__":
    cli()
