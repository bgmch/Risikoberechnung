# -*- coding: utf-8 -*-
"""
Erzeugt einen Dummy-Datensatz "historische_schaeden.csv" passend zu
gebaeudestamm_dummy.csv (Verknüpfung über GebaeudeId / GebaeudeIdentifikation).

Vorgaben:
- 50 % der Gebäude sind von mindestens einem Schaden betroffen
  (Gebäude mit Status "Geplant" werden ausgenommen)
- Anzahl Schäden = 150 % der Anzahl Gebäude im Stamm
- 20 % der Schäden sind abgelehnt (IstAbgelehnt = True, Ausbezahlt = 0)
- 20 % der Schäden haben keinen Auszahlungsbetrag (beide Auszahlungsfelder leer);
  diese 20 % sind unabhängig von den abgelehnten Schäden

Alle Werte sind zufällig. Die VKFCode-Werte sind Platzhalter, keine echten VKF-Codes.

Aufruf:
    python historische_schaeden_erstellen.py
    python historische_schaeden_erstellen.py --stamm gebaeudestamm_dummy.csv --out historische_schaeden.csv
"""

import argparse
import numpy as np
import pandas as pd

parser = argparse.ArgumentParser()
parser.add_argument("--stamm", default="gebaeudestamm_dummy.csv")
parser.add_argument("--out", default="historische_schaeden.csv")
parser.add_argument("--seed", type=int, default=7)
args = parser.parse_args()

rng = np.random.default_rng(args.seed)

# ---------------------------------------------------------------------------
# Parameter
# ---------------------------------------------------------------------------
ANTEIL_BETROFFEN = 0.50
SCHAEDEN_PRO_GEBAEUDE = 1.50        # Anzahl Schäden / Anzahl Gebäude im Stamm
ANTEIL_ABGELEHNT = 0.20
ANTEIL_OHNE_AUSZAHLUNG = 0.20
ANTEIL_EREIGNISSE = 0.55            # Anteil Elementarschäden an grossen Ereignistagen
START = pd.Timestamp("1996-01-01")
ENDE = pd.Timestamp("2026-12-15")

# Katalog: Schadenart -> Schadenursache -> (Gewicht, [Schadendetails])
# Die Details bei "Hochwasser" entsprechen exakt den Filterwerten in
# 2_Calibration_Schadensfunktion.py (inkl. Leerzeichen am Ende des letzten Werts).
KATALOG = {
    "Elementarschaden": {
        "Hochwasser": (0.50, [
            "Überschwemmung d. Fliessgewässer",
            "Oberflächenabfluss (Hangwasser)",
            "Überschwemmung d. Standgewässer",
            "Hochwasser/Überschwemmung ",
        ]),
        "Sturm": (0.20, ["Sturmwind", "Windbruch/Baumsturz", "Ziegelschaden"]),
        "Hagel": (0.15, ["Hagelschlag Dach", "Hagelschlag Fassade"]),
        "Schneedruck": (0.05, ["Schneelast Dach"]),
        "Rutschung/Steinschlag": (0.10, ["Rutschung", "Steinschlag", "Felssturz"]),
    },
    "Feuerschaden": {
        "Elektrische Anlage": (0.25, ["Vollbrand", "Teilbrand", "Rauch-/Russschaden"]),
        "Kamin/Feuerung": (0.30, ["Teilbrand", "Rauch-/Russschaden", "Vollbrand"]),
        "Fahrlässigkeit": (0.25, ["Teilbrand", "Löschwasserschaden", "Rauch-/Russschaden"]),
        "Brandstiftung": (0.05, ["Vollbrand", "Teilbrand"]),
        "Unbekannt": (0.15, ["Vollbrand", "Teilbrand", "Löschwasserschaden"]),
    },
    "Blitzschaden": {
        "Blitzschlag": (1.0, ["Blitzeinschlag", "Überspannung"]),
    },
}
ART_NAMEN = ["Elementarschaden", "Feuerschaden", "Blitzschaden"]
ART_P = [0.80, 0.15, 0.05]

