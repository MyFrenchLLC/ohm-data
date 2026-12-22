#!/usr/bin/env python3
"""Fichier commun de l'appli Ohm.

Récupère une fois par heure, pour les 31 pays de l'appli, les réponses d'Energy-Charts
(production, part renouvelable, prix CC BY) et les range dans un seul fichier, ohm.json.
L'appli télécharge ce fichier au lieu de faire elle-même ~120 appels limités à 2 par minute.

Données : Energy-Charts.info (Fraunhofer ISE), CC BY 4.0.
Prix : Bundesnetzagentur | SMARD.de, CC BY 4.0 (seulement les zones publiées sous cette licence).

Usage : python3 make_feed.py SORTIE.json [ANCIEN.json ou URL]
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

BASE = "https://api.energy-charts.info/v2/"
UA = "ohm-data-feed/1.0 (+https://github.com/MyFrenchLLC/ohm-data)"

COUNTRIES = ("at ba be bg ch cz de dk ee es fi fr gr hr hu ie it lt lu lv me mk "
             "nl no pl pt ro rs se si sk").split()
# zones de prix sous licence CC BY 4.0 utilisées par l'appli
ZONES = "AT BE CH CZ DE-LU DK2 FR HU IT-North NL NO2 PL SE4 SI".split()

# limites d'Energy-Charts par point d'accès : (rafale, appels par minute)
LIMITS = {"public_power": (4, 2), "signal": (40, 20), "price": (2, 2), "price_next_day": (2, 2)}

# une réponse de l'ancien fichier sert encore si la nouvelle échoue et qu'elle a moins de 3 h
KEEP = 3 * 3600


def now():
    return datetime.now(timezone.utc)


def fetch(path, tries=4):
    """Corps JSON de la réponse, None s'il n'y a pas de données. Lève une erreur sinon."""
    for k in range(tries):
        req = urllib.request.Request(BASE + path, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                if r.status == 204:
                    return None
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (404, 204):
                return None
            if e.code == 429:
                wait = int(e.headers.get("Retry-After") or 60)
                print(f"  429 {path}, pause {wait}s", flush=True)
                time.sleep(min(wait, 120) + 1)
                continue
            if k == tries - 1:
                raise
        except Exception:
            if k == tries - 1:
                raise
        time.sleep(10 * (k + 1))
    raise RuntimeError("trop d'essais")


def load_old(src):
    if not src:
        return {}
    try:
        if src.startswith("http"):
            req = urllib.request.Request(src, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8")).get("r", {})
        with open(src, encoding="utf-8") as f:
            return json.load(f).get("r", {})
    except Exception as e:
        print("ancien fichier illisible :", e, flush=True)
        return {}


def run_endpoint(endpoint, paths, out, old):
    burst, per_min = LIMITS[endpoint]
    gap = 60.0 / per_min + 1  # une marge d'une seconde
    for i, path in enumerate(paths):
        if i >= burst - 1:
            time.sleep(gap)
        t = now()
        try:
            body = fetch(path)
            out[path] = {"t": t.isoformat(timespec="seconds"), "b": body}
            print(f"ok {path}", flush=True)
        except Exception as e:
            prev = old.get(path)
            if prev and (t - datetime.fromisoformat(prev["t"])).total_seconds() < KEEP:
                out[path] = prev
            print(f"ÉCHEC {path}: {e}", flush=True)


def main():
    dest = sys.argv[1]
    old = load_old(sys.argv[2] if len(sys.argv) > 2 else None)
    jobs = {
        "public_power": [f"public_power?country={c}" for c in COUNTRIES],
        "signal": [f"signal?country={c}" for c in COUNTRIES],
        "price": [f"price?bzn={z}" for z in ZONES],
        "price_next_day": [f"price_next_day?bzn={z}" for z in ZONES],
    }
    out = {}
    threads = [threading.Thread(target=run_endpoint, args=(e, p, out, old)) for e, p in jobs.items()]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    total = sum(len(p) for p in jobs.values())
    print(f"{len(out)}/{total} réponses", flush=True)
    if len(out) < total // 2:
        sys.exit("trop d'échecs, on garde l'ancien fichier")
    feed = {
        "v": 1,
        "t": now().isoformat(timespec="seconds"),
        "source": "Energy-Charts.info (Fraunhofer ISE), CC BY 4.0; prices: Bundesnetzagentur | SMARD.de, CC BY 4.0",
        "r": {k: out[k] for k in sorted(out)},
    }
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
