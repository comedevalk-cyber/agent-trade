"""Simulation en argent fictif (paper trading) sur les memecoins Solana du relevé DexScreener.

Aucune transaction réelle : on applique des règles précises aux prix en direct, frais compris,
et on suit le capital fictif. Inspiré du format « 100 € fictifs » de @claude.crypto, mais avec
des règles explicites plutôt qu'une IA qui « juge en direct ».

Règles par défaut (modifiables dans PaperCfg) :
  Entrée, sur un token du relevé :
    - il a un pool (il a quitté la bonding curve), avec au moins 10 k$ de liquidité, soit >= 10 % du mcap ;
    - il a entre 1 h et 72 h : il a survécu à la fenêtre où la plupart des rugs ont lieu ;
    - il monte sur la dernière heure ;
    - aucun signal « mort » ni « volume suspect » ;
    - jamais deux fois le même token dans les 24 h.
  Taille : 10 % du capital courant, 10 positions maximum.
  Sortie au premier signal : objectif x2, stop -30 %, stop suiveur (-25 % depuis le pic une fois
  x1,5 atteint), token signalé « mort », ou 24 h de détention.
  Coûts : 0,3 % de frais PumpSwap + 1 % de slippage, à l'achat comme à la vente.

Stratégie « volume » (inspirée de VOLUME_CLIMAX, cf. parasol.so) : même sécurité, mais l'entrée se fait
quand le volume des 5 dernières minutes vaut au moins 3 fois la moyenne par 5 min de la dernière heure,
avec au moins 5 k$ échangés en 5 min et un prix en hausse sur 5 min ; token d'au moins 30 min ;
stop -15 %, stop suiveur -20 % une fois x1,2 atteint, objectif x2, 6 h maximum.

Stratégie « suiveur » : exactement les entrées de « momentum », mais un stop suiveur activé dès x1,2
avec un recul de 15 % (au lieu de x1,5 et 25 %), et 20 positions de 5 % (au lieu de 10 de 10 %).

Usage :  .venv/bin/python -m rugtrack.paper [--strategy momentum|volume|suiveur|antirug|antirug30|ia] [--interval 15]   (Ctrl+C pour arrêter)
         .venv/bin/python -m rugtrack.paper --once               (un seul passage)
"""
import argparse
import json
import logging
import os
import signal
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import market

DATA = Path(__file__).resolve().parent.parent / "data"
STATE = DATA / "paper.json"
log = logging.getLogger("paper")


@dataclass
class PaperCfg:
    capital: float = 100.0
    position_frac: float = 0.10
    max_positions: int = 10
    min_liq: float = 10_000.0
    min_liq_ratio: float = 0.10
    min_age_h: float = 1.0
    max_age_h: float = 72.0
    min_chg1h: float = 0.0
    tp: float = 2.0
    stop: float = 0.30
    trail_arm: float = 1.5
    trail_drop: float = 0.25
    max_hold_h: float = 24.0
    cooldown_h: float = 24.0
    fee: float = 0.003
    slippage: float = 0.01
    entry: str = "momentum"        # momentum | volume
    spike_ratio: float = 3.0       # volume 5 min >= spike_ratio x moyenne par 5 min de la dernière heure
    min_vol5m: float = 5_000.0
    min_chg5m: float = 0.0
    min_age_min: float = 10.0       # anti-rug : âge minimal depuis la création (minutes)
    min_bond_min: float = 10.0      # anti-rug : temps minimal entre création et graduation (minutes)
    min_vol24: float = 50_000.0     # anti-rug : volume minimal sur 24 h ($)
    min_fee_per_50k: float = 0.0    # anti-rug : SOL de frais payés pour 50 k$ de volume (0 = critère inactif)
    ai_interval_s: float = 300.0    # IA : une décision de Claude toutes les 5 minutes


