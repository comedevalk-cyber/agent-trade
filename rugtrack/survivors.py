"""Stratégie « survivants » (inspirée du compte TikTok @claude.crypto), rendue précise et testable.

Ses règles affichées : scanner les nouveaux tokens, acheter ceux qui « survivent »,
10 € par memecoin sur 100 € de capital, objectif x3, sortie « jugée en direct », stop.
Ici, le « jugement en direct » flou est remplacé par des règles explicites.

Sélection, à T + OBSERVE secondes après la création :
  - le créateur n'a pas dump et aucun insider n'a vendu (si activé),
  - le mcap est >= MIN_MULT x le mcap initial,
  - au moins MIN_BUYERS acheteurs distincts (hors créateur),
  - le créateur n'a aucun rug connu dans son historique (liste noire walk-forward).
Entrée REACTION secondes plus tard. Sortie au premier signal (exécutée REACTION s après le signal) :
  take-profit x TP, stop -STOP, stop suiveur (après x TRAIL_ARM, recul de TRAIL_DROP depuis le pic),
  vente du dev ou d'un insider, durée max MAX_HOLD.
Portefeuille : chaque position = POSITION_FRAC du capital courant, au plus MAX_POSITIONS en même temps.

Usage :  .venv/bin/python -m rugtrack.survivors [--tp 3 --stop 0.3 ...]
"""
import argparse
import statistics as st
from dataclasses import asdict, dataclass

from . import db
from .analyze import LabelCfg
from .backtest import price_at, walk_forward


@dataclass
class SurvCfg:
    observe: float = 120.0
    min_mult: float = 1.3
    min_buyers: int = 10
    require_no_insider_sell: bool = True
    blacklist_ruggers: bool = True
    tp: float = 3.0
    stop: float = 0.3
    trail_arm: float = 1.5
    trail_drop: float = 0.25
    max_hold: float = 1500.0       # doit rester < à la durée de suivi du collecteur (30 min)
    reaction: float = 1.5
    capital_sol: float = 1.0
    position_frac: float = 0.10    # 10 % du capital, comme 10 € sur 100 €
    max_positions: int = 10
    fee: float = 0.0125
    slippage: float = 0.03
    tx_cost_sol: float = 0.001
    known_after: float = 1800.0


def select(tok, trades, lab, past, cfg: SurvCfg):
    """Renvoie (heure de décision, None) si le token est retenu, sinon (None, raison du rejet)."""
    t = tok["created_ts"] + cfg.observe
    if not any(tr["side"] != "create" for tr in trades):
        return None, "aucun trade enregistré"
    tracked = tok.get("tracked_until")
    if tracked is not None and tracked < t + cfg.reaction + cfg.max_hold:
        # le collecteur a arrêté de suivre ce token avant la fin possible du trade
        return None, "suivi trop court"
    if cfg.blacklist_ruggers and any(l["rug"] for l in past):
        return None, "rugger connu"
    if lab["dump_ts"] is not None and lab["dump_ts"] <= t:
        return None, "dev a vendu"
    if cfg.require_no_insider_sell and lab["first_insider_sell"] is not None and lab["first_insider_sell"] <= t:
        return None, "insider a vendu"
    init = tok["initial_mcap_sol"]
    if not init or price_at(trades, t, init) < cfg.min_mult * init:
        return None, "pas assez de hausse"
    buyers = {tr["trader"] for tr in trades
              if tr["ts"] <= t and tr["side"] == "buy" and tr["trader"] != tok["creator"]}
    if len(buyers) < cfg.min_buyers:
        return None, "pas assez d'acheteurs"
    return t, None


def simulate_exit(tok, trades, lab, t_decide, cfg: SurvCfg):
    t_in = t_decide + cfg.reaction
    p_in = price_at(trades, t_in, tok["initial_mcap_sol"])
    t_max = t_in + cfg.max_hold
    peak = p_in
    trigger, reason = None, None
    for tr in trades:
        if tr["ts"] <= t_in:
            continue
        if tr["ts"] > t_max:
            break
        m = tr["mcap_sol"]
        if not m:
            continue
        peak = max(peak, m)
        if tr["ts"] == lab["dump_ts"] or (cfg.require_no_insider_sell and tr["ts"] == lab["first_insider_sell"]):
            trigger, reason = tr["ts"], "dev/insider vend"
        elif m >= cfg.tp * p_in:
            trigger, reason = tr["ts"], "tp"
        elif m <= (1 - cfg.stop) * p_in:
            trigger, reason = tr["ts"], "stop"
        elif peak >= cfg.trail_arm * p_in and m <= (1 - cfg.trail_drop) * peak:
            trigger, reason = tr["ts"], "stop suiveur"
        if trigger is not None:
            break
    if trigger is None:
        t_out, reason = t_max, "temps"
    else:
        t_out = min(trigger + cfg.reaction, t_max)
    p_out = price_at(trades, t_out, p_in)
    gross = (p_out * (1 - cfg.slippage)) / (p_in * (1 + cfg.slippage))
    return {"mint": tok["mint"], "symbol": tok.get("symbol"), "creator": tok["creator"],
            "t_in": t_in, "t_out": t_out, "reason": reason,
            "gross_mult": gross, "net_mult": gross * (1 - cfg.fee) ** 2}


