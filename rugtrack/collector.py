"""Collecteur temps réel : enregistre chaque nouveau token pump.fun et ses trades
pendant WATCH_MINUTES, via le websocket gratuit de PumpPortal.

Usage :  .venv/bin/python -m rugtrack.collector [--minutes 30] [--db data/pumpfun.db]

PumpPortal demande d'utiliser UNE seule connexion websocket et d'y ajouter
les abonnements, ce que fait ce script.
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
log = logging.getLogger("collector")


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


class Collector:
    def __init__(self, con, watch_minutes: float):
        self.con = con
        self.watch_s = watch_minutes * 60
        self.watching: dict[str, float] = {}  # mint -> expiration
        self.n_tokens = self.n_trades = 0
        self.warned = False

    def handle(self, msg: dict, now: float) -> list[str]:
        """Traite un message ; renvoie les mints auxquels s'abonner."""
        tx = msg.get("txType")
        mint = msg.get("mint")
        if not tx or not mint:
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
            db.insert_token(self.con, {
                "mint": mint,
                "creator": trade["trader"],
                "name": msg.get("name"),
                "symbol": msg.get("symbol"),
                "uri": msg.get("uri"),
                "created_ts": now,
                "initial_buy_sol": trade["sol"],
                "initial_buy_tok": trade["tokens"],
                "initial_mcap_sol": trade["mcap_sol"],
            })
            self.watching[mint] = now + self.watch_s
            new_subs.append(mint)
            self.n_tokens += 1
        elif mint not in self.watching:
            return []
        db.insert_trade(self.con, trade)
        self.n_trades += 1
        return new_subs

    def expired(self, now: float) -> list[str]:
        out = [m for m, exp in self.watching.items() if exp <= now]
        for m in out:
            del self.watching[m]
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
                log.info("tokens=%d trades=%d suivis=%d", self.n_tokens, self.n_trades, len(self.watching))
                last_report = now


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--minutes", type=float, default=30, help="durée de suivi de chaque token")
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    c = Collector(db.connect(a.db), a.minutes)
    try:
        asyncio.run(c.run())
    except KeyboardInterrupt:
        c.con.commit()
        log.info("arrêt : tokens=%d trades=%d", c.n_tokens, c.n_trades)


if __name__ == "__main__":
    main()
