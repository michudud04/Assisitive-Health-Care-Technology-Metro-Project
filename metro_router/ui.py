"""Simple local web interface: python -m metro_router ui

Opens a page in the browser with three choices (start station, destination, profile) and shows
only what the traveller needs: the route, steps up and down, metres, lifts, and short warnings.
Runs on this computer only (http://127.0.0.1), uses no internet and only the standard library.
"""
from __future__ import annotations

import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .explain import describe_no_route, describe_route
from .load import Config
from .network import build_network
from .profiles import load_profiles
from .search import Planner

PROFILE_LABELS = {
    "no_limitation": "No limitation",
    "crutches_or_cast": "Crutches or cast (short walking range, at most 100 m per change)",
    "walker_or_rollator": "Walker or rollator (no steps, no escalators)",
}


# ------------------------------------------------------------------ plain-language summary

def _step_words(e: dict) -> str:
    m = f" {e['metres']:g} m" if e["metres"] else ""
    mode = e["mode"]
    if mode == "walk":
        return f"walk{m}" if m else ""
    if mode == "elevator":
        return "take the lift" + (f" (+{e['metres']:g} m)" if e["metres"] else "")
    if mode == "ramp":
        return "ramp" + (f" ({e['metres']:g} m)" if e["metres"] else "")
    if mode == "escalator":
        return f"escalator {e['walker']}" if e["walker"] in ("up", "down") else "escalator"
    if mode == "incline":
        return "slope (gradient not measured)"
    if mode == "exit":
        return "go through the exit door" + (" (push door)" if "push_door" in e["barriers"] else "")
    if mode == "stairs":
        n = "stairs of unknown size" if e["steps"] is None else f"{e['steps']} steps"
        d = f" {e['walker']}" if e["walker"] in ("up", "down") else " (direction unknown)"
        return n + (d if e["steps"] is not None else "") + m
    return mode


def _gap_note(g: dict, where: str) -> str | None:
    if g["gap_cm"] is None:
        return f"Step between train and platform at {where} is unknown (TMB lists it as not accessible)."
    if g["gap_cm"] > 0:
        return f"About {g['gap_cm']:g} cm step between train and platform at {where}."
    return None


def simplify(d: dict) -> dict:
    """Keep only what a traveller needs from describe_route / describe_no_route."""
    out = {"from": d["from"], "to": d["to"], "profile": d["profile"],
           "profile_label": PROFILE_LABELS.get(d["profile"], d["profile"]), "feasible": d["feasible"]}
    if not d["feasible"]:
        reasons = []
        for alt in d.get("cheapest_no_limitation_routes", []):
            passable = {b["where"] for b in alt["breaks"] if b["element"] == "note"}
            for b in alt["breaks"]:
                if b["element"] == "note" or b["where"] in passable:
                    continue                          # an allowed path exists through this change
                where = b["where"].split(" (")[0].replace("transfer ", "change ")
                if "at " in b["where"] and b["where"].startswith("transfer"):
                    where = "Change at " + b["where"].rsplit(" at ", 1)[1].rstrip(")")
                r = b["reason"].split(";")[0]
                if "train-platform step" in r:
                    if "(1 step)" in r:
                        continue                      # same step as the height message
                    m = re.search(r"≈([\d.]+) cm", r)
                    r = (f"about {m.group(1)} cm step between train and platform" if m
                         else "step between train and platform of unknown height")
                r = r.replace("escalator up not allowed by the profile", "escalator up (profile avoids escalators)")
                r = r.replace("escalator down not allowed by the profile", "escalator down (profile avoids escalators)")
                r = re.sub(r"stairs \((\d+) steps\) going (up|down)", r"\1 steps \2", r)
                item = f"{where}: {r}"
                if item not in reasons:
                    reasons.append(item)
        out["reasons"] = reasons[:6]
        return out

    steps, notes = [], []

    def note(s):
        if s and s not in notes:
            notes.append(s)

    for l in d["legs"]:
        t = l["type"]
        if t == "entry":
            e = l["element"]
            steps.append({"kind": "street", "text": f"Enter {l['station']} from the street: {_step_words(e) or 'walk'}"})
            if e["mode"] == "stairs":
                note(f"Street entrance at {l['station']}: stairs of unknown size (TMB lists no step-free entrance).")
        elif t == "board":
            steps.append({"kind": "board", "text": f"Board {l['line']} at {l['station']} towards {l['towards']}"})
            note(_gap_note(l["gap"], l["station"]))
        elif t == "ride":
            steps.append({"kind": "ride", "line": l["line"],
                          "text": f"Ride {l['line']} {l['stops']} stop{'s' if l['stops'] != 1 else ''} to {l['to']} ({l['minutes']:g} min)"})
        elif t == "transfer":
            path = [w for w in (_step_words(e) for e in l["elements"]) if w]
            steps.append({"kind": "change",
                          "text": f"Change at {l['station']} to {l['to']['line']} towards {l['to']['towards']}",
                          "detail": ", then ".join(path),
                          "figures": f"{l['steps_up']} steps up · {l['steps_down']} steps down · {l['metres']:g} m walk"})
            note(_gap_note(l["alight_gap"], l["station"]))
            note(_gap_note(l["board_gap"], l["station"]))
            if l["provenance"] == "derived_reverse":
                note(f"The change at {l['station']} was walked in the other direction only.")
            elif l["provenance"].startswith("imputed"):
                note(f"The change at {l['station']} was not walked by us: it is estimated from TMB data.")
            if l["outdoor_m"]:
                note(f"The change at {l['station']} leaves the station: {l['outdoor_m']:g} m outdoors.")
            if "push_door" in l["barriers"]:
                note(f"Heavy push door at {l['station']}.")
            if any("estimated" in w for e in l["elements"] for w in e["warnings"]):
                note(f"Some values at {l['station']} are estimated, not measured.")
        elif t == "alight":
            steps.append({"kind": "alight", "text": f"Get off at {l['station']}"})
            note(_gap_note(l["gap"], l["station"]))
        elif t == "exit":
            e = l["element"]
            steps.append({"kind": "street", "text": f"Exit to the street: {_step_words(e) or 'walk'}"})
            if e["mode"] == "stairs":
                note(f"Street exit at {l['station']}: stairs of unknown size (TMB lists no step-free entrance).")
    tot = d["totals"]
    if tot["lifts"]:
        note("Lift status is not checked: a lift may be out of service.")
    out.update(steps=steps, notes=notes, totals={
        "steps_up": tot["steps_up"], "steps_down": tot["steps_down"], "unknown_flights": len(tot["unknown_flights"]),
        "walk_m": tot["walk_m"], "lifts": tot["lifts"], "escalators": tot["escalators"],
        "transfers": tot["transfers"], "minutes": tot["ride_minutes"]})
    return out


# ------------------------------------------------------------------ app

class App:
    def __init__(self, cfg: Config | None = None):
        self.cfg = cfg or Config.load()
        self.net = build_network(self.cfg)
        self.profiles = load_profiles()
        self._planners = {}
        self._lock = threading.Lock()
        lines = {}
        for s in self.net.stations.values():
            lines.setdefault(s.group_code, set()).add(s.line)
        self.stations = sorted(({"id": g, "name": n, "lines": sorted(lines[g])}
                                for g, n in self.net.group_names.items()), key=lambda x: x["name"])

    def plan(self, origin: int, dest: int, profile: str, mode: str = "platform") -> dict:
        if profile not in self.profiles.profiles:
            raise ValueError(f"unknown profile {profile}")
        if origin == dest:
            raise ValueError("Start and destination are the same station.")
        with self._lock:
            key = (profile, mode)
            if key not in self._planners:
                self._planners[key] = Planner(self.net, self.profiles[profile], mode)
            r = self._planners[key].route(origin, dest)
            d = (describe_route(self.net, r, self.profiles, self.net.policy) if r is not None else
                 describe_no_route(self.net, origin, dest, self.profiles, profile, mode, self.net.policy))
        return simplify(d)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/":
                return self._send(200, PAGE, "text/html")
            if u.path == "/api/options":
                return self._send(200, json.dumps({
                    "stations": app.stations,
                    "profiles": [{"id": k, "label": PROFILE_LABELS.get(k, k)} for k in app.profiles.profiles]},
                    ensure_ascii=False), "application/json")
            if u.path == "/api/route":
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                try:
                    res = app.plan(int(q["from"]), int(q["to"]), q["profile"], q.get("mode", "platform"))
                    return self._send(200, json.dumps(res, ensure_ascii=False), "application/json")
                except (KeyError, ValueError) as e:
                    return self._send(400, json.dumps({"error": str(e)}), "application/json")
            self._send(404, "not found", "text/plain")

        def log_message(self, *args):
            pass
    return Handler


def serve(port: int = 8765, open_browser: bool = True) -> None:
    print("Loading the metro network…")
    app = App()
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), make_handler(app))
            break
        except OSError:
            continue
    else:
        raise SystemExit("No free port found")
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Route planner running at {url}  (press Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


# ------------------------------------------------------------------ page

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Accessible metro route planner</title>
<style>
:root{--bg:#f4f2ee;--ink:#161616;--soft:#5d5a55;--panel:#fff;--rule:#d9d5ce;--accent:#c8371e;--ok:#1f6f45;
--L1:#ce1126;--L3:#1eb53a;--L5:#005a97;--L9N:#f68b1f;--L9S:#f68b1f}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,"Segoe UI",Arial,sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 18px 48px}
h1{font-size:30px;line-height:1.1;margin:0 0 6px;letter-spacing:-.01em}
.sub{color:var(--soft);margin:0 0 22px}
form{background:var(--panel);border:1px solid var(--rule);padding:18px;display:grid;grid-template-columns:1fr auto 1fr;gap:12px 10px;align-items:end}
label{display:block;font-size:14px;font-weight:600;margin-bottom:4px}
select{width:100%;font-size:16px;padding:9px 8px;border:1px solid #b9b4ab;border-radius:4px;background:#fff}
.swap{height:42px;width:42px;border:1px solid #b9b4ab;background:#fff;border-radius:4px;font-size:18px;cursor:pointer}
.row2{grid-column:1/-1;display:flex;gap:16px;align-items:end;flex-wrap:wrap}
.row2 .grow{flex:1;min-width:240px}
.check{display:flex;gap:8px;align-items:center;font-size:15px;padding-bottom:10px}
button.go{background:var(--ink);color:#fff;border:0;border-radius:4px;font-size:16px;font-weight:600;padding:11px 22px;cursor:pointer}
#out{margin-top:22px}
.card{background:var(--panel);border:1px solid var(--rule);padding:18px 20px}
.title{font-size:20px;font-weight:700;margin:0 0 2px}
.prof{color:var(--soft);font-size:14px;margin:0 0 14px}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:1px;background:var(--rule);border:1px solid var(--rule);margin-bottom:16px}
.figs div{background:#fbfaf8;padding:10px 12px}
.figs b{display:block;font-size:24px;line-height:1.1}
.figs span{font-size:13px;color:var(--soft)}
ol{list-style:none;margin:0;padding:0}
ol li{display:grid;grid-template-columns:44px 1fr;gap:10px;padding:10px 0;border-top:1px solid var(--rule)}
.badge{display:inline-block;min-width:40px;text-align:center;font-size:13px;font-weight:700;color:#fff;border-radius:3px;padding:3px 4px;background:#777;height:fit-content}
.det{color:var(--soft);font-size:14px;margin-top:2px}
.fig2{font-size:14px;font-weight:600;margin-top:2px}
.notes{margin-top:14px;padding:12px 14px;background:#fff6e9;border-left:4px solid #d08a1c}
.notes h3,.bad h3{margin:0 0 6px;font-size:15px}
.notes ul,.bad ul{margin:0;padding-left:18px;font-size:15px}
.bad{border-left:4px solid var(--accent);background:#fff1ee;padding:16px 18px}
.bad .title{color:var(--accent)}
.err{color:var(--accent)}
@media(max-width:620px){form{grid-template-columns:1fr}.swap{width:100%}}
</style></head><body><main>
<h1>Accessible metro route planner</h1>
<p class="sub">Barcelona metro L1, L3, L5, L9. Choose where you start, where you go and what you can manage.</p>
<form id="f">
  <div><label for="from">Start station</label><select id="from"></select></div>
  <button type="button" class="swap" id="swap" title="Swap start and destination" aria-label="Swap">⇄</button>
  <div><label for="to">Destination</label><select id="to"></select></div>
  <div class="row2">
    <div class="grow"><label for="profile">Profile</label><select id="profile"></select></div>
    <label class="check"><input type="checkbox" id="street"> Start and end at street level</label>
    <button class="go" type="submit">Find route</button>
  </div>
</form>
<div id="out"></div>
</main>
<script>
const $=id=>document.getElementById(id);
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e};
const lineColor=l=>getComputedStyle(document.documentElement).getPropertyValue('--'+l)||'#777';
fetch('/api/options').then(r=>r.json()).then(o=>{
  for(const id of ['from','to'])for(const s of o.stations){const opt=el('option',null,s.name+'  ('+s.lines.join(', ')+')');opt.value=s.id;$(id).appendChild(opt)}
  for(const p of o.profiles){const opt=el('option',null,p.label);opt.value=p.id;$('profile').appendChild(opt)}
  const pick=(id,name)=>{const s=o.stations.find(x=>x.name===name);if(s)$(id).value=s.id};
  pick('from','Zona Universitària');pick('to','Hospital Clínic');$('profile').value='walker_or_rollator';
});
$('swap').onclick=()=>{const a=$('from').value;$('from').value=$('to').value;$('to').value=a};
$('f').onsubmit=e=>{e.preventDefault();
  const q=new URLSearchParams({from:$('from').value,to:$('to').value,profile:$('profile').value,mode:$('street').checked?'street':'platform'});
  $('out').textContent='Searching…';
  fetch('/api/route?'+q).then(r=>r.json()).then(show).catch(()=>{$('out').textContent='Something went wrong.'})};
function show(d){
  const out=$('out');out.innerHTML='';
  if(d.error){out.appendChild(el('p','err',d.error));return}
  if(!d.feasible){
    const c=el('div','bad');
    c.appendChild(el('p','title','No route possible for this profile'));
    c.appendChild(el('p','prof',d.from+' → '+d.to+' · '+d.profile_label));
    c.appendChild(el('h3',null,'What blocks the usual routes'));
    const ul=el('ul');for(const r of d.reasons)ul.appendChild(el('li',null,r));c.appendChild(ul);
    out.appendChild(c);return}
  const c=el('div','card');
  c.appendChild(el('p','title',d.from+' → '+d.to));
  c.appendChild(el('p','prof',d.profile_label));
  const t=d.totals,figs=el('div','figs');
  const add=(v,l)=>{const x=el('div');x.appendChild(el('b',null,v));x.appendChild(el('span',null,l));figs.appendChild(x)};
  add(t.steps_up,'steps up');add(t.steps_down,'steps down');add(t.walk_m+' m','walking');add(t.lifts,'lifts');
  add(t.escalators,'escalators');add(t.transfers,'changes');add(t.minutes+' min','on the train');
  if(t.unknown_flights)add(t.unknown_flights,'stairs of unknown size');
  c.appendChild(figs);
  const ol=el('ol');
  for(const s of d.steps){
    const li=el('li'),b=el('span','badge',s.kind==='ride'?s.line:({board:'IN',alight:'OUT',change:'⇄',street:'⇅'})[s.kind]||'');
    if(s.kind==='ride')b.style.background=lineColor(s.line);
    if(s.kind==='change')b.style.background='#444';
    li.appendChild(b);const body=el('div');body.appendChild(el('div',null,s.text));
    if(s.figures)body.appendChild(el('div','fig2',s.figures));
    if(s.detail)body.appendChild(el('div','det',s.detail));
    li.appendChild(body);ol.appendChild(li)}
  c.appendChild(ol);
  if(d.notes.length){const n=el('div','notes');n.appendChild(el('h3',null,'Good to know'));const ul=el('ul');
    for(const x of d.notes)ul.appendChild(el('li',null,x));n.appendChild(ul);c.appendChild(n)}
  out.appendChild(c)}
</script></body></html>
"""
