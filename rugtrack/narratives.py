"""Thèmes d'actualité (« narratives ») : les tokens d'un thème qui démarre font-ils mieux que les autres ?

Idée (suggérée par la vague « Buffett ») : quand un même mot apparaît soudain dans beaucoup de noms de
nouveaux tokens, c'est le signe d'une actualité ou d'une rumeur. Est-ce qu'acheter ces tokens paie ?

Méthode, sans information future :
  - on découpe le nom et le symbole de chaque lancement en mots (lettres a-z, au moins 4 lettres) ;
  - au moment de chaque lancement, on compte les lancements de l'HEURE PRÉCÉDENTE contenant le même mot,
    et on compare au rythme habituel de ce mot sur les 7 JOURS d'avant (hors dernière heure) ;
  - le mot est « en vague » si au moins MIN_RECENT lancements l'ont utilisé dans l'heure, et au moins
    RATIO fois plus que d'habitude ;
  - on compare ensuite graduation, rugs et hausse maximale entre tokens « en vague » et les autres,
    selon le rang dans la vague (début, milieu, fin).
Les noms de tokens sont du texte écrit par leurs créateurs : on ne fait que compter des mots.

Données : loopholetape, "pump.fun launches with outcomes", 2026, CC BY 4.0,
https://huggingface.co/datasets/loopholetape/pumpfun-launches
Usage :  .venv/bin/python -m rugtrack.narratives
"""
import argparse
import json
from pathlib import Path

import duckdb

from .grad_backtest import POOLS, SPLIT
from .hf_analysis import DEFAULT_GLOB

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "data" / "narratives_report.json"
MIN_RECENT = 10
RATIO = 10.0
BASE_DAYS = 7
# Mots trop génériques pour signaler un thème
STOPWORDS = ["coin", "token", "pump", "meme", "official", "solana", "the", "this", "that", "with",
             "inu", "moon", "king", "baby", "fair", "launch", "first", "real", "just", "classic"]


def connect(glob=DEFAULT_GLOB, pools=POOLS, min_recent=MIN_RECENT, ratio=RATIO, base_days=BASE_DAYS):
    con = duckdb.connect()
    stop = ", ".join(f"'{w}'" for w in STOPWORDS)
    con.execute(f"""
      CREATE TEMP TABLE l AS
      SELECT mint, t0, rugged, graduated, LEAST(peak_rs, 85.1) AS peak_rs, f10_rs, create_lag_s, name, symbol
      FROM read_parquet('{glob}')
      WHERE quote_asset = 'sol' AND mayhem = 0 AND rugged IS NOT NULL""")
    con.execute(f"""
      CREATE TEMP TABLE w AS
      SELECT DISTINCT mint, t0, word FROM (
        SELECT mint, t0, UNNEST(regexp_extract_all(lower(coalesce(name, '') || ' ' || coalesce(symbol, '')), '[a-z]{{4,}}')) AS word
        FROM l) WHERE word NOT IN ({stop})""")
    con.execute(f"""
      CREATE TEMP TABLE ws AS
      SELECT mint, t0, word,
        COUNT(*) OVER (PARTITION BY word ORDER BY t0 RANGE BETWEEN 3600 PRECEDING AND CURRENT ROW) - 1 AS recent,
        COUNT(*) OVER (PARTITION BY word ORDER BY t0 RANGE BETWEEN {base_days * 86400} PRECEDING AND 3600 PRECEDING) AS base
      FROM w""")
    start = con.execute("SELECT MIN(t0) FROM l").fetchone()[0]
    # Une ligne par lancement : son rang dans la vague la plus forte en cours (0 = hors vague)
    con.execute(f"""
      CREATE TEMP TABLE nl AS
      SELECT l.*, coalesce(v.recent, 0) AS wave_rank, v.word AS wave_word,
             POW((30 + l.peak_rs) / (30 + l.f10_rs), 2) AS upside,
             p.price_ratio_30m AS post_grad_30m
      FROM l
      LEFT JOIN (
        SELECT mint, arg_max(word, recent) AS word, MAX(recent) AS recent FROM ws
        WHERE recent >= {min_recent} AND recent >= {ratio} * (base / ({base_days} * 24.0 - 1) + 0.1)
        GROUP BY mint) v USING (mint)
      LEFT JOIN read_parquet('{pools}') p ON p.mint = l.mint AND p.open_reserve_lam >= 50e9
      WHERE l.t0 >= {start} + {base_days * 86400}""")
    return con


