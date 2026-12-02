"""Relevé du marché des memecoins Solana via l'API publique DexScreener (sans clé).

Sources : tokens les plus « boostés » (mise en avant payante) et profils récents. C'est donc ce qui est
promu, pas une sélection de qualité. Chaque token reçoit des signaux de risque simples.

Usage :  .venv/bin/python -m rugtrack.market
"""
import json
import time
import urllib.request

API = "https://api.dexscreener.com"
SOURCES = {
    "boost": "/token-boosts/top/v1",
    "boost_récent": "/token-boosts/latest/v1",
    "profil": "/token-profiles/latest/v1",
}


def _get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "agent-trade/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def risk_flags(r: dict) -> list[str]:
    """Signaux de risque à partir des chiffres d'un token (fonction pure, testée)."""
    flags = []
    mcap, liq, vol = r.get("mcap"), r.get("liq"), r.get("vol24")
    chg24, age = r.get("chg24"), r.get("age_h")
    if (chg24 is not None and chg24 <= -90) or (mcap is not None and mcap < 5_000 and (age or 0) > 1 and liq):
        flags.append("mort")
    if not liq:
        flags.append("sans pool")          # encore sur la bonding curve pump.fun
    elif mcap and liq / mcap < 0.10:
        flags.append("liquidité faible")
    if vol and mcap and vol / mcap > 5:
        flags.append("volume suspect")
    if age is not None and age < 24:
        flags.append("moins de 24 h")
    if r.get("boost"):
        flags.append("boosté")
    return flags


def token_rows(addresses, boosts=None, origin=None) -> dict[str, dict]:
    """Données de marché (meilleure paire par liquidité) pour une liste d'adresses Solana."""
    boosts, origin = boosts or {}, origin or {}
    pairs = []
    addresses = list(dict.fromkeys(addresses))
    for i in range(0, len(addresses), 30):
        pairs += _get("/tokens/v1/solana/" + ",".join(addresses[i:i + 30]))
    best = {}
    for p in pairs:
        a = p["baseToken"]["address"]
        liq = (p.get("liquidity") or {}).get("usd") or 0
        if a not in best or liq > ((best[a].get("liquidity") or {}).get("usd") or 0):
            best[a] = p
    now = time.time() * 1000
    rows = {}
    for a, p in best.items():
        tx = (p.get("txns") or {}).get("h24") or {}
        r = {
            "symbol": p["baseToken"].get("symbol"), "name": p["baseToken"].get("name"), "address": a,
            "url": p.get("url"), "dex": p.get("dexId"), "pair": p.get("pairAddress"),
            "sol_usd": (float(p["priceUsd"]) / float(p["priceNative"])
                        if p.get("priceUsd") and p.get("priceNative") and float(p["priceNative"]) > 0
                        and (p.get("quoteToken") or {}).get("symbol") == "SOL" else None),
            "price": float(p["priceUsd"]) if p.get("priceUsd") else None,
            "mcap": p.get("marketCap") or p.get("fdv"),
            "liq": (p.get("liquidity") or {}).get("usd"),
            "vol24": (p.get("volume") or {}).get("h24"),
            "vol1h": (p.get("volume") or {}).get("h1"),
            "vol5m": (p.get("volume") or {}).get("m5"),
            "chg5m": (p.get("priceChange") or {}).get("m5"),
            "chg1h": (p.get("priceChange") or {}).get("h1"),
            "chg24": (p.get("priceChange") or {}).get("h24"),
            "age_h": (now - p["pairCreatedAt"]) / 3.6e6 if p.get("pairCreatedAt") else None,
            "buys24": tx.get("buys"), "sells24": tx.get("sells"),
            "boost": boosts.get(a) or None, "source": origin.get(a),
        }
        r["flags"] = risk_flags(r)
        rows[a] = r
    return rows


def fetch(limit=60):
    seen, boosts, origin = [], {}, {}
    for name, path in SOURCES.items():
        try:
            items = _get(path)
        except Exception:
            continue
        for b in items:
            if b.get("chainId") != "solana":
                continue
            a = b["tokenAddress"]
            if a not in origin:
                seen.append(a)
                origin[a] = name
            if name.startswith("boost"):
                boosts[a] = max(boosts.get(a, 0), b.get("totalAmount") or b.get("amount") or 0)
    rows = list(token_rows(seen[:limit], boosts, origin).values())
    rows.sort(key=lambda r: -(r["vol24"] or 0))
    n = len(rows)
    count = lambda f: sum(f in r["flags"] for r in rows)
    summary = {
        "tokens": n,
        "dead": count("mort"),
        "dead_boosted": sum("mort" in r["flags"] and "boosté" in r["flags"] for r in rows),
        "suspicious_volume": count("volume suspect"),
        "low_liquidity": count("liquidité faible"),
        "young": count("moins de 24 h"),
        "fetched_at": time.time(),
    }
    return {"summary": summary, "tokens": rows}


if __name__ == "__main__":
    d = fetch()
    s = d["summary"]
    print(f"{s['tokens']} tokens | morts {s['dead']} (dont boostés {s['dead_boosted']}) | "
          f"volume suspect {s['suspicious_volume']} | liquidité faible {s['low_liquidity']}")
    for r in d["tokens"][:15]:
        print(f"  {str(r['symbol'])[:12]:12} mcap {r['mcap'] or 0:>12,.0f} $  vol24 {r['vol24'] or 0:>12,.0f} $  "
              f"{', '.join(r['flags'])}")