STRATEGIES = {
    "momentum": PaperCfg(),
    "volume": PaperCfg(entry="volume", min_age_h=0.5, stop=0.15, trail_arm=1.2, trail_drop=0.20, max_hold_h=6.0),
    # Mêmes entrées que « momentum », mais stop suiveur activé dès x1,2 (recul de 15 %)
    # et 20 positions de 5 % au lieu de 10 positions de 10 %
    "suiveur": PaperCfg(trail_arm=1.2, trail_drop=0.15, max_positions=20, position_frac=0.05),
}
# Critères proposés pour éviter les rugs : token d'au moins 10 min, graduation après au moins 10 min,
# au moins 50 k$ de volume, au moins 1 SOL de frais payés pour 50 k$ de volume (lus sur la blockchain,
# cf. fees.py ; clé Helius conseillée) ; sorties de « suiveur » ; 10 positions de 10 % du capital.
STRATEGIES["antirug"] = PaperCfg(entry="antirug", min_age_h=0.0, trail_arm=1.2, trail_drop=0.15,
                                 max_positions=10, position_frac=0.10, min_fee_per_50k=1.0)
# Variante : graduation après au moins 30 min au lieu de 10 (le backtest historique, cf. antirug_backtest.py,
# la donne meilleure sur les deux moitiés de la période ; à confirmer ici), le reste identique.
STRATEGIES["antirug30"] = replace(STRATEGIES["antirug"], min_bond_min=30.0)
# Trader IA : Claude choisit achats et ventes parmi les candidats (cf. ai_trader.py). Le code garde le stop
# de sécurité à -30 % et la sortie des tokens morts ; pas d'objectif ni de stop suiveur imposés.
STRATEGIES["ia"] = PaperCfg(entry="ai", min_age_h=0.0, tp=1e9, trail_arm=1e9, max_positions=10,
                            position_frac=0.05, ai_interval_s=300.0)
LABELS = {"ia": "IA (Claude)", "momentum": "Hausse sur 1 h", "volume": "Pic de volume", "suiveur": "Hausse 1 h + suiveur x1,2 (20 pos.)",
          "antirug": "Anti-rug (10 min, 50 k$)", "antirug30": "Anti-rug (30 min, 50 k$)"}


def state_path(strategy: str) -> Path:
    return STATE if strategy == "momentum" else DATA / f"paper_{strategy}.json"


def spike(r: dict) -> float:
    """Volume des 5 dernières minutes rapporté à la moyenne par 5 min de la dernière heure."""
    v5, v1h = r.get("vol5m") or 0, r.get("vol1h") or 0
    return v5 / (v1h / 12) if v1h > 0 else 0.0


def new_state(cfg: PaperCfg, now: float) -> dict:
    return {"started": now, "config": asdict(cfg), "cash": cfg.capital, "positions": {},
            "closed": [], "last_exit": {}, "equity": [[now, cfg.capital]], "ticks": 0}


def ai_candidate(r: dict, cfg: PaperCfg) -> bool:
    """Garde-fous de base pour les tokens proposés à l'IA : prix connu, pool liquide, pas « mort »."""
    liq, mcap, age = r.get("liq"), r.get("mcap"), r.get("age_h")
    return (r.get("price") is not None and bool(liq) and bool(mcap) and age is not None
            and "mort" not in r.get("flags", []) and liq >= cfg.min_liq and liq / mcap >= cfg.min_liq_ratio
            and age <= cfg.max_age_h)


def eligible(r: dict, cfg: PaperCfg) -> bool:
    if cfg.entry == "ai":
        return bool(r.get("ai_buy")) and ai_candidate(r, cfg)
    liq, mcap, age = r.get("liq"), r.get("mcap"), r.get("age_h")
    if r.get("price") is None or not liq or not mcap or age is None or "mort" in r["flags"]:
        return False
    if not (liq >= cfg.min_liq and liq / mcap >= cfg.min_liq_ratio and cfg.min_age_h <= age <= cfg.max_age_h):
        return False
    if cfg.entry == "antirug":
        created, migrated, now = r.get("created_ts"), r.get("migrated_ts"), r.get("now")
        if created is None or migrated is None or now is None:
            return False          # token inconnu du collecteur : impossible de vérifier âge et graduation
        if not (now - created >= cfg.min_age_min * 60 and migrated - created >= cfg.min_bond_min * 60
                and (r.get("vol24") or 0) >= cfg.min_vol24):
            return False
        if cfg.min_fee_per_50k > 0:
            ratio = r.get("fee_per_50k")
            return ratio is not None and ratio >= cfg.min_fee_per_50k
        return True
    if cfg.entry == "volume":
        return ((r.get("vol5m") or 0) >= cfg.min_vol5m and spike(r) >= cfg.spike_ratio
                and (r.get("chg5m") or 0) > cfg.min_chg5m)
    chg = r.get("chg1h")
    return chg is not None and chg > cfg.min_chg1h and "volume suspect" not in r["flags"]