# Platzhalter-VKF-Codes pro Schadendetail (nicht offiziell)
alle_details = sorted({d for u in KATALOG.values() for (_, ds) in u.values() for d in ds})
VKF_CODE = {d: 100 + 10 * i for i, d in enumerate(alle_details)}

# ---------------------------------------------------------------------------
# 1. Gebäude auswählen
# ---------------------------------------------------------------------------
stamm = pd.read_csv(args.stamm)
n_geb = len(stamm)
n_betroffen = round(n_geb * ANTEIL_BETROFFEN)
n_schaeden = round(n_geb * SCHAEDEN_PRO_GEBAEUDE)

kandidaten = stamm[stamm["GebaeudeStatus"] != "Geplant"]
betroffen = kandidaten.sample(n=n_betroffen, random_state=args.seed).reset_index(drop=True)

# Schäden auf betroffene Gebäude verteilen (jedes mind. 1, Rest ungleich verteilt)
gewichte = rng.gamma(shape=2.0, scale=1.0, size=n_betroffen)
extra = rng.multinomial(n_schaeden - n_betroffen, gewichte / gewichte.sum())
anzahl = 1 + extra
idx = np.repeat(np.arange(n_betroffen), anzahl)

df = betroffen.iloc[idx][
    ["GebaeudeId", "GebaeudeIdentifikation", "Baujahr", "GebaeudeNeuwert", "KubaturTotal"]
].reset_index(drop=True)
n = len(df)

neuwert = df["GebaeudeNeuwert"].astype(float)
neuwert = neuwert.fillna(df["KubaturTotal"] * 900).to_numpy()   # Ersatz, wenn Neuwert leer

# ---------------------------------------------------------------------------
# 2. Schadenart / -ursache / -detail
# ---------------------------------------------------------------------------
art = rng.choice(ART_NAMEN, size=n, p=ART_P)
ursache, detail = [], []
for a in art:
    kat = KATALOG[a]
    namen = list(kat.keys())
    p = np.array([kat[k][0] for k in namen])
    u = str(rng.choice(namen, p=p / p.sum()))
    d = str(rng.choice(kat[u][1]))
    ursache.append(u)
    detail.append(d)
vkf = [VKF_CODE[d] for d in detail]

# ---------------------------------------------------------------------------
# 3. Schadendatum (Ereignistage + gleichverteilt, nie vor Baujahr)
# ---------------------------------------------------------------------------
tage_total = (ENDE - START).days
event_tage = rng.integers(0, tage_total + 1, size=30)
event_w = rng.pareto(1.5, 30) + 1
event_w = event_w / event_w.sum()

baubeginn = pd.to_datetime(df["Baujahr"].astype(str) + "-01-01")
off_start = np.maximum((baubeginn - START).dt.days.to_numpy(), 0)

tag = rng.integers(off_start, tage_total + 1)
ev = rng.choice(event_tage, size=n, p=event_w) + rng.integers(0, 3, size=n)
ev = np.minimum(ev, tage_total)
nutze_ev = (art == "Elementarschaden") & (rng.random(n) < ANTEIL_EREIGNISSE) & (ev >= off_start)
tag = np.where(nutze_ev, ev, tag)
datum = START + pd.to_timedelta(tag, unit="D")

# ---------------------------------------------------------------------------
# 4. Beträge
# ---------------------------------------------------------------------------
median = np.where(art == "Feuerschaden", 0.08, np.where(art == "Blitzschaden", 0.01, 0.025))
verhaeltnis = np.clip(rng.lognormal(np.log(median), 1.0, n), 0.001, 1.0)
geschaetzt = np.round(neuwert * verhaeltnis / 100) * 100
geschaetzt = np.maximum(geschaetzt, 1000)
geschaetzt = np.minimum(geschaetzt, np.maximum(np.round(neuwert / 100) * 100, 1000))