def q(con, sql):
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


GROUP = """CASE WHEN wave_rank = 0 THEN '1. hors vague' WHEN wave_rank < 30 THEN '2. début de vague (10-29)'
                WHEN wave_rank < 100 THEN '3. milieu de vague (30-99)' ELSE '4. fin de vague (100+)' END"""
UPSIDE_OK = "f10_rs IS NOT NULL AND peak_rs IS NOT NULL AND (create_lag_s IS NULL OR create_lag_s <= 1)"


def report(con):
    stats = lambda where="TRUE": q(con, f"""
      SELECT {GROUP} AS grp, COUNT(*) AS launches, AVG(graduated) AS grad_rate, AVG(rugged) AS rug_rate,
             MEDIAN(CASE WHEN {UPSIDE_OK} THEN upside END) AS median_upside,
             AVG(CASE WHEN {UPSIDE_OK} THEN (upside >= 1.5)::INT END) AS share_upside_1_5,
             MEDIAN(post_grad_30m) AS median_post_grad_30m, COUNT(post_grad_30m) AS pools
      FROM nl WHERE {where} GROUP BY 1 ORDER BY 1""")
    return {
        "params": {"min_recent": MIN_RECENT, "ratio": RATIO, "base_days": BASE_DAYS},
        "all": stats(), "train": stats(f"t0 < {SPLIT}"), "test": stats(f"t0 >= {SPLIT}"),
        "top_waves": q(con, """
          SELECT wave_word AS word, COUNT(*) AS launches, MIN(t0) AS first_t0, AVG(graduated) AS grad_rate,
                 AVG(rugged) AS rug_rate
          FROM nl WHERE wave_rank > 0 GROUP BY 1 ORDER BY launches DESC LIMIT 20"""),
    }


def print_report(r):
    pct = lambda x: "-" if x is None else f"{x:.1%}"
    for key, title in (("all", "Toute la période"), ("train", "Avant le 16 octobre"), ("test", "Après le 16 octobre")):
        print(f"== {title}")
        for g in r[key]:
            mu = "-" if g["median_upside"] is None else f"x{g['median_upside']:.2f}"
            pg = "-" if g["median_post_grad_30m"] is None else f"x{g['median_post_grad_30m']:.3f}"
            print(f"   {g['grp']:28} {g['launches']:>9,} lanc. | graduation {pct(g['grad_rate']):>6} | rug {pct(g['rug_rate']):>6} | "
                  f"hausse max médiane {mu} | pic >= x1,5 {pct(g['share_upside_1_5']):>6} | "
                  f"après graduation, prix à 30 min médian {pg} ({g['pools']} pools)".replace(",", " "))
    print("== Vagues les plus importantes (mot, lancements pendant la vague)")
    from datetime import datetime, timezone
    for w in r["top_waves"]:
        d = datetime.fromtimestamp(w["first_t0"], timezone.utc).strftime("%d/%m %Hh")
        print(f"   {w['word'][:20]:20} {w['launches']:>6} lanc. (dès le {d}) | graduation {pct(w['grad_rate'])} | rug {pct(w['rug_rate'])}")


def main():
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    r = report(connect())
    REPORT.write_text(json.dumps(r, indent=1, default=float))
    print_report(r)
    print(f"\nRapport complet : {REPORT}")


if __name__ == "__main__":
    main()
