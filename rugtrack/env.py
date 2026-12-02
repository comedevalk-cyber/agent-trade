"""Clés d'API lues dans le fichier .env à la racine du projet (ignoré par git).

Format : une ligne par clé, par exemple
    ANTHROPIC_API_KEY=sk-ant-...
    HELIUS_API_KEY=...
Le fichier est relu à chaque appel : une clé ajoutée est prise en compte sans redémarrer les processus.
Une variable déjà définie dans l'environnement est prioritaire.
"""
import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load(path=ENV_FILE):
    """Lit le fichier .env ; renvoie {clé: valeur} (sans exposer les valeurs ailleurs)."""
    out = {}
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip().strip('"').strip("'")
        if k and v:
            out[k] = v
    return out


def get(name, path=ENV_FILE):
    """Valeur d'une clé : environnement d'abord, sinon fichier .env, sinon None."""
    return os.environ.get(name) or load(path).get(name)