def run(con, cfg: SurvCfg = SurvCfg(), lcfg: LabelCfg = LabelCfg()):
    candidates, rejects = [], {}
    for tok, trades, lab, past in walk_forward(con, cfg.known_after, lcfg):
        t, why = select(tok, trades, lab, past, cfg)
        if t is None:
            rejects[why] = rejects.get(why, 0) + 1
        else:
            candidates.append(simulate_exit(tok, trades, lab, t, cfg))
    return portfolio(candidates, cfg), rejects


def portfolio(cands, cfg: SurvCfg):
    """Rejoue les entrées/sorties dans l'ordre du temps avec un capital limité."""
    events = [(c["t_in"], 1, i) for i, c in enumerate(cands)] + [(c["t_out"], 0, i) for i, c in enumerate(cands)]
    events.sort()                      # à heure égale, les sorties (0) passent avant les entrées (1)
    cash, open_pos, trades, curve, skipped = cfg.capital_sol, {}, [], [], 0
    for t, kind, i in events:
        c = cands[i]
        if kind == 1:
            equity = cash + sum(open_pos.values())
            target = cfg.position_frac * equity
            size = min(target, cash - cfg.tx_cost_sol)   # dernière position : on prend le cash restant
            if len(open_pos) >= cfg.max_positions or size < 0.5 * target or size <= 0:
                skipped += 1
                continue
            cash -= size + cfg.tx_cost_sol
            open_pos[i] = size
        elif i in open_pos:
            size = open_pos.pop(i)
            proceeds = size * c["net_mult"] - cfg.tx_cost_sol
            cash += proceeds
            pnl = proceeds - size - cfg.tx_cost_sol
            trades.append({**c, "size_sol": size, "pnl_sol": pnl, "ret": pnl / size})
            curve.append((t, cash + sum(open_pos.values())))
    return {"trades": trades, "skipped": skipped, "final_capital": cash + sum(open_pos.values()),
            "curve": curve}


def summarize(res, rejects, cfg: SurvCfg):
    tr = res["trades"]
    lines = [f"Tokens écartés    : {sum(rejects.values())}  {rejects}"]
    if not tr:
        lines.append("Aucun trade : pas assez de données de trades (clé PumpPortal requise) ou filtres trop stricts.")
        return "\n".join(lines)
    rets = [t["ret"] for t in tr]
    reasons = {}
    for t in tr:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    peak, mdd = cfg.capital_sol, 0.0
    for _, e in res["curve"]:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    final = res["final_capital"]
    lines += [
        f"Trades            : {len(tr)}  (ignorés faute de capital ou de place : {res['skipped']})",
        f"Taux de gain      : {sum(r > 0 for r in rets) / len(rets):.0%}",
        f"Retour moyen      : {st.mean(rets):+.1%}   médian : {st.median(rets):+.1%}",
        f"Pire / meilleur   : {min(rets):+.1%} / {max(rets):+.1%}",
        f"Capital           : {cfg.capital_sol:.3f} -> {final:.3f} SOL  ({final / cfg.capital_sol - 1:+.1%})",
        f"Drawdown max      : {mdd:.1%}",
        f"Sorties           : {reasons}",
    ]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default=str(db.DEFAULT_DB))
    for k, v in asdict(SurvCfg()).items():
        flag = "--" + k.replace("_", "-")
        if isinstance(v, bool):
            p.add_argument(flag, type=lambda s: s.lower() in ("1", "true", "oui"), default=v)
        else:
            p.add_argument(flag, type=type(v), default=v)
    a = vars(p.parse_args())
    path = a.pop("db")
    cfg = SurvCfg(**a)
    res, rej = run(db.connect(path), cfg)
    print(summarize(res, rej, cfg))


if __name__ == "__main__":
    main()
