"""Frais payés par les traders d'un pool, lus sur la blockchain Solana.

Pour un pool (PumpSwap après graduation), on lit ses N dernières transactions et on additionne :
  - les frais : frais de transaction (base + priorité) et pourboires Jito, en SOL ;
  - le volume : variation de la réserve de SOL (WSOL) du pool à chaque transaction.
Critère proposé : au moins 1 SOL de frais pour 50 k$ de volume. Un volume gonflé par des bots de wash
trading paie très peu de frais par rapport au volume affiché ; de vrais traders paient plus de priorité.

Accès : clé Helius gratuite (variable d'environnement HELIUS_API_KEY, environ 10 requêtes/s). Sans clé,
le RPC public de Solana est utilisé, mais il est très limité (environ 15 s par transaction).
"""
import json
import os
import time
import urllib.error
import urllib.request

from . import env

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
WSOL = "So11111111111111111111111111111111111111112"
# Comptes de pourboire Jito (publics, documentés par Jito Labs)
JITO_TIP_ACCOUNTS = {
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5", "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY", "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
    "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh", "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
    "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL", "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT",
}
_cache: dict[str, tuple[float, dict]] = {}
CACHE_S = 15 * 60


def rpc_url():
    key = env.get("HELIUS_API_KEY")
    return f"https://mainnet.helius-rpc.com/?api-key={key}" if key else PUBLIC_RPC


def rpc(method, params, retries=6):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(retries):
        req = urllib.request.Request(rpc_url(), data=body, headers={"Content-Type": "application/json",
                                                                     "User-Agent": "agent-trade/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out = json.load(r)
            if "error" in out:
                raise RuntimeError(out["error"])
            return out["result"]
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == retries - 1:
                raise
            time.sleep(min(2 ** attempt, 16))   # limite de débit : on attend et on réessaie


def tx_fees_and_volume(tx: dict, pool: str) -> tuple[float, float]:
    """(frais en SOL, volume en SOL) d'une transaction, du point de vue d'un pool."""
    meta = tx.get("meta") or {}
    if meta.get("err"):
        return 0.0, 0.0
    fee = (meta.get("fee") or 0) / 1e9
    for ix in _instructions(tx):
        info = (ix.get("parsed") or {}).get("info") if isinstance(ix.get("parsed"), dict) else None
        if info and ix.get("program") == "system" and info.get("destination") in JITO_TIP_ACCOUNTS:
            fee += (info.get("lamports") or 0) / 1e9
    pre = {b["accountIndex"]: b for b in meta.get("preTokenBalances") or []
           if b.get("owner") == pool and b.get("mint") == WSOL}
    vol = 0.0
    for b in meta.get("postTokenBalances") or []:
        if b.get("owner") == pool and b.get("mint") == WSOL and b["accountIndex"] in pre:
            before = float(pre[b["accountIndex"]]["uiTokenAmount"]["uiAmount"] or 0)
            after = float(b["uiTokenAmount"]["uiAmount"] or 0)
            vol += abs(after - before)
    return fee, vol


def _instructions(tx):
    msg = (tx.get("transaction") or {}).get("message") or {}
    yield from msg.get("instructions") or []
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        yield from inner.get("instructions") or []


def fee_per_50k(fees_sol: float, volume_sol: float, sol_usd: float) -> float | None:
    """SOL de frais payés pour 50 k$ de volume (critère : >= 1)."""
    if volume_sol <= 0 or sol_usd <= 0:
        return None
    return fees_sol / (volume_sol * sol_usd / 50_000)


def pool_fee_ratio(pool: str, sol_usd: float, n: int | None = None) -> dict:
    """Mesure frais/volume sur les n dernières transactions du pool (résultat gardé 15 min en cache)."""
    hit = _cache.get(pool)
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    n = n or (50 if env.get("HELIUS_API_KEY") else 10)
    sigs = rpc("getSignaturesForAddress", [pool, {"limit": n}])
    fees = vol = 0.0
    used = 0
    for s in sigs:
        if s.get("err"):
            continue
        tx = rpc("getTransaction", [s["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])
        if not tx:
            continue
        f, v = tx_fees_and_volume(tx, pool)
        fees, vol, used = fees + f, vol + v, used + 1
    out = {"pool": pool, "transactions": used, "fees_sol": fees, "volume_sol": vol,
           "fee_per_50k": fee_per_50k(fees, vol, sol_usd), "measured_at": time.time()}
    _cache[pool] = (time.time(), out)
    return out