def rank_key(r: dict, cfg: PaperCfg) -> float:
    if cfg.entry == "ai":
        return r.get("ai_size") or 0
    if cfg.entry == "volume":
        return spike(r)
    if cfg.entry == "antirug":
        return r.get("vol24") or 0
    return r["chg1h"]


def equity(state: dict) -> float:
    return state["cash"] + sum(p["qty"] * p["last_price"] for p in state["positions"].values())


def step(state: dict, rows: dict[str, dict], now: float, cfg: PaperCfg) -> list[str]:
    """Un passage : gère les sorties puis les entrées. Modifie state, renvoie les événements."""
    events, cost = [], cfg.fee + cfg.slippage
    # 1. Sorties
    for addr, pos in list(state["positions"].items()):
        r = rows.get(addr)
        if r and r.get("price"):
            pos["last_price"] = r["price"]
            pos["peak"] = max(pos["peak"], r["price"])
        price, entry = pos["last_price"], pos["entry_price"]
        reason = None
        if r and "mort" in r.get("flags", []):
            reason = "token mort"
        elif r and r.get("ai_sell"):
            reason = "décision IA"
        elif price >= cfg.tp * entry:
            reason = "objectif"
        elif price <= (1 - cfg.stop) * entry:
            reason = "stop"
        elif pos["peak"] >= cfg.trail_arm * entry and price <= (1 - cfg.trail_drop) * pos["peak"]:
            reason = "stop suiveur"
        elif now - pos["entry_ts"] >= cfg.max_hold_h * 3600:
            reason = "durée max"
        if reason:
            proceeds = pos["qty"] * price * (1 - cost)
            state["cash"] += proceeds
            pnl = proceeds - pos["size"]
            state["closed"].append({**pos, "address": addr, "exit_price": price, "exit_ts": now,
                                    "reason": reason, "pnl": pnl, "ret": pnl / pos["size"]})
            state["last_exit"][addr] = now
            del state["positions"][addr]
            events.append(f"VENTE {pos['symbol']} ({reason}) {pnl:+.2f} €")
    # 2. Entrées, les signaux les plus forts d'abord (hausse sur 1 h, ou pic de volume)
    cands = sorted((r for a, r in rows.items() if a not in state["positions"] and eligible(r, cfg)
                    and now - state["last_exit"].get(a, -1e18) >= cfg.cooldown_h * 3600),
                   key=lambda r: -rank_key(r, cfg))
    for r in cands:
        if len(state["positions"]) >= cfg.max_positions:
            break
        frac = r.get("ai_size") or cfg.position_frac
        size = min(frac * equity(state), state["cash"])
        if size < 0.5 * frac * equity(state) or size <= 0:
            break
        state["cash"] -= size
        state["positions"][r["address"]] = {
            "symbol": r["symbol"], "url": r.get("url"), "entry_ts": now, "entry_price": r["price"],
            "size": size, "qty": size * (1 - cost) / r["price"], "peak": r["price"], "last_price": r["price"],
            "entry_liq": r["liq"], "entry_age_h": r["age_h"], "entry_chg1h": r.get("chg1h"),
            "entry_spike": spike(r),
        }
        signal_txt = ("décision IA" if cfg.entry == "ai" else f"volume 5 min x{spike(r):.1f}" if cfg.entry == "volume"
                      else f"graduation en {(r['migrated_ts'] - r['created_ts']) / 60:.0f} min, volume {r['vol24']:,.0f} $, "
                           f"frais {r.get('fee_per_50k') or 0:.2f} SOL / 50 k$"
                      if cfg.entry == "antirug" else f"1 h {r['chg1h']:+.0f} %")
        events.append(f"ACHAT {r['symbol']} {size:.2f} € (liq {r['liq']:,.0f} $, {signal_txt})")
    state["equity"].append([now, round(equity(state), 4)])
    state["ticks"] += 1
    return events


