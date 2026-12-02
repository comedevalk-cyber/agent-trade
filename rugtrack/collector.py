"""Collecteur temps réel des tokens pump.fun et de leurs trades, via le websocket de PumpPortal.

Suivi en deux phases pour limiter le coût (PumpPortal facture 0,01 SOL par 10 000 messages de trades) :
  1. Tri : chaque nouveau token est suivi pendant --screen-minutes (3 min par défaut).
  2. Suivi long : à la fin du tri, on ne garde jusqu'à --minutes (30 min) que les tokens qui
       - ont atteint au moins --keep-mult x leur mcap initial ET compté --keep-buyers acheteurs distincts,
       - OU dont le créateur a déjà lancé un autre token (lanceur en série, utile pour la stratégie ruggers).
     Les autres sont désabonnés. La colonne tokens.tracked_until indique jusqu'où les trades sont complets.

Usage :  .venv/bin/python -m rugtrack.collector [--minutes 30] [--screen-minutes 3] [--keep-mult 1.2] [--keep-buyers 8]

PumpPortal demande d'utiliser UNE seule connexion websocket et d'y ajouter les abonnements.
"""
import argparse
import asyncio
import json
import logging
import os
import time

import websockets

from . import db

WS_URL = "wss://pumpportal.fun/api/data"
COST_PER_MSG = 0.01 / 10_000  # SOL par message de trade facturé
log = logging.getLogger("collector")


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class Collector:
    def __init__(self, con, watch_minutes: float = 30, screen_minutes: float = 3,
                 keep_mult: float = 1.2, keep_buyers: int = 8):
        self.con = con
        self.watch_s = watch_minutes * 60
        self.screen_s = min(screen_minutes, watch_minutes) * 60
        self.keep_mult = keep_mult
        self.keep_buyers = keep_buyers
        self.state: dict[str, dict] = {}  # mint -> suivi en cours
        self.n_tokens = self.n_trades = self.n_kept = self.n_dropped = 0
        self.n_billed = 0  # messages de trades reçus (facturés avec une clé)
        self.n_migrations = 0
        self.warned = False

    @property
    def watching(self):
        return self.state

    def handle(self, msg: dict, now: float) -> list[str]:
        """Traite un message ; renvoie les mints auxquels s'abonner."""
        tx = msg.get("txType")
        mint = msg.get("mint")
        if not tx or not mint:
            return []
        if tx == "migrate":  # graduation vers PumpSwap (flux gratuit subscribeMigration)
            db.set_migrated(self.con, mint, now)
            self.n_migrations += 1
            return []
        trade = {
            "signature": msg.get("signature") or f"{mint}:{now}",
            "mint": mint,
            "ts": now,
            "trader": msg.get("traderPublicKey", ""),
            "side": tx,
            "sol": _f(msg.get("solAmount")),
            "tokens": _f(msg.get("tokenAmount") or msg.get("initialBuy")),
            "trader_balance": _f(msg.get("newTokenBalance") or msg.get("initialBuy")),
            "mcap_sol": _f(msg.get("marketCapSol")),
            "v_sol": _f(msg.get("vSolInBondingCurve")),
            "v_tokens": _f(msg.get("vTokensInBondingCurve")),
        }
        new_subs = []
        if tx == "create":
            creator = trade["trader"]
            db.insert_token(self.con, {
                "mint": mint, "creator": creator, "name": msg.get("name"),
                "symbol": msg.get("symbol"), "uri": msg.get("uri"), "created_ts": now,
                "initial_buy_sol": trade["sol"], "initial_buy_tok": trade["tokens"],
                "initial_mcap_sol": trade["mcap_sol"], "tracked_until": now + self.screen_s,
            })
            serial = self.con.execute("SELECT COUNT(*) FROM tokens WHERE creator=?", (creator,)).fetchone()[0] >= 2
            self.state[mint] = {"created": now, "creator": creator, "init": trade["mcap_sol"] or 0,
                                "peak": trade["mcap_sol"] or 0, "buyers": set(), "serial": serial,
                                "phase": "tri", "exp": now + self.screen_s}
            new_subs.append(mint)
            self.n_tokens += 1
        else:
            st = self.state.get(mint)
            if st is None:
                return []
            self.n_billed += 1
            if trade["mcap_sol"]:
                st["peak"] = max(st["peak"], trade["mcap_sol"])
            if tx == "buy" and trade["trader"] != st["creator"]:
                st["buyers"].add(trade["trader"])
        db.insert_trade(self.con, trade)
        self.n_trades += 1
        return new_subs

    def keep(self, st) -> bool:
        if st["serial"]:
            return True
        return (st["init"] > 0 and st["peak"] >= self.keep_mult * st["init"]
                and len(st["buyers"]) >= self.keep_buyers)

    def expired(self, now: float) -> list[str]:
        """Fait passer les tokens triés en suivi long, et renvoie ceux à désabonner."""
        out = []
        for m, st in list(self.state.items()):
            if st["exp"] > now:
                continue
            if st["phase"] == "tri" and self.watch_s > self.screen_s and self.keep(st):
                st["phase"], st["exp"] = "long", st["created"] + self.watch_s
                db.set_tracked_until(self.con, m, st["exp"])
                self.n_kept += 1
                continue
            if st["phase"] == "tri":
                self.n_dropped += 1
            del self.state[m]
            out.append(m)
        return out

    async def run(self):
        backoff = 1
        while True:
            try:
                key = os.environ.get("PUMPPORTAL_API_KEY")
                url = f"{WS_URL}?api-key={key}" if key else WS_URL
                if not key:
                    log.warning("PUMPPORTAL_API_KEY absente : seules les créations seront enregistrées")
                async with websockets.connect(url, ping_interval=20, max_size=2**22) as ws:
                    log.info("connecté à %s", WS_URL)
                    await ws.send(json.dumps({"method": "subscribeNewToken"}))
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    if self.watching:  # reconnexion : on se réabonne
                        await ws.send(json.dumps({"method": "subscribeTokenTrade",
                                                  "keys": list(self.watching)}))
                    backoff = 1
                    await self._loop(ws)
            except (websockets.WebSocketException, OSError, asyncio.TimeoutError) as e:
                log.warning("connexion perdue (%s), nouvel essai dans %ss", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _loop(self, ws):
        last_flush = last_report = time.time()
        async for raw in ws:
            now = time.time()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if "message" in msg and "txType" not in msg:
                if "API key" in msg["message"] and not self.warned:
                    log.warning("PumpPortal : %s", msg["message"])
                    self.warned = True
                continue
            subs = self.handle(msg, now)
            if subs and os.environ.get("PUMPPORTAL_API_KEY"):
                await ws.send(json.dumps({"method": "subscribeTokenTrade", "keys": subs}))
            if now - last_flush > 1:
                self.con.commit()
                gone = self.expired(now)
                if gone and os.environ.get("PUMPPORTAL_API_KEY"):
                    await ws.send(json.dumps({"method": "unsubscribeTokenTrade", "keys": gone}))
                last_flush = now
            if now - last_report > 60:
                log.info("tokens=%d graduations=%d trades=%d suivis=%d gardés=%d écartés=%d coût estimé=%.4f SOL",
                         self.n_tokens, self.n_migrations, self.n_trades, len(self.state), self.n_kept, self.n_dropped,
                         self.n_billed * COST_PER_MSG)
                last_report = now


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--minutes", type=float, default=30, help="durée du suivi long")
    p.add_argument("--screen-minutes", type=float, default=3, help="durée du tri initial")
    p.add_argument("--keep-mult", type=float, default=1.2, help="hausse minimale pour garder un token")
    p.add_argument("--keep-buyers", type=int, default=8, help="acheteurs distincts minimum pour garder un token")
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    c = Collector(db.connect(a.db), a.minutes, a.screen_minutes, a.keep_mult, a.keep_buyers)
    try:
        asyncio.run(c.run())
    except KeyboardInterrupt:
        c.con.commit()
        log.info("arrêt : tokens=%d trades=%d coût estimé=%.4f SOL", c.n_tokens, c.n_trades, c.n_billed * COST_PER_MSG)


if __name__ == "__main__":
    main()
