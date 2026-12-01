"""Backtest « walk-forward » de la stratégie : suivre les ruggers récidivistes.

Règle :
  1. Un nouveau token est lancé par un créateur dont l'historique CONNU à cet instant
     (lancements terminés avant) compte >= MIN_RUGS rugs et un taux de rug >= MIN_RUG_RATE.
  2. On achète ENTRY_DELAY secondes après la création.
  3. On sort au premier de ces événements :
       - take-profit : mcap >= entrée x TP
       - sortie temporelle : à TIME_FRAC x le délai de dump le plus court déjà observé chez ce créateur
       - réaction : le créateur ou un insider vend -> on vend REACTION s plus tard (au prix d'alors)
       - durée max : MAX_HOLD secondes
Le market cap sert de proxy du prix (supply fixe de 1 milliard sur pump.fun).
Notre propre impact sur la courbe n'est pas modélisé : il est approché par SLIPPAGE.

Usage :  .venv/bin/python -m rugtrack.backtest [--db ...] [--tp 1.5] [--entry-delay 2] ...
"""
import argparse
import statistics as st
from dataclasses import dataclass, asdict

from . import db
from .analyze import LabelCfg, creator_profile, label_token, load_trades


@dataclass
class StratCfg:
    min_rugs: int = 2
    min_rug_rate: float = 0.7
    entry_delay: float = 2.0
    tp: float = 1.5
    time_frac: float = 0.6
    reaction: float = 1.5          # latence de détection + inclusion de notre vente (s)
    exit_on_insider: bool = True
    max_hold: float = 300.0
    fee: float = 0.0125            # frais pump.fun par côté (à vérifier, ils changent)
    slippage: float = 0.03         # par côté
    tx_cost_sol: float = 0.001     # priority fee + tip Jito par transaction
    size_sol: float = 0.2
    known_after: float = 1800.0    # un lancement entre dans l'historique 30 min après sa création


def price_at(trades, t, default):
    """mcap de la dernière transaction <= t."""
    p = default
    for tr in trades:
        if tr["ts"] > t:
            break
        if tr["mcap_sol"]:
            p = tr["mcap_sol"]
    return p


def simulate(token, trades, label, prof, cfg: StratCfg):
    created, creator = token["created_ts"], token["creator"]
    t_in = created + cfg.entry_delay
    p_in = price_at(trades, t_in, token["initial_mcap_sol"])
    deadline = min(created + cfg.time_frac * prof["ttd_min"], t_in + cfg.max_hold)
    deadline = max(deadline, t_in)
    tp_level = p_in * cfg.tp

    exit_t, reason = deadline, "temps"
    for tr in trades:
        if tr["ts"] <= t_in:
            continue
        if tr["ts"] >= exit_t:
            break
        if tr["mcap_sol"] and tr["mcap_sol"] >= tp_level:
            exit_t, reason = tr["ts"], "tp"
            break
        danger = tr["side"] == "sell" and (
            tr["trader"] == creator
            or (cfg.exit_on_insider and label["first_insider_sell"] == tr["ts"]))
        if danger:
            exit_t, reason = tr["ts"] + cfg.reaction, "réaction"
            break
    p_out = tp_level if reason == "tp" else price_at(trades, exit_t, p_in)

    gross = (p_out * (1 - cfg.slippage)) / (p_in * (1 + cfg.slippage))
    net_mult = gross * (1 - cfg.fee) ** 2
    pnl = cfg.size_sol * (net_mult - 1) - 2 * cfg.tx_cost_sol
    return {"mint": token["mint"], "creator": creator, "reason": reason,
            "hold_s": exit_t - t_in, "gross_mult": gross, "pnl_sol": pnl,
            "ret": pnl / cfg.size_sol}


def walk_forward(con, known_after: float, lcfg: LabelCfg = LabelCfg()):
    """Parcourt les tokens dans l'ordre chronologique et fournit, pour chacun,
    les lancements passés du même créateur déjà terminés (aucune information future).
    Renvoie des tuples (token, trades, label, labels_passés_du_créateur)."""
    tokens = [dict(r) for r in con.execute("SELECT * FROM tokens ORDER BY created_ts")]
    history: dict[str, list[dict]] = {}     # créateur -> labels connus
    pending: list[tuple[float, dict]] = []  # (connu_à, label)
    for tok in tokens:
        now = tok["created_ts"]
        still = []
        for known_at, lab in pending:
            if known_at <= now:
                history.setdefault(lab["creator"], []).append(lab)
            else:
                still.append((known_at, lab))
        pending = still
        trades = load_trades(con, tok["mint"])
        lab = label_token(tok, trades, lcfg)
        yield tok, trades, lab, history.get(tok["creator"], [])
        pending.append((now + known_after, lab))


def run(con, cfg: StratCfg = StratCfg(), lcfg: LabelCfg = LabelCfg()):
    results = []
    for tok, trades, lab, past in walk_forward(con, cfg.known_after, lcfg):
        if past:
            prof = creator_profile(past)
            if prof["rugs"] >= cfg.min_rugs and prof["rug_rate"] >= cfg.min_rug_rate:
                results.append(simulate(tok, trades, lab, prof, cfg))
    return results


def summarize(results, cfg: StratCfg):
    if not results:
        return "Aucun trade déclenché (pas assez de ruggers récidivistes dans les données)."
    rets = [r["ret"] for r in results]
    pnl = sum(r["pnl_sol"] for r in results)
    reasons = {}
    for r in results:
        reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    lines = [
        f"Trades           : {len(results)}",
        f"Taux de gain     : {sum(x > 0 for x in rets) / len(rets):.0%}",
        f"Retour moyen     : {st.mean(rets):+.1%}   médian : {st.median(rets):+.1%}",
        f"Pire / meilleur  : {min(rets):+.1%} / {max(rets):+.1%}",
        f"PnL total        : {pnl:+.4f} SOL  (mise {cfg.size_sol} SOL par trade)",
        f"Sorties          : {reasons}",
    ]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    for k, v in asdict(StratCfg()).items():
        flag = "--" + k.replace("_", "-")
        if isinstance(v, bool):
            p.add_argument(flag, type=lambda s: s.lower() in ("1", "true", "oui"), default=v)
        else:
            p.add_argument(flag, type=type(v), default=v)
    a = vars(p.parse_args())
    path = a.pop("db")
    cfg = StratCfg(**a)
    print(summarize(run(db.connect(path), cfg), cfg))


if __name__ == "__main__":
    main()
