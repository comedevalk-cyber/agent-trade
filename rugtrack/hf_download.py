"""Télécharge la partie `launches` du jeu de données public « pump.fun launches with outcomes »
(loopholetape, Hugging Face, CC BY 4.0) et vérifie l'empreinte sha256 de chaque fichier.

Citation : loopholetape, "pump.fun launches with outcomes", 2026,
https://huggingface.co/datasets/loopholetape/pumpfun-launches

Usage :  .venv/bin/python -m rugtrack.hf_download [--subset launches]
Les fichiers vont dans data/hf/<subset>/ (exclu de git). Les fichiers déjà présents et valides sont sautés.
"""
import argparse
import hashlib
import urllib.request
from pathlib import Path

REPO = "loopholetape/pumpfun-launches"
BASE = f"https://huggingface.co/datasets/{REPO}"
DEST = Path(__file__).resolve().parent.parent / "data" / "hf"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "agent-trade/0.1"})
    return urllib.request.urlopen(req, timeout=60)


def manifest(subset: str) -> list[tuple[str, int, str]]:
    """(chemin, octets, sha256) de chaque fichier du sous-ensemble, via l'API de Hugging Face."""
    import json
    tree = json.load(_get(f"https://huggingface.co/api/datasets/{REPO}/tree/main/data/{subset}"))
    return sorted((f["path"], f["size"], f["lfs"]["oid"]) for f in tree
                  if f.get("type") == "file" and f["path"].endswith(".parquet") and f.get("lfs"))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(subset="launches"):
    files = manifest(subset)
    if not files:
        raise SystemExit("Aucun fichier trouvé dans la carte du jeu de données.")
    out = DEST / subset
    out.mkdir(parents=True, exist_ok=True)
    total = sum(b for _, b, _ in files)
    print(f"{len(files)} fichiers, {total / 1e6:.0f} Mo -> {out}")
    bad = []
    for path, size, digest in files:
        target = out / Path(path).name
        if target.exists() and target.stat().st_size == size and sha256(target) == digest:
            continue
        tmp = target.with_suffix(".part")
        with _get(f"{BASE}/resolve/main/{path}") as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        if sha256(tmp) != digest:
            tmp.unlink()
            bad.append(path)
            print(f"  empreinte invalide, fichier rejeté : {path}")
            continue
        tmp.rename(target)
        print(f"  ok {target.name} ({size / 1e6:.1f} Mo)")
    print("Terminé." if not bad else f"Terminé avec {len(bad)} fichier(s) rejeté(s).")
    return out, bad


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--subset", default="launches")
    download(p.parse_args().subset)
