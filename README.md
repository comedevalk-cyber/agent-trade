# Agent Trade

Outils de recherche et de backtest pour les memecoins Solana (pump.fun) et le Bitcoin.
Rien ici n'envoie de transaction : on collecte, on analyse et on backteste.

| Module | Rôle |
|---|---|
| `rugtrack.collector` | Collecte en temps réel des tokens pump.fun et de leurs trades (PumpPortal), avec un suivi en deux phases pour limiter le coût |
| `rugtrack.analyze` | Détection des rugs et profil des créateurs : lanceurs en série, ruggers récidivistes, délai avant dump |
| `rugtrack.backtest` | Stratégie **ruggers** : entrer juste après le lancement d'un rugger récidiviste et sortir avant son dump |
| `rugtrack.survivors` | Stratégie **survivants** : acheter les tokens qui tiennent leurs premières minutes, avec take-profit, stop et stop suiveur |
| `rugtrack.market` | Relevé en direct des memecoins Solana promus sur DexScreener, avec des signaux de risque (mort, liquidité faible, volume suspect) |
| `rugtrack.btc` | Bitcoin : données Kraken, six stratégies backtestées (tendance, ciblage de volatilité, RSI…), DCA, funding |
| `rugtrack.dashboard` | Interface web locale qui réunit tout (http://localhost:8765) |

Tous les backtests sont *walk-forward* : ils n'utilisent jamais d'information future. Frais, slippage et
coûts de transaction sont déduits.

## Installation

```bash
python3 -m venv .venv && .venv/bin/pip install websockets pytest
```

## Interface

```bash
.venv/bin/python -m rugtrack.dashboard   # puis http://localhost:8765
```

L'interface a cinq onglets :
- **Vue d'ensemble** : état du collecteur, BTC, funding, derniers tokens.
- **Marché** : memecoins Solana promus sur DexScreener, avec leurs signaux de risque, un tri par colonne et l'option de masquer les tokens morts.
- **Memecoins** : démarrer ou arrêter le collecteur, créateurs en série, ruggers, backtest paramétrable.
- **Bitcoin** : six stratégies backtestées sur les données journalières Kraken, DCA, funding du perpétuel.
- **Stratégies** : synthèse des recherches, avec les sources.

Module Bitcoin seul : `.venv/bin/python -m rugtrack.btc`

## 1. Collecter

```bash
.venv/bin/python -m rugtrack.collector --minutes 30
```

- Sans clé : seules les **créations** de tokens sont enregistrées (gratuit). Ça suffit pour
  voir quels wallets lancent en série.
- Avec clé : les **trades** de chaque token sont suivis pendant `--minutes`. C'est indispensable
  pour détecter les rugs. PumpPortal demande une clé API approvisionnée d'au moins 0,02 SOL, facturée à l'usage :
  ```bash
  export PUMPPORTAL_API_KEY=...   # ne jamais committer la clé
  ```

**Suivi en deux phases**, pour limiter le coût (0,01 SOL par tranche de 10 000 messages de trades) :
1. **Tri** : chaque nouveau token est suivi pendant 3 min (`--screen-minutes`).
2. **Suivi long** : jusqu'à 30 min (`--minutes`), seulement pour les tokens qui sont dans l'un de ces cas :
   - ils ont atteint x1,2 (`--keep-mult`) avec au moins 8 acheteurs distincts (`--keep-buyers`) ;
   - leur créateur a déjà lancé un autre token.

   Les autres sont désabonnés.

La colonne `tokens.tracked_until` indique jusqu'où les trades d'un token sont complets. Le backtest
« survivants » écarte les tokens dont le suivi s'arrête trop tôt. Le journal affiche le coût estimé.

À noter : le *premier* lancement d'un futur rugger peut être écarté au tri s'il ne monte pas. Son rug
éventuel après 3 min n'est alors pas vu. Ses lancements suivants sont, eux, suivis en entier.

Les données vont dans `data/pumpfun.db` (SQLite). Il faut laisser tourner plusieurs jours
pour avoir assez de récidives.

## 2. Analyser

```bash
.venv/bin/python -m rugtrack.analyze
```

Ça affiche les créateurs qui lancent plusieurs tokens, puis (avec les trades) les ruggers récidivistes :
nombre de rugs, délai médian et minimal avant le dump, régularité (CV : plus il est bas, plus le
rugger est prévisible) et pic médian.

**Définition d'un rug** (`rugtrack/analyze.py`) : le créateur revend jusqu'à garder 20 % ou moins de son
solde maximal, et le market cap tombe sous 50 % du pic dans les 2 minutes qui suivent.

## 3. Backtester

```bash
.venv/bin/python -m rugtrack.backtest --tp 1.5 --entry-delay 2 --time-frac 0.6
```

Le backtest est *walk-forward* : un lancement n'entre dans l'historique d'un créateur que
30 min après sa création (`--known-after`), donc on n'utilise jamais d'information future.

| Paramètre | Défaut | Rôle |
|---|---|---|
| `--min-rugs` / `--min-rug-rate` | 2 / 0.7 | seuil pour considérer un créateur comme récidiviste |
| `--entry-delay` | 2 s | délai entre la création et notre achat |
| `--tp` | 1.5 | take-profit (x prix d'entrée) |
| `--time-frac` | 0.6 | sortie à 60 % du délai de dump le plus court déjà observé |
| `--reaction` | 1.5 s | latence entre la vente du dev ou d'un insider et l'exécution de notre vente |
| `--fee` / `--slippage` | 1.25 % / 3 % | par côté (frais pump.fun à revérifier) |
| `--tx-cost-sol` | 0.001 | priority fee + tip par transaction |

## 4. Stratégie « survivants » (inspirée de @claude.crypto)

```bash
.venv/bin/python -m rugtrack.survivors --tp 3 --stop 0.3 --position-frac 0.1
```

Règles du compte TikTok, rendues précises :
- **Sélection** : à T+120 s, le token a pris au moins x1,3, compte au moins 10 acheteurs distincts, et ni le dev ni les insiders n'ont vendu. Le créateur n'a aucun rug connu.
- **Taille** : 10 % du capital courant par position, 10 positions au plus en même temps.
- **Sorties** : objectif x3, stop −30 %, stop suiveur (−25 % depuis le pic une fois x1,5 atteint), vente du dev ou d'un insider, ou 25 min maximum. Chaque sortie s'exécute 1,5 s après le signal.

Le « il juge en direct » du compte, trop flou pour être reproduit, est remplacé par le stop suiveur.
Ses résultats affichés sont une simulation en argent fictif. Seul ce backtest, avec les vrais frais, dira si l'idée tient.

## Limites connues

- **Rotation des wallets** : les ruggers sérieux changent de wallet à chaque lancement. L'étape
  suivante consiste à regrouper les wallets par **source de financement** (qui a envoyé les SOL au
  créateur), ce qui demande un RPC (Helius).
- **Horodatage** : on utilise l'heure de réception locale, pas l'heure du bloc.
- **Impact de notre achat** ignoré, approché par le slippage. Sur une petite courbe, 0.2 SOL fait
  bouger le prix.
- **Concurrence** : d'autres bots copient les mêmes ruggers, et les ruggers le savent. Un historique
  rentable ne garantit rien.
- **Aspect moral et légal** : c'est du PvP. Les gains viennent des acheteurs suivants.

## Tests

```bash
.venv/bin/python -m pytest -q
```

## Licence

Distribué sous licence MIT : voir [LICENSE](LICENSE).
Ce projet sert à la recherche et au backtest. Ce n'est pas un conseil en investissement.
