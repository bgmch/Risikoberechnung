# -*- coding: utf-8 -*-
"""
Erzeugt einen Dummy-Gebäudestamm für den Kanton Basel-Landschaft.

- EGID + Koordinaten (LV95) stammen aus dem amtlichen Gebäudeadressverzeichnis
  (swisstopo), gefiltert auf COM_CANTON == "BL".
- Alle anderen Werte (Baujahr, Kubatur, Neuwert, Bezeichnung, Status) sind
  zufällig erzeugt.
- ca. 10 % der Zeilen haben keine EGID, ca. 5 % keinen Neuwert.

Aufruf:
    python gebaeudestamm_dummy_erstellen.py
    python gebaeudestamm_dummy_erstellen.py --egid-csv Pfad/zur/amtliches-gebaeudeadressverzeichnis_ch_2056.csv --n 5000

Ist die EGID-CSV nicht vorhanden, wird ein FALLBACK mit synthetischen
(nicht offiziellen!) EGIDs erzeugt.
"""

import argparse
import os
import numpy as np
import pandas as pd

parser = argparse.ArgumentParser()
parser.add_argument("--egid-csv", default="Input/amtliches-gebaeudeadressverzeichnis_ch_2056.csv")
parser.add_argument("--n", type=int, default=5000, help="Anzahl Gebäude")
parser.add_argument("--out", default="gebaeudestamm_dummy.csv")
parser.add_argument("--seed", type=int, default=42)
args = parser.parse_args()

rng = np.random.default_rng(args.seed)
N = args.n
ANTEIL_EGID_FEHLT = 0.10
ANTEIL_NEUWERT_LEER = 0.05

# ---------------------------------------------------------------------------
# 1. EGID + Koordinaten
# ---------------------------------------------------------------------------
if os.path.exists(args.egid_csv):
    print(f"Lese offizielle EGIDs aus: {args.egid_csv}")
    reg = pd.read_csv(
        args.egid_csv, sep=";",
        usecols=["BDG_EGID", "ADR_EASTING", "ADR_NORTHING", "COM_CANTON"],
    )
    reg = reg[reg["COM_CANTON"] == "BL"]
    reg = reg.dropna(subset=["BDG_EGID", "ADR_EASTING", "ADR_NORTHING"])
    reg = reg.drop_duplicates(subset="BDG_EGID")
    print(f"  BL-Gebäude im Verzeichnis: {len(reg)}")
    n = min(N, len(reg))
    basis = reg.sample(n=n, random_state=args.seed).reset_index(drop=True)
    egid = basis["BDG_EGID"].astype("int64").to_numpy()
    ost = basis["ADR_EASTING"].to_numpy()
    nord = basis["ADR_NORTHING"].to_numpy()
    N = n
    offiziell = True
else:
    print(f"WARNUNG: {args.egid_csv} nicht gefunden -> FALLBACK mit synthetischen, "
          f"NICHT offiziellen EGIDs.")
    egid = np.unique(rng.integers(100_000, 900_000_000, size=N * 2))[:N]
    rng.shuffle(egid)
    ost = rng.uniform(2_606_000, 2_646_000, N).round(1)    # grobe BL-Ausdehnung LV95
    nord = rng.uniform(1_243_000, 1_266_000, N).round(1)
    offiziell = False

# ---------------------------------------------------------------------------
# 2. Zufällige Attribute
# ---------------------------------------------------------------------------
kubatur = np.clip(rng.lognormal(np.log(700), 0.9, N), 5, 60_000).round(0)
preis_pro_m3 = np.clip(rng.normal(900, 150, N), 400, None)
neuwert = (kubatur * preis_pro_m3 / 1000).round(0) * 1000   # auf 1000 CHF gerundet

baujahr = np.clip(rng.triangular(1800, 1970, 2025, N), 1800, 2025).astype(int)

def bezeichnung(k):
    if k < 150:
        return rng.choice(["Garage", "Schopf", "Nebengebäude", "Gartenhaus"])
    if k < 600:
        return rng.choice(["Einfamilienhaus", "Wohnhaus", "Doppeleinfamilienhaus"], p=[0.6, 0.25, 0.15])
    if k < 3000:
        return rng.choice(["Mehrfamilienhaus", "Wohn- und Geschäftshaus", "Landwirtschaftsgebäude"], p=[0.6, 0.2, 0.2])
    return rng.choice(["Gewerbegebäude", "Industriegebäude", "Schulhaus", "Wohnüberbauung"])

bez = [bezeichnung(k) for k in kubatur]
status = rng.choice(["Realisiert", "Geplant", "Vereinigt"], size=N, p=[0.93, 0.04, 0.03])

df = pd.DataFrame({
    "GebaeudeId": np.arange(1, N + 1),
    "GebaeudeIdentifikation": [f"GEB-{i:06d}" for i in range(1, N + 1)],
    "EGID": pd.array(egid, dtype="Int64"),
    "GebaeudeBezeichnung": bez,
    "Baujahr": baujahr,
    "GebaeudeStatus": status,
    "OstKoordinate": ost,
    "NordKoordinate": nord,
    "GebaeudeNeuwert": pd.array(neuwert, dtype="Int64"),
    "KubaturTotal": kubatur,
})

# ---------------------------------------------------------------------------
# 3. Lücken einbauen (exakte Anteile, zufällige Zeilen)
# ---------------------------------------------------------------------------
idx_egid = rng.choice(N, size=round(N * ANTEIL_EGID_FEHLT), replace=False)
idx_nw = rng.choice(N, size=round(N * ANTEIL_NEUWERT_LEER), replace=False)
df.loc[idx_egid, "EGID"] = pd.NA
df.loc[idx_nw, "GebaeudeNeuwert"] = pd.NA

df.to_csv(args.out, index=False, encoding="utf-8")


print(f"  Zeilen            : {len(df)}")
print(f"  EGID fehlt        : {df['EGID'].isna().sum()} ({df['EGID'].isna().mean():.1%})")
print(f"  Neuwert leer      : {df['GebaeudeNeuwert'].isna().sum()} ({df['GebaeudeNeuwert'].isna().mean():.1%})")
print(f"  EGIDs offiziell   : {'ja' if offiziell else 'NEIN (Fallback)'}")
print(f"\nGespeichert: {args.out}")