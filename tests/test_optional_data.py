"""Optional inputs that are absent from the repo: per-entrance accessibility (accessos) and the
GTFS feed. Tested on small synthetic files; the real TMB files have not been seen."""
import io
import json
import zipfile

import metro_router.network as network_mod
from metro_router.load import Config, load_stations


def test_accessos_files_change_street_access(tmp_path, monkeypatch):
    stations = load_stations()
    cat = next(s for s in stations if s.name == "Catalunya" and s.line == "L1")
    esp = next(s for s in stations if s.name == "Espanya" and s.line == "L3")
    (tmp_path / f"accessos_{cat.group_code}.json").write_text(json.dumps({"features": [
        {"properties": {"NOM_ACCES": "A", "NOM_TIPUS_ACCESSIBILITAT": "Accessible", "NUM_ASCENSORS": 2}},
        {"properties": {"NOM_ACCES": "B", "NOM_TIPUS_ACCESSIBILITAT": "No accessible", "NUM_ASCENSORS": 0}},
    ]}), encoding="utf-8")
    fon = next(s for s in stations if s.name == "Fontana" and s.line == "L3")
    (tmp_path / f"accessos_{fon.group_code}.json").write_text(json.dumps({"features": [
        {"properties": {"NOM_ACCES": "D", "NOM_TIPUS_ACCESSIBILITAT": "Accessible", "NUM_ASCENSORS": 0}},
    ]}), encoding="utf-8")
    (tmp_path / f"accessos_{esp.group_code}.json").write_text(json.dumps({"features": [
        {"properties": {"NOM_ACCES": "C", "NOM_TIPUS_ACCESSIBILITAT": "No accessible", "NUM_ASCENSORS": 0}},
    ]}), encoding="utf-8")
    monkeypatch.setattr(network_mod, "RAW", tmp_path)
    access, source = network_mod.build_access(stations, Config.load())
    assert source == "accessos"
    assert sorted(a.mode for a in access[cat.station_code]) == ["elevator", "stairs"]
    assert [a.mode for a in access[esp.station_code]] == ["stairs"]     # no accessible entrance
    assert [a.mode for a in access[fon.station_code]] == ["ramp"]       # accessible, no lift
    other = next(s for s in stations if s.name == "Fondo" and s.line == "L1")
    assert [a.mode for a in access[other.station_code]] == ["elevator"]  # no file: TMB flag


def _gtfs_zip(path, stations):
    a = next(s for s in stations if s.line == "L1" and s.order == 1)
    b = next(s for s in stations if s.line == "L1" and s.order == 2)
    files = {
        "routes.txt": "route_id,route_short_name,route_type\nR1,L1,1\nB9,V3,3\n",
        "trips.txt": "route_id,service_id,trip_id\nR1,S,T1\nR1,S,T2\nR1,S,T3\n",
        "stops.txt": f"stop_id,stop_name,stop_lat,stop_lon\nA,a,{a.lat},{a.lon}\nB,b,{b.lat + 0.0005},{b.lon}\n",
        "stop_times.txt": ("trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                           "T1,08:00:00,08:00:20,A,1\nT1,08:01:50,08:02:10,B,2\n"
                           "T2,09:00:00,09:00:20,A,1\nT2,09:02:00,09:02:20,B,2\n"
                           "T3,10:00:00,10:00:20,B,1\nT3,10:01:40,10:02:00,A,2\n"),
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return a, b


def test_gtfs_ride_seconds(tmp_path):
    stations = load_stations()
    a, b = _gtfs_zip(tmp_path / "gtfs.zip", stations)
    secs = network_mod.gtfs_ride_seconds(stations, tmp_path / "gtfs.zip")
    assert secs[(a.station_code, b.station_code)] == (90 + 100) / 2      # median of 90 s and 100 s
    assert secs[(b.station_code, a.station_code)] == 80
    assert network_mod.gtfs_ride_seconds(stations, tmp_path / "missing.zip") == {}
