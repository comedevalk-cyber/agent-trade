"""Analyse statistique d'une stratégie : loi des grands nombres, intervalle de confiance et Monte-Carlo.

À partir des rendements par trade observés (simulation en argent fictif) :
  1. Loi des grands nombres / théorème central limite : la moyenne des rendements converge vers
     l'espérance réelle, avec une erreur type sigma / racine(n). On en tire un intervalle de confiance
     à 95 % de l'espérance par trade, et le nombre de trades nécessaire pour trancher.
  2. Monte-Carlo (bootstrap) : on rejoue des milliers de suites de trades tirées au hasard, avec remise,
     parmi les trades observés, en réinvestissant une part fixe du capital à chaque trade. On obtient la
     distribution du capital final, la probabilité de finir gagnant et celle de perdre la moitié du capital.
Limite : le bootstrap suppose que les trades futurs ressemblent aux trades passés (même marché, mêmes règles).

Usage :  .venv/bin/python -m rugtrack.montecarlo [--strategy momentum] [--trades 100] [--runs 10000]
"""
import argparse
import math
import random
import statistics as st

from . import paper


def confidence(rets, z=1.96):
    """Moyenne, écart-type, erreur type et intervalle de confiance (TCL) de l'espérance par trade."""
    n = len(rets)
    mean = st.mean(rets)
    sd = st.stdev(rets) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n else float("inf")
    return {"n": n, "mean": mean, "sd": sd, "se": se, "low": mean - z * se, "high": mean + z * se,
            "t": mean / se if se else 0.0}


def trades_needed(sd, edge, z=1.96):
    """Nombre de trades pour que l'intervalle à 95 % exclue zéro si l'espérance vaut `edge`."""
    return math.ceil((z * sd / abs(edge)) ** 2) if edge else math.inf


def monte_carlo(rets, n_trades=100, runs=10_000, frac=0.10, capital=100.0, seed=0):
    """Rejoue `runs` suites de `n_trades` trades tirés au hasard (avec remise) parmi `rets`.
    Chaque trade engage `frac` du capital courant."""
    rng = random.Random(seed)
    finals, ruins = [], 0
    for _ in range(runs):
        c, ruined = capital, False
        for _ in range(n_trades):
            c *= 1 + frac * rng.choice(rets)
            ruined |= c <= capital / 2
        finals.append(c)
        ruins += ruined
    finals.sort()
    q = lambda p: finals[min(len(finals) - 1, int(p * len(finals)))]
    return {"runs": runs, "n_trades": n_trades, "frac": frac, "p5": q(0.05), "median": q(0.5), "p95": q(0.95),
            "mean": st.mean(finals), "p_profit": sum(f > capital for f in finals) / runs,
            "p_lose_half": ruins / runs}


def returns_of(strategy):
    s = paper.load(paper.state_path(strategy))
    return [c["ret"] for c in s["closed"]], s["config"]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--strategy", default="momentum", choices=sorted(paper.STRATEGIES))
    p.add_argument("--trades", type=int, default=100)
    p.add_argument("--runs", type=int, default=10_000)
    a = p.parse_args()
    rets, cfg = returns_of(a.strategy)
    if len(rets) < 5:
        raise SystemExit(f"Seulement {len(rets)} trades clos : pas assez pour une analyse.")
    ci = confidence(rets)
    print(f"== {paper.LABELS[a.strategy]} : {ci['n']} trades clos")
    print(f"   espérance par trade {ci['mean']:+.1%} | écart-type {ci['sd']:.1%} | erreur type {ci['se']:.1%}")
    print(f"   intervalle de confiance à 95 % : [{ci['low']:+.1%} ; {ci['high']:+.1%}] | t = {ci['t']:.2f}")
    for edge in (0.02, 0.05, 0.10):
        print(f"   trades nécessaires pour détecter une espérance de {edge:+.0%} : {trades_needed(ci['sd'], edge):,}".replace(",", " "))
    for n in (30, 100, 500):
        mc = monte_carlo(rets, n, a.runs, cfg["position_frac"], cfg["capital"])
        print(f"== Monte-Carlo, {a.runs} suites de {n} trades à {cfg['position_frac']:.0%} du capital :")
        print(f"   capital final : 5 % des cas < {mc['p5']:.1f} € | médiane {mc['median']:.1f} € | 5 % des cas > {mc['p95']:.1f} €")
        print(f"   probabilité de finir gagnant {mc['p_profit']:.0%} | de perdre la moitié du capital en route {mc['p_lose_half']:.0%}")


if __name__ == "__main__":
    main()