def summary(state: dict) -> dict:
    closed = state["closed"]
    eq = equity(state)
    start = state["config"]["capital"]
    peak, mdd = start, 0.0
    for _, e in state["equity"]:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    wins = [c for c in closed if c["pnl"] > 0]
    return {"equity": eq, "return": eq / start - 1, "cash": state["cash"], "open": len(state["positions"]),
            "closed": len(closed), "win_rate": len(wins) / len(closed) if closed else None,
            "realized": sum(c["pnl"] for c in closed), "max_drawdown": mdd,
            "running_h": (state["equity"][-1][0] - state["started"]) / 3600, "ticks": state["ticks"]}


def load(path=STATE, cfg: PaperCfg | None = None) -> dict:
    """État enregistré (capital, positions, trades). Si une configuration est donnée, elle remplace celle
    enregistrée : une règle modifiée dans STRATEGIES s'applique dès le redémarrage, sans remise à zéro."""
    path = Path(path)
    if path.exists():
        state = json.loads(path.read_text())
        if cfg is not None:
            state["config"] = asdict(cfg)
        return state
    return new_state(cfg or PaperCfg(), time.time())


def save(state: dict, path=STATE):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def tick(path=STATE, strategy="momentum"):
    state = load(path, STRATEGIES[strategy])
    cfg = PaperCfg(**state["config"])
    rows = {r["address"]: r for r in market.fetch()["tokens"]}
    missing = [a for a in state["positions"] if a not in rows]
    if missing:  # positions sorties du relevé : on récupère quand même leur prix
        rows.update(market.token_rows(missing))
    if cfg.entry == "antirug":  # âge et temps avant graduation, mesurés par notre collecteur
        from . import db
        con = db.connect()
        times = db.token_times(con, rows)
        con.close()
        now = time.time()
        for a, r in rows.items():
            r["created_ts"], r["migrated_ts"] = times.get(a, (None, None))
            r["now"] = now
        if cfg.min_fee_per_50k > 0:  # frais lus sur la blockchain, seulement pour les tokens qui passent le reste
            from dataclasses import replace
            from . import fees
            pre = replace(cfg, min_fee_per_50k=0.0)
            for a, r in rows.items():
                if a in state["positions"] or not r.get("pair") or not r.get("sol_usd") or not eligible(r, pre):
                    continue
                try:
                    m = fees.pool_fee_ratio(r["pair"], r["sol_usd"])
                    r["fee_per_50k"] = m["fee_per_50k"]
                    log.info("frais %s : %.2f SOL pour 50 k$ de volume (%d transactions)",
                             r["symbol"], m["fee_per_50k"] or 0, m["transactions"])
                except Exception as e:
                    log.warning("frais de %s non mesurés : %s", r["symbol"], e)
    if cfg.entry == "ai":   # Claude décide (au plus une fois par intervalle) ; le code applique dans les garde-fous
        from . import ai_trader
        ai_trader.maybe_decide(state, rows, cfg, time.time(), ai_candidate)
    events = step(state, rows, time.time(), cfg)
    save(state, path)
    return state, events


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--interval", type=float, default=15)
    p.add_argument("--once", action="store_true")
    p.add_argument("--strategy", choices=sorted(STRATEGIES), default="momentum")
    a = p.parse_args()
    path = state_path(a.strategy)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    stop = {"sig": None}

    def on_signal(signum, _frame):
        stop["sig"] = signal.Signals(signum).name
        log.info("signal %s reçu, arrêt après ce passage", stop["sig"])

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, on_signal)
    log.info("simulation « %s » démarrée (pid %d, un passage toutes les %.0f s)", a.strategy, os.getpid(), a.interval)
    try:
        while True:
            try:
                state, events = tick(path, a.strategy)
                for e in events:
                    log.info(e)
                s = summary(state)
                log.info("capital %.2f € (%+.1f %%) | positions %d | trades clos %d",
                         s["equity"], s["return"] * 100, s["open"], s["closed"])
            except Exception as e:  # réseau indisponible, réponse inattendue : on réessaie au prochain passage
                log.warning("passage ignoré : %s: %s", type(e).__name__, e)
            if a.once or stop["sig"]:
                break
            deadline = time.time() + a.interval
            while time.time() < deadline and not stop["sig"]:
                time.sleep(1)
            if stop["sig"]:
                break
    except BaseException:
        log.exception("arrêt sur erreur inattendue")
        raise
    finally:
        log.info("simulation arrêtée (%s)", stop["sig"] or "fin normale")


if __name__ == "__main__":
    main()