faktor = np.clip(rng.normal(0.95, 0.15, n), 0.5, 1.2)
ohne_abzug = np.maximum(np.round(geschaetzt * faktor / 10) * 10, 1000)
selbstbehalt = rng.choice([0, 200, 500, 1000], size=n, p=[0.3, 0.2, 0.3, 0.2])
ausbezahlt = np.maximum(ohne_abzug - selbstbehalt, 100)

# ---------------------------------------------------------------------------
# 5. Abgelehnt / ohne Auszahlungsbetrag (exakte Anteile)
# ---------------------------------------------------------------------------
ist_abgelehnt = np.zeros(n, dtype=bool)
ist_abgelehnt[rng.choice(n, size=round(n * ANTEIL_ABGELEHNT), replace=False)] = True

rest = np.flatnonzero(~ist_abgelehnt)
leer = np.zeros(n, dtype=bool)
leer[rng.choice(rest, size=round(n * ANTEIL_OHNE_AUSZAHLUNG), replace=False)] = True

ohne_abzug = np.where(ist_abgelehnt, 0, ohne_abzug)
ausbezahlt = np.where(ist_abgelehnt, 0, ausbezahlt)

ausbezahlt_s = pd.Series(ausbezahlt.astype("int64"), dtype="Int64")
ohne_abzug_s = pd.Series(ohne_abzug.astype("int64"), dtype="Int64")
ausbezahlt_s[leer] = pd.NA
ohne_abzug_s[leer] = pd.NA

# Status
jung = (ENDE - datum).days < 365
status = np.where(ist_abgelehnt, "Abgelehnt",
                  np.where(leer & jung, "In Bearbeitung", "Abgeschlossen"))

# ---------------------------------------------------------------------------
# 6. Zusammenbauen, nach Datum sortieren, IDs vergeben
# ---------------------------------------------------------------------------
out = pd.DataFrame({
    "GebaeudeId": df["GebaeudeId"],
    "GebaeudeIdentifikation": df["GebaeudeIdentifikation"],
    "Schadendatum": datum,
    "Schadenart": art,
    "Schadenursache": ursache,
    "Schadendetail": detail,
    "VKFCode": vkf,
    "SchadenStatus": status,
    "IstAbgelehnt": ist_abgelehnt,
    "GeschaetzterLeistungBetrag": pd.Series(geschaetzt.astype("int64"), dtype="Int64"),
    "AusbezahlterBetrag": ausbezahlt_s,
    "AusbezahlterBetragOhneAbzug": ohne_abzug_s,
})
out = out.sort_values("Schadendatum", kind="stable").reset_index(drop=True)
out.insert(2, "SchadenId", np.arange(1, n + 1))
out.insert(3, "SchadenIdentifikation",
           [f"SCH-{d.year}-{i:05d}" for i, d in zip(out["SchadenId"], out["Schadendatum"])])
out["Schadendatum"] = out["Schadendatum"].dt.strftime("%Y-%m-%d")

out.to_csv(args.out, index=False, encoding="utf-8")

# ---------------------------------------------------------------------------
# 7. Kontrolle
# ---------------------------------------------------------------------------
print(f"Gespeichert: {args.out}")
print(f"  Schäden                    : {len(out)}  ({len(out)/n_geb:.0%} der {n_geb} Gebäude)")
print(f"  Betroffene Gebäude         : {out['GebaeudeId'].nunique()}  ({out['GebaeudeId'].nunique()/n_geb:.0%})")
print(f"  Abgelehnt                  : {out['IstAbgelehnt'].mean():.1%}")
print(f"  Ohne Auszahlungsbetrag     : {out['AusbezahlterBetrag'].isna().mean():.1%}")
print(f"  Zeitraum                   : {out['Schadendatum'].min()} bis {out['Schadendatum'].max()}")
print("\n  Schadenart:\n" + out["Schadenart"].value_counts().to_string())
print("\n  SchadenStatus:\n" + out["SchadenStatus"].value_counts().to_string())
