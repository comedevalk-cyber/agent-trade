# Agent Trade

[![Tests](https://github.com/comedevalk-cyber/agent-trade/actions/workflows/tests.yml/badge.svg)](https://github.com/comedevalk-cyber/agent-trade/actions/workflows/tests.yml)

Outils de recherche et de backtest pour les memecoins Solana (pump.fun) et le Bitcoin.
Rien ici n'envoie de transaction : on collecte, on analyse et on backteste.

| Module | Rôle |
|---|---|
| `rugtrack.collector` | Collecte en temps réel des tokens pump.fun et de leurs trades (PumpPortal), avec un suivi en deux phases pour limiter le coût |
| `rugtrack.analyze` | Détection des rugs et profil des créateurs : lanceurs en série, ruggers récidivistes, délai avant dump |
| `rugtrack.backtest` | Stratégie **ruggers** : entrer juste après le lancement d'un rugger récidiviste et sortir avant son dump |
| `rugtrack.survivors` | Stratégie **survivants** : acheter les tokens qui tiennent leurs premières minutes, avec take-profit, stop et stop suiveur |
| `rugtrack.market` | Relevé en direct des memecoins Solana promus sur DexScreener, avec des signaux de risque (mort, liquidité faible, volume suspect) |
| `rugtrack.paper` | Simulation en argent fictif : règles d'entrée et de sortie appliquées toutes les 15 s aux prix en direct, frais compris |
| `rugtrack.btc` | Bitcoin : données Kraken, six stratégies backtestées (tendance, ciblage de volatilité, RSI…), DCA, funding |
| `rugtrack.dashboard` | Interface web locale qui réunit tout (http://localhost:8765) |

Tous les backtests sont *walk-forward* : ils n'utilisent jamais d'information future. Frais, slippage et
coûts de transaction sont déduits.

## Installation

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

## Interface

```bash
.venv/bin/python -m rugtrack.dashboard   # puis http://localhost:8765
```

L'interface a six onglets :
- **Vue d'ensemble** : état du collecteur, BTC, funding, derniers tokens.
- **Marché** : memecoins Solana promus sur DexScreener, avec leurs signaux de risque, un tri par colonne et l'option de masquer les tokens morts.
- **Simulation** : trading en argent fictif (100 €) sur les memecoins du relevé, avec le capital, les positions et les trades.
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

## 5. Données historiques gratuites (loopholetape, Hugging Face)

```bash
.venv/bin/python -m rugtrack.hf_download     # 51 fichiers, 335 Mo, empreintes sha256 vérifiées -> data/hf/
.venv/bin/python -m rugtrack.hf_analysis     # profil walk-forward des créateurs -> data/hf_report.json
```

Le jeu de données couvre 2,3 millions de lancements pump.fun, du 27 septembre au 16 novembre 2026. Pour chacun, il indique s'il y a eu un rug, après combien de secondes, la graduation, et les réserves de la courbe.
Citation : loopholetape, « pump.fun launches with outcomes », 2026, CC BY 4.0, https://huggingface.co/datasets/loopholetape/pumpfun-launches

**Résultats (lancements classiques cotés en SOL)**
- 62 % des lancements sont rug, avec un délai médian de 29 s. Pour les lancements en mode mayhem, c'est 90 %.
- **L'historique d'un créateur prédit très bien le rug.** Un créateur ayant au moins 10 lancements passés, dont au moins 90 % de rugs, rug à 97 %. Un créateur ayant le même historique mais moins de 50 % de rugs ne rug qu'à 10 %.
- **Mais la stratégie « suivre les ruggers » n'a presque pas de marge.** Les ruggers récidivistes connus représentent 361 211 lancements. Si on achète dans les 10 premières secondes et qu'on revend *exactement au pic* (borne haute), le multiple médian n'est que de x1,06 (p75 x1,29). Le trajet aller-retour coûte environ 8 à 9 % en frais et slippage.
- **Les ruggers « à minuterie »** (même délai à chaque rug) changent de wallet tous les 3 lancements environ, et leurs tokens ne montent pas (multiple médian x1,00).
- **Les créateurs « fiables »** ne rug presque jamais, mais leurs tokens ne bougent pas non plus. Les vrais pumps viennent surtout de créateurs inconnus (p90 x1,62, 4,9 % de graduation).

**Conclusion** : l'historique d'un créateur est un excellent filtre *défensif*, c'est-à-dire une liste noire. Il ne donne pas d'avantage *offensif*.

## 5 bis. Backtest après graduation

```bash
.venv/bin/python -m rugtrack.hf_download --subset graduation_pools
.venv/bin/python -m rugtrack.grad_backtest
```

Ce backtest porte sur 31 855 pools PumpSwap ouverts après une graduation, avec 140 variantes. Le choix de la meilleure variante se fait sur la période avant le 16 octobre, puis elle est jugée sur la période d'après.
- **Les pools s'effondrent** : 30 minutes après l'ouverture, le prix médian est à ×0,02, et 43 % des tokens ne valent plus que 1 % de leur prix d'ouverture ou moins. Mais le pic médian est de ×1,65.
- **« Objectif + stop suiveur » semble gagnant** (environ +35 % sur les deux périodes), mais seulement avec des hypothèses très favorables : achat au **tout premier trade** du pool, et stop exécuté exactement à son niveau.
- **Ce résultat ne tient pas.** Si les chutes brutales sont vendues à 10 % du prix d'ouverture, et si l'achat se fait **10 % plus cher** que le premier trade, l'espérance de gain devient négative (−5 %). À +25 %, elle tombe à −17 %.
- **Limite des données** : les pics sont estimés à partir des réserves du pool, que les ajouts de liquidité faussent. Réserves et prix ne concordent que sur 31 % des pools, donc les multiples sont plafonnés à ×5.

**Conclusion** : il n'y a d'avantage que pour les bots qui achètent au premier trade.

## 5 ter. Thèmes d'actualité (« narratives »)

```bash
.venv/bin/python -m rugtrack.narratives
```

Un mot est « en vague » quand il apparaît soudain dans les noms des nouveaux tokens : au moins 10 fois dans l'heure, et 10 fois plus que son rythme des 7 jours précédents. Le calcul n'utilise jamais d'information future.
Résultats sur 926 840 lancements classiques, stables avant et après le 16 octobre :
- **Les tokens « en vague » graduent moins souvent** : 1,3 % en début de vague, 0,7 % en fin de vague, contre 3,1 % hors vague. Ils montent aussi moins : 8 % atteignent ×1,5, contre 12 % hors vague.
- **Beaucoup de vagues sont du spam de bots** (des milliers de lancements avec le même mot, que personne n'achète). Les vagues « organiques » (quantum, elon, kimchi…) font à peine mieux.
- **Rugs et hausses vont ensemble.** Les créateurs sans rugs passés lancent des tokens qui ne bougent pas : 1 à 2 % atteignent ×1,5. Les tokens qui montent sont ceux des créateurs à risque. Le meilleur groupe reste celui des créateurs inconnus hors vague (5,6 % de graduation), mais 60 % de leurs tokens sont rug.

## 6. Simulation en argent fictif

```bash
.venv/bin/python -m rugtrack.paper            # un passage toutes les 15 s, Ctrl+C pour arrêter
```

On peut aussi utiliser l'onglet **Simulation** de l'interface (Démarrer / Arrêter / Repartir de 100 €).
La simulation part de 100 € fictifs et applique des règles précises aux prix DexScreener en direct. Aucune transaction réelle n'est envoyée.
- **Entrée** : le token a un pool d'au moins 10 k$ (soit 10 % du mcap ou plus), a entre 1 h et 72 h, monte sur 1 h, et n'a ni signal « mort » ni « volume suspect ».
- **Taille** : 10 % du capital par position, 10 positions au plus.
- **Sortie** : objectif x2, stop −30 %, stop suiveur, token mort, ou 24 h maximum.
- **Coûts** : 0,3 % de frais et 1 % de slippage par côté.

**Deuxième stratégie, « pic de volume »** (`--strategy volume`). Elle s'inspire de l'idée VOLUME_CLIMAX publiée par parasol.so, la seule de leurs 8 stratégies à afficher un gain, avec des exécutions parfaites.
- **Entrée** : le volume des 5 dernières minutes vaut au moins 3 fois la moyenne par tranche de 5 minutes de la dernière heure, avec au moins 5 k$ échangés et un prix en hausse sur 5 minutes. Le token a au moins 30 minutes.
- **Sortie** : stop −15 %, stop suiveur −20 % une fois ×1,2 atteint, objectif ×2, ou 6 h maximum.

**Troisième stratégie, « suiveur »** (`--strategy suiveur`). Elle reprend exactement les entrées de la première, avec deux changements : le stop suiveur s'active dès ×1,2, avec un recul de 15 % (au lieu de ×1,5 et 25 %), et elle prend 20 positions de 5 % (au lieu de 10 positions de 10 %).

**Quatrième stratégie, « anti-rug »** (`--strategy antirug`). Les critères sont choisis pour éviter les rugs :
- le token existe depuis au moins 10 minutes ;
- il a gradué au moins 10 minutes après sa création ;
- il a au moins 50 k$ de volume sur 24 h.

L'âge et le temps avant graduation sont mesurés par notre collecteur, qui s'abonne gratuitement aux graduations sur PumpPortal. Seuls les tokens créés pendant que le collecteur tourne sont donc éligibles. Les sorties sont celles de « suiveur ». Chaque achat engage 10 % du capital, avec 10 positions au plus.

Le critère « 1 SOL de frais pour 50 k$ de volume » n'est pas appliqué, faute de source gratuite pour les frais payés par les traders.

Sur l'historique, une graduation après au moins 10 minutes réduit nettement les effondrements dans les 30 minutes qui suivent : 20 à 44 % de tokens morts, contre 57 à 71 % pour les graduations plus rapides. Le prix médian 30 minutes après reste toutefois sous le prix d'ouverture.

**Backtest historique de l'anti-rug** (`python -m rugtrack.antirug_backtest`), sur 31 855 graduations, dont 4 477 anti-rug. Il reprend l'entrée (graduation après au moins 10 min, achat à l'ouverture du pool) et les sorties de la simulation. Le volume 24 h et les frais ne figurent pas dans les données, et les données s'arrêtent 30 min après la graduation. L'ordre exact des prix étant inconnu, il donne trois hypothèses :

| Hypothèse | Anti-rug, par trade | Toutes graduations |
|---|---|---|
| Optimiste (pics tirés des réserves, peu crédibles) | +38 % | +41 % |
| Pessimiste (tout effondrement vendu à 10 %) | **−10 %** | −32 % |
| Prudente (prix réel à 30 min seulement) | **−21 %** | −28 % |

- **Le filtre marche** : dans les hypothèses crédibles, l'anti-rug perd nettement moins qu'une sélection au hasard (Monte-Carlo, p < 0,001), sur les deux moitiés de la période.
- **Mais il perd encore en moyenne** : entre −10 % et −21 % par trade, avec une médiane à −32 % (le stop). L'hypothèse optimiste n'est pas crédible : elle donne aussi 80 % de gagnants à un achat au hasard.
- **Un seuil plus long aide, sur les deux moitiés** : à 30 min, −11 % (prudente) et +6 % (pessimiste) ; à 60 min, −7 % et +11 %. Plusieurs seuils ont été essayés : à confirmer en simulation avant d'y croire.
- Acheter 10 % plus cher que l'ouverture coûte environ 5 points de plus par trade.

**Cinquième stratégie, « anti-rug 30 min »** (`--strategy antirug30`). Elle est identique à l'anti-rug, mais exige au moins 30 minutes entre la création et la graduation, le seuil que le backtest donne meilleur sur les deux moitiés de la période. Elle tourne à côté de l'anti-rug pour vérifier ce résultat en conditions réelles. Elle fera moins de trades.

**Sixième stratégie, « IA (Claude) »** (`--strategy ia`, [rugtrack/ai_trader.py](rugtrack/ai_trader.py)) :
- **Le principe** : toutes les 5 minutes, Claude (Opus 5.5) reçoit un instantané JSON (capital, positions, derniers trades, jusqu'à 25 tokens candidats déjà filtrés). Il répond en JSON imposé par un schéma : achats avec une conviction de 1 à 3, ventes, et un commentaire.
- **Les garde-fous restent dans le code** :
  - taille = conviction × 5 % du capital, 10 positions au plus ;
  - adresses limitées à la liste fournie ;
  - stop de sécurité à −30 %, et vente des tokens morts.
- **Sécurité** : les noms de tokens sont nettoyés, et le prompt demande de ne jamais obéir à un texte qui s'y trouverait.
- **En cas de refus du modèle** : repli automatique côté serveur (`fallbacks: "default"`), et aucun trade en cas d'échec.
- **Clé** : ajoutez la ligne `ANTHROPIC_API_KEY=...` dans le fichier `.env` à la racine du projet (ignoré par git). Elle est relue à chaque décision, sans redémarrage. Une variable d'environnement du même nom est prioritaire.
- **Coût indicatif** : environ 0,03 à 0,05 $ par décision, soit 10 à 15 $ par jour à une décision toutes les 5 minutes. Le coût réel est affiché dans l'onglet.

L'onglet Simulation compare les stratégies côte à côte.

L'état est enregistré dans `data/paper.json` (et `data/paper_volume.json` pour la deuxième stratégie). Les règles se modifient dans `STRATEGIES` ([rugtrack/paper.py](rugtrack/paper.py)).

## 7. Analyse statistique et Monte-Carlo

```bash
.venv/bin/python -m rugtrack.montecarlo --strategy momentum --runs 10000
```

À partir des rendements par trade d'une simulation, le module calcule :
- **l'intervalle de confiance à 95 % de l'espérance par trade.** C'est le théorème central limite : l'erreur type vaut σ/√n.
- **le nombre de trades nécessaire** pour détecter une espérance donnée.
- **un Monte-Carlo par bootstrap** : des milliers de suites de trades tirés au hasard parmi les trades observés, en réinvestissant 10 % du capital à chaque trade. On en tire la distribution du capital final, la probabilité de finir gagnant et celle de perdre la moitié du capital.

## 8. Recherche d'un million de stratégies

```bash
.venv/bin/python -m rugtrack.strategy_search --n 1000000 --null-runs 20
```

Le module tire au hasard un million de stratégies : une plage sur 5 critères connus à l'achat, combinée à l'une des 12 sorties possibles. Il les évalue sur 31 418 pools après graduation, avec des hypothèses réalistes (achat 10 % au-dessus du premier trade, chutes brutales comptées).
- **Garde-fous** : le classement se fait sur la période avant le 16 octobre, et le jugement sur celle d'après. Un Monte-Carlo « sans signal » (rendements mélangés, 20 recherches) mesure ce que le hasard seul produit.
- **Résultat brut** : les meilleures stratégies (« objectif ×3 + stop suiveur ») tiennent sur la période de test (+20 à +60 %) et battent le hasard (+24 à +32 %).
- **Mais le contrôle de mesure les invalide.** Leurs filtres sélectionnent des pools où la mesure par les réserves est la moins fiable (11 % de pools fiables). Il ne reste que 4 à 9 pools fiables par stratégie, et les mêmes tokens gardés 30 minutes au prix réel font **pire** que la moyenne (−40 à −53 %, contre −36 %).

**Conclusion** : la recherche exploite surtout une erreur de mesure des pics. Pour trancher, il faudrait les vrais prix trade par trade de chaque pool.

## 9. Agent de recherche multi-crypto

```bash
.venv/bin/python -m rugtrack.research --assets 40          # un passage
.venv/bin/python -m rugtrack.research --loop               # un passage par jour (ou bouton dans l'onglet Recherche)
```

L'agent récupère les 40 cryptos cotées en USD les plus échangées sur Kraken (API publique, environ 720 jours de bougies journalières). Il teste 7 familles de modèles, avec plusieurs réglages chacune :
- tendance ;
- croisement de moyennes ;
- momentum ;
- cassure ;
- retour à la moyenne (RSI) ;
- momentum relatif (les K meilleures cryptos de la semaine) ;
- régression logistique ré-entraînée chaque mois sur le passé seulement.

Garde-fous :
- chaque modèle décide à la clôture et prend position le lendemain ;
- frais Kraken et slippage de 0,31 % par changement de position ;
- réglage choisi sur la 1re moitié de l'historique, jugé sur la 2e ;
- Monte-Carlo : les positions sont décalées au hasard dans le temps, pour mesurer le meilleur Sharpe que le hasard atteint en testant autant de modèles.

Le rapport (`data/research_report.json`) alimente l'onglet **Recherche**.

Limites :
- les 40 cryptos sont choisies selon leur volume **actuel**. C'est un biais du survivant : les cryptos disparues ne sont pas testées ;
- l'historique est court (environ 2 ans) ;
- un seul découpage apprentissage / test.

## 10. Critère des frais via la blockchain

[rugtrack/fees.py](rugtrack/fees.py) lit les dernières transactions d'un pool PumpSwap sur Solana. Il additionne les frais (frais de transaction, priorité, pourboires Jito) et le volume (variation de la réserve de SOL du pool), pour calculer les SOL de frais payés pour 50 k$ de volume. La stratégie anti-rug exige au moins 1 SOL.

Mettez une clé Helius gratuite dans `HELIUS_API_KEY`, dans l'environnement ou dans le fichier `.env`. Sans clé, le RPC public est utilisé, mais il est très lent (environ 15 s par transaction).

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
