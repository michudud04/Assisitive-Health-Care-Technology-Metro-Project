"""Simple browser interface: plain-language summary and the local HTTP API."""
import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from metro_router.ui import App, make_handler


@pytest.fixture(scope="module")
def app():
    return App()


def _id(app, name):
    return next(s["id"] for s in app.stations if s["name"] == name)


def test_route_summary(app):
    d = app.plan(_id(app, "Zona Universitària"), _id(app, "Hospital Clínic"), "walker_or_rollator")
    assert d["feasible"] and d["totals"]["steps_up"] == 0 and d["totals"]["steps_down"] == 0
    change = [s for s in d["steps"] if s["kind"] == "change"][0]
    assert "Sants Estació" in change["text"] and "take the lift" in change["detail"]
    assert any("Lift status is not checked" in n for n in d["notes"])


def test_no_route_reasons(app):
    d = app.plan(_id(app, "Plaça de Sants"), _id(app, "Hospital Clínic"), "walker_or_rollator")
    assert not d["feasible"]
    assert any("40 cm step between train and platform" in r for r in d["reasons"])
    assert not any("Sants Estació" in r for r in d["reasons"])   # a lift path exists there


def test_same_station_rejected(app):
    with pytest.raises(ValueError):
        app.plan(_id(app, "Espanya"), _id(app, "Espanya"), "no_limitation")


def test_http_api(app):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert b"Accessible metro route planner" in urllib.request.urlopen(base + "/").read()
        opts = json.loads(urllib.request.urlopen(base + "/api/options").read())
        assert len(opts["stations"]) == 95 and len(opts["profiles"]) == 3
        q = f"/api/route?from={_id(app, 'Catalunya')}&to={_id(app, 'Diagonal')}&profile=no_limitation&mode=street"
        d = json.loads(urllib.request.urlopen(base + q).read())
        assert d["feasible"] and d["steps"][0]["kind"] == "street"
    finally:
        httpd.shutdown()
        httpd.server_close()
