
import csv
import itertools
import json
import os
from pathlib import Path

import requests
from dotenv import load_dotenv
load_dotenv()
BASE = "https://api.tmb.cat/v1/transit"
# L9 is split in two disconnected sections in the API: L9N and L9S
WANTED_LINES = {"L1", "L3", "L5", "L9N", "L9S"}
OUT = Path("data")


def auth():
    try:
        return {"app_id": os.environ["TMB_APP_ID"], "app_key": os.environ["TMB_APP_KEY"]}
    except KeyError:
        raise SystemExit("Set TMB_APP_ID and TMB_APP_KEY environment variables first.")


def get(path, params):
    r = requests.get(f"{BASE}{path}", params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def field(props, *candidates):
    """Return the first field present. Fails loudly so you see the real field names."""
    for c in candidates:
        if c in props:
            return props[c]
    raise KeyError(f"None of {candidates} in feature. Available fields: {sorted(props)}")


def main():
    params = auth()
    (OUT / "raw").mkdir(parents=True, exist_ok=True)

    # 1. All metro lines -> pick the ones we want
    lines = get("/linies/metro", params)
    (OUT / "raw" / "lines.json").write_text(json.dumps(lines, ensure_ascii=False, indent=2))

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
        (OUT / "raw" / f"stations_{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2)
        )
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
    # This is where your measured platform-to-platform walking times plug in.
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


if __name__ == "__main__":
    main()