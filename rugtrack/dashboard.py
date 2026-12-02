"""Interface locale : collecteur pump.fun, ruggers, backtest memecoins et Bitcoin.

Usage :  .venv/bin/python -m rugtrack.dashboard   puis ouvrir http://localhost:8765
"""
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from dataclasses import asdict, fields
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import analyze, backtest, btc, db, market, paper, survivors

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PID_FILE = DATA / "collector.pid"
LOG_FILE = DATA / "collector.log"
RESEARCH_PID = DATA / "research.pid"
RESEARCH_LOG = DATA / "research.log"
RESEARCH_REPORT = DATA / "research_report.json"
PAPER_PID = DATA / "paper.pid"
PAPER_LOG = DATA / "paper.log"
STATIC = Path(__file__).resolve().parent / "static"
PORT = int(os.environ.get("PORT", 8765))

_btc_cache = {"t": 0, "data": None}
_market_cache = {"t": 0, "data": None}


def pid_alive(pid_file):
    try:
        pid = int(pid_file.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None
    try:  # processus lancé par l'interface : on le récupère s'il est terminé (pas de zombie)
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return None
    except ChildProcessError:
        pass  # pas un enfant de l'interface (lancé ailleurs)
    try:
        os.kill(pid, 0)
        return pid
    except (ProcessLookupError, PermissionError):
        return None


def collector_pid():
    return pid_alive(PID_FILE)


def start_process(module, pid_file, log_file, args=()):
    pid = pid_alive(pid_file)
    if pid:
        return {"ok": True, "pid": pid, "msg": "déjà en marche"}
    DATA.mkdir(exist_ok=True)
    log = open(log_file, "a")
    p = subprocess.Popen([sys.executable, "-m", module, *args], cwd=ROOT,
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    pid_file.write_text(str(p.pid))
    return {"ok": True, "pid": p.pid}


def stop_process(pid_file, sig=signal.SIGINT):
    pid = pid_alive(pid_file)
    if pid:
        os.kill(pid, sig)
    return {"ok": True, "stopped": pid}


def tail(path, n=12):
    try:
        return path.read_text(errors="replace").splitlines()[-n:]
    except FileNotFoundError:
        return []


def api_status():
    con = db.connect()
    now = time.time()
    q = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    return {
        "collector_pid": collector_pid(),
        "api_key": bool(os.environ.get("PUMPPORTAL_API_KEY")),
        "tokens": q("SELECT COUNT(*) FROM tokens"),
        "trades": q("SELECT COUNT(*) FROM trades WHERE side!='create'"),
        "creators": q("SELECT COUNT(DISTINCT creator) FROM tokens"),
        "tokens_1h": q("SELECT COUNT(*) FROM tokens WHERE created_ts > ?", now - 3600),
        "tokens_10m": q("SELECT COUNT(*) FROM tokens WHERE created_ts > ?", now - 600),
        "first_ts": q("SELECT MIN(created_ts) FROM tokens"),
        "last_ts": q("SELECT MAX(created_ts) FROM tokens"),
        "log": tail(LOG_FILE),
    }


def api_tokens():
    con = db.connect()
    rows = con.execute("""
        SELECT t.mint, t.creator, t.name, t.symbol, t.created_ts, t.initial_buy_sol, t.initial_mcap_sol,
               (SELECT COUNT(*) FROM tokens t2 WHERE t2.creator = t.creator) AS creator_launches
        FROM tokens t ORDER BY t.created_ts DESC LIMIT 40""").fetchall()
    return [dict(r) for r in rows]


def api_creators():
    con = db.connect()
    rec = con.execute("""
        SELECT creator, COUNT(*) n, MIN(created_ts) first, MAX(created_ts) last,
               AVG(initial_buy_sol) avg_buy
        FROM tokens GROUP BY creator HAVING n >= 2 ORDER BY n DESC, last DESC LIMIT 50""").fetchall()
    out = {"serial": [dict(r) for r in rec], "ruggers": []}
    if con.execute("SELECT COUNT(*) FROM trades WHERE side!='create'").fetchone()[0]:
        labels = analyze.label_all(con)
        out["rugs"] = sum(l["rug"] for l in labels)
        out["labeled"] = len(labels)
        for c, p in analyze.profiles(labels).items():
            if p["rugs"] >= 1:
                out["ruggers"].append({"creator": c, **p})
        out["ruggers"].sort(key=lambda p: (-p["rugs"], p["ttd_cv"] if p["ttd_cv"] is not None else 9))
        out["ruggers"] = out["ruggers"][:50]
    return out


def parse_cfg(cls, qs):
    kw = {}
    for f in fields(cls):
        if f.name in qs:
            v = qs[f.name][0]
            default = getattr(cls, f.name)
            kw[f.name] = v.lower() in ("1", "true", "on") if isinstance(default, bool) else type(default)(v)
    return cls(**kw)


def api_backtest(qs):
    cfg = parse_cfg(backtest.StratCfg, qs)
    res = backtest.run(db.connect(), cfg)
    return {"config": asdict(cfg), "summary": backtest.summarize(res, cfg), "trades": res[-100:]}


def api_survivors(qs):
    cfg = parse_cfg(survivors.SurvCfg, qs)
    res, rejects = survivors.run(db.connect(), cfg)
    return {"config": asdict(cfg), "summary": survivors.summarize(res, rejects, cfg),
            "trades": res["trades"][-100:], "curve": res["curve"]}


def api_btc():
    if time.time() - _btc_cache["t"] > 300 or _btc_cache["data"] is None:
        _btc_cache["data"] = btc.report()
        _btc_cache["t"] = time.time()
    return _btc_cache["data"]


def api_market():
    if time.time() - _market_cache["t"] > 60 or _market_cache["data"] is None:
        _market_cache["data"] = market.fetch()
        _market_cache["t"] = time.time()
    return _market_cache["data"]


def start_collector():
    return start_process("rugtrack.collector", PID_FILE, LOG_FILE)


def stop_collector():
    return stop_process(PID_FILE)


def paper_files(strategy):
    if strategy not in paper.STRATEGIES:
        raise ValueError(f"stratégie inconnue : {strategy}")
    if strategy == "momentum":  # noms historiques de la première simulation
        return PAPER_PID, PAPER_LOG, paper.state_path(strategy)
    return DATA / f"paper_{strategy}.pid", DATA / f"paper_{strategy}.log", paper.state_path(strategy)


def strategy_of(qs):
    return (qs.get("strategy") or ["momentum"])[0]


def api_paper(qs):
    strategy = strategy_of(qs)
    pid_file, log_file, state_file = paper_files(strategy)
    pid = pid_alive(pid_file)
    base = {"strategy": strategy, "label": paper.LABELS[strategy], "running": bool(pid), "pid": pid,
            "log": tail(log_file)}
    if not state_file.exists():
        return {**base, "summary": None, "config": asdict(paper.STRATEGIES[strategy])}
    state = paper.load(state_file)
    step = max(1, len(state["equity"]) // 300)
    curve = state["equity"][::step] + ([state["equity"][-1]] if state["equity"] else [])
    return {**base, "summary": paper.summary(state), "config": state["config"],
            "positions": [{"address": a, **p} for a, p in state["positions"].items()],
            "closed": state["closed"][-50:][::-1], "curve": curve, "started": state["started"],
            "ai_log": state.get("ai_log", [])[-15:][::-1], "ai_cost_usd": state.get("ai_cost_usd")}


def api_paper_compare(qs):
    out = []
    for strategy in paper.STRATEGIES:
        _, _, state_file = paper_files(strategy)
        pid = pid_alive(paper_files(strategy)[0])
        s = paper.summary(paper.load(state_file)) if state_file.exists() else None
        out.append({"strategy": strategy, "label": paper.LABELS[strategy], "running": bool(pid), "summary": s})
    return out


def api_research(qs):
    pid = pid_alive(RESEARCH_PID)
    report = json.loads(RESEARCH_REPORT.read_text()) if RESEARCH_REPORT.exists() else None
    if report:
        report["all"] = report["all"][:25]
    return {"running": bool(pid), "pid": pid, "log": tail(RESEARCH_LOG), "report": report}


def start_research(qs):
    return start_process("rugtrack.research", RESEARCH_PID, RESEARCH_LOG, ["--loop"])


def stop_research(qs):
    return stop_process(RESEARCH_PID, signal.SIGTERM)


def start_paper(qs):
    strategy = strategy_of(qs)
    pid_file, log_file, _ = paper_files(strategy)
    return start_process("rugtrack.paper", pid_file, log_file, ["--strategy", strategy])


def stop_paper(qs):
    return stop_process(paper_files(strategy_of(qs))[0], signal.SIGTERM)


def reset_paper(qs):
    stop_paper(qs)
    time.sleep(0.5)
    state_file = paper_files(strategy_of(qs))[2]
    if state_file.exists():
        state_file.unlink()
    return {"ok": True}


ROUTES = {
    "/api/status": lambda qs: api_status(),
    "/api/tokens": lambda qs: api_tokens(),
    "/api/creators": lambda qs: api_creators(),
    "/api/backtest": api_backtest,
    "/api/survivors": api_survivors,
    "/api/btc": lambda qs: api_btc(),
    "/api/market": lambda qs: api_market(),
    "/api/paper": api_paper,
    "/api/paper/compare": api_paper_compare,
    "/api/research": api_research,
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html")
        fn = ROUTES.get(u.path)
        if not fn:
            return self._send(404, {"error": "introuvable"})
        try:
            self._send(200, fn(parse_qs(u.query)))
        except Exception as e:
            traceback.print_exc()
            self._send(500, {"error": str(e)})

    def do_POST(self):
        # Les actions ne sont acceptées que depuis l'interface elle-même (pas depuis un autre site)
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("localhost", "127.0.0.1"):
            return self._send(403, {"error": "origine refusée"})
        actions = {"/api/collector/start": lambda qs: start_collector(),
                   "/api/collector/stop": lambda qs: stop_collector(),
                   "/api/paper/start": start_paper, "/api/paper/stop": stop_paper,
                   "/api/paper/reset": reset_paper,
                   "/api/research/start": start_research, "/api/research/stop": stop_research}
        u = urlparse(self.path)
        fn = actions.get(u.path)
        if not fn:
            return self._send(404, {"error": "introuvable"})
        try:
            self._send(200, fn(parse_qs(u.query)))
        except ValueError as e:
            self._send(400, {"error": str(e)})


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Interface : http://localhost:{PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
