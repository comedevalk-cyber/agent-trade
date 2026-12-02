"""Calcul des frais et du volume d'un pool à partir de transactions Solana (format jsonParsed)."""
from rugtrack.fees import JITO_TIP_ACCOUNTS, WSOL, fee_per_50k, tx_fees_and_volume

POOL = "Pool1111111111111111111111111111111111111111"


def tx(fee_lamports, pre_sol, post_sol, tip_lamports=0, err=None):
    ixs = []
    if tip_lamports:
        ixs.append({"program": "system", "parsed": {"type": "transfer", "info": {
            "destination": next(iter(JITO_TIP_ACCOUNTS)), "lamports": tip_lamports}}})
    bal = lambda amt: [{"accountIndex": 3, "owner": POOL, "mint": WSOL, "uiTokenAmount": {"uiAmount": amt}}]
    return {"meta": {"err": err, "fee": fee_lamports, "preTokenBalances": bal(pre_sol), "postTokenBalances": bal(post_sol),
                     "innerInstructions": []},
            "transaction": {"message": {"instructions": ixs}}}


def test_fees_include_jito_tip_and_volume_is_pool_sol_change():
    f, v = tx_fees_and_volume(tx(15_000, 766.0, 765.5, tip_lamports=1_000_000), POOL)
    assert abs(f - 0.001015) < 1e-12 and abs(v - 0.5) < 1e-9


def test_failed_transaction_counts_nothing():
    assert tx_fees_and_volume(tx(15_000, 10, 12, err={"x": 1}), POOL) == (0.0, 0.0)


def test_fee_per_50k():
    # 2 SOL de frais pour 500 SOL de volume à 100 $ = 50 k$ -> 2 SOL pour 50 k$
    assert abs(fee_per_50k(2.0, 500.0, 100.0) - 2.0) < 1e-12
    assert fee_per_50k(1.0, 0.0, 100.0) is None
