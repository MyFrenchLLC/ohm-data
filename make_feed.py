#!/usr/bin/env python3
"""Fichier commun de l'appli Ohm.

Récupère une fois par heure, pour les 31 pays de l'appli, les réponses d'Energy-Charts
(production, part renouvelable, prix CC BY) et les range dans un seul fichier, ohm.json.
L'appli télécharge ce fichier au lieu de faire elle-même ~120 appels limités à 2 par minute.

Données : Energy-Charts.info (Fraunhofer ISE), CC BY 4.0.
Prix : Bundesnetzagentur | SMARD.de, CC BY 4.0 (seulement les zones publiées sous cette licence).

Depuis Ohm 2.0, le fichier contient aussi :
  « d » : le résumé de chaque journée de chaque pays (40 jours), pour la semaine et les records ;
  « x » : les échanges entre pays voisins en ce moment (GW), si Energy-Charts les publie.

Usage : python3 make_feed.py SORTIE.json [ANCIEN.json ou URL]
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://api.energy-charts.info/v2/"
UA = "ohm-data-feed/1.0 (+https://github.com/MyFrenchLLC/ohm-data)"

COUNTRIES = ("at ba be bg ch cz de dk ee es fi fr gr hr hu ie it lt lu lv me mk "
             "nl no pl pt ro rs se si sk").split()
# zones de prix sous licence CC BY 4.0 utilisées par l'appli
ZONES = "AT BE CH CZ DE-LU DK2 FR HU IT-North NL NO2 PL SE4 SI".split()

# limites d'Energy-Charts par point d'accès : (rafale, appels par minute)
LIMITS = {"public_power": (4, 2), "signal": (40, 20), "price": (2, 2), "price_next_day": (2, 2), "cbpf": (4, 2)}

# facteurs d'émission sur le cycle de vie (g CO2eq/kWh, GIEC AR5), les mêmes que dans l'appli
EMISSION = {
    "nuclear": 12, "wind_onshore": 11, "wind_offshore": 12, "solar": 45,
    "hydro_run_of_river": 24, "hydro_water_reservoir": 24, "hydro_pumped_storage": 24,
    "biomass": 230, "geothermal": 38, "waste": 330,
    "fossil_gas": 490, "fossil_coal_derived_gas": 490, "fossil_oil": 650,
    "fossil_hard_coal": 820, "fossil_brown_coal_lignite": 1054, "fossil_oil_shale": 1050,
    "others": 700, "battery": 0,
}

# noms anglais des pays dans les réponses d'échanges → codes de l'appli
NAMES = {
    "austria": "at", "bosnia and herzegovina": "ba", "bosnia-herzegovina": "ba", "belgium": "be", "bulgaria": "bg",
    "switzerland": "ch", "czech republic": "cz", "czechia": "cz", "germany": "de", "denmark": "dk", "estonia": "ee",
    "spain": "es", "finland": "fi", "france": "fr", "greece": "gr", "croatia": "hr", "hungary": "hu", "ireland": "ie",
    "italy": "it", "lithuania": "lt", "luxembourg": "lu", "latvia": "lv", "montenegro": "me", "north macedonia": "mk",
    "macedonia": "mk", "netherlands": "nl", "norway": "no", "poland": "pl", "portugal": "pt", "romania": "ro",
    "serbia": "rs", "sweden": "se", "slovenia": "si", "slovakia": "sk",
}

# Sens des échanges dans la réponse d'Energy-Charts : vrai si une valeur positive est une importation.
# (dans public_power, « cross_border_electricity_trading » est négatif pour un pays exportateur)
IMPORT_POSITIVE = True
KEEP_DAYS = 40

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
            if e.code == 503 and DOWN.is_set():
                raise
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


DOWN = threading.Event()


def source_up():
    """Energy-Charts répond-il ? Trois essais en deux minutes, sinon on abandonne vite."""
    for k in range(3):
        try:
            req = urllib.request.Request(BASE + "signal?country=de", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=40) as r:
                r.read()
                return True
        except urllib.error.HTTPError as e:
            if e.code not in (500, 502, 503, 504):
                return True
            print(f"source : HTTP {e.code}", flush=True)
        except Exception as e:
            print(f"source : {e}", flush=True)
        time.sleep(40)
    return False


def load_old(src):
    if not src:
        return {}
    try:
        if src.startswith("http"):
            req = urllib.request.Request(src, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        with open(src, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print("ancien fichier illisible :", e, flush=True)
        return {}


def hourly(rows, pick):
    """Moyenne heure par heure (heure locale lue dans l'horodatage)."""
    acc = {}
    for r in rows:
        v = pick(r.get("values") or {})
        if v is None:
            continue
        h = int(r["timestamp"][11:13])
        acc.setdefault(h, []).append(v)
    return {h: sum(v) / len(v) for h, v in acc.items()}


def mix(values):
    """(CO2 g/kWh, part de l'éolien %) d'un pas de temps, ou None."""
    total = co2 = wind = 0.0
    for k, v in values.items():
        f = EMISSION.get(k)
        if f is None or v is None or v <= 0:
            continue
        total += v
        co2 += v * f
        if k.startswith("wind"):
            wind += v
    return None if total <= 0 else (co2 / total, 100 * wind / total)


def summarize(power, signal):
    """Résumé de la journée d'un pays : (date, {s, c, ch, cm, wh, wm})."""
    rows = (power or {}).get("data") or []
    srows = (signal or {}).get("data") or []
    first = (rows or srows or [None])[0]
    if not first:
        return None
    date = first["timestamp"][:10]
    out = {}
    share = hourly(srows, lambda v: v.get("share"))
    if share:
        out["s"] = round(sum(share.values()) / len(share), 1)
    co2 = hourly(rows, lambda v: (mix(v) or (None,))[0])
    if co2:
        out["c"] = round(sum(co2.values()) / len(co2))
        h = min(co2, key=co2.get)
        out["ch"], out["cm"] = h, round(co2[h])
    wind = hourly(rows, lambda v: (mix(v) or (None, None))[1])
    if wind:
        h = max(wind, key=wind.get)
        out["wh"], out["wm"] = h, round(wind[h], 1)
    return (date, out) if out else None


def days(results, old_days):
    """Journées : celles de l'ancien fichier, plus aujourd'hui (et hier tant qu'il se termine)."""
    d = {c: dict(v) for c, v in (old_days or {}).items() if isinstance(v, dict)}
    for c in COUNTRIES:
        p = results.get(f"public_power?country={c}", {}).get("b")
        s = results.get(f"signal?country={c}", {}).get("b")
        r = summarize(p, s)
        if r:
            d.setdefault(c, {})[r[0]] = r[1]
    limit = (now() - timedelta(days=KEEP_DAYS)).date().isoformat()
    for c in d:
        d[c] = {k: v for k, v in sorted(d[c].items()) if k >= limit}
    return d


def last_values(body):
    """Dernières valeurs non vides d'une réponse d'échanges, quel que soit son format : {nom: GW}."""
    if not isinstance(body, dict):
        return {}
    if isinstance(body.get("data"), list):  # format v2 : lignes horodatées
        out = {}
        for row in body["data"]:
            for k, v in (row.get("values") or {}).items():
                if v is not None:
                    out[k] = v
        unit = (body.get("unit") or "GW").upper()
        return {k: v / 1000 if unit == "MW" else v for k, v in out.items()}
    if isinstance(body.get("countries"), list):  # format v1 : séries par pays
        out = {}
        for s in body["countries"]:
            vals = [v for v in (s.get("data") or []) if v is not None]
            if vals:
                out[s.get("name", "")] = vals[-1]
        return out
    return {}


def flows(results):
    """Échanges en ce moment : {pays: {voisin: GW envoyés (négatif = reçus)}}."""
    out = {}
    for c in COUNTRIES:
        body = results.get(f"cbpf?country={c}", {}).get("b")
        m = {}
        for name, gw in last_values(body).items():
            code = NAMES.get(name.lower().strip())
            if code and code != c and isinstance(gw, (int, float)):
                m[code] = round(-gw if IMPORT_POSITIVE else gw, 2)
        if m:
            out[c] = m
    return out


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
    old_feed = load_old(sys.argv[2] if len(sys.argv) > 2 else None)
    old = old_feed.get("r", {})
    if not source_up():
        # panne d'Energy-Charts : on garde le fichier publié, il reste lisible par l'appli
        sys.exit("Energy-Charts ne répond pas, on garde l'ancien fichier")
    DOWN.set()  # à partir d'ici, une erreur 503 n'est plus réessayée 4 fois
    jobs = {
        "public_power": [f"public_power?country={c}" for c in COUNTRIES],
        "signal": [f"signal?country={c}" for c in COUNTRIES],
        "price": [f"price?bzn={z}" for z in ZONES],
        "price_next_day": [f"price_next_day?bzn={z}" for z in ZONES],
        "cbpf": [f"cbpf?country={c}" for c in COUNTRIES],
    }
    out = {}
    threads = [threading.Thread(target=run_endpoint, args=(e, p, out, old)) for e, p in jobs.items()]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    cb = {k: out.pop(k) for k in [k for k in out if k.startswith("cbpf")]}
    total = sum(len(p) for e, p in jobs.items() if e != "cbpf")
    print(f"{len(out)}/{total} réponses, {sum(1 for v in cb.values() if v.get('b'))} échanges", flush=True)
    if len(out) < total // 2:
        sys.exit("trop d'échecs, on garde l'ancien fichier")
    feed = {
        "v": 1,
        "t": now().isoformat(timespec="seconds"),
        "source": "Energy-Charts.info (Fraunhofer ISE), CC BY 4.0; prices: Bundesnetzagentur | SMARD.de, CC BY 4.0",
        "r": {k: out[k] for k in sorted(out)},
        "d": days(out, old_feed.get("d")),
    }
    f = flows(cb)
    if f:
        feed["x"] = {"t": now().isoformat(timespec="seconds"), "f": f}
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
