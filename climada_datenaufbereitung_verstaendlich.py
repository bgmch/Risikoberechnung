# -*- coding: utf-8 -*-
"""
================================================================================
AUFBEREITUNG DER GEBÄUDE FÜR DIE CLIMADA-BERECHNUNG
================================================================================

Beschreibung:  Verschiebt den Gebäudepunkt aus der CSV an die Stelle mit der
               höchsten Wassertiefe innerhalb des Gebäudepolygons (gleiche
               EGID, inkl. Buffer), damit CLIMADA konservativ rechnet.

               Ohne EGID, Gebäudepolygon oder Überschneidung mit dem Hochwasser
               bleiben die ursprünglichen Koordinaten erhalten (siehe Spalte
               "WorstCaseStatus").

Hinweis:       Die Tiefe ist das Attribut des Tiefenpolygons und innerhalb
               eines Polygons konstant. Für ein pixelgenaues Maximum braucht es
               einen Rasterlayer.

Struktur:
    1. Bibliotheken
    2. Konfiguration
      2.1 Pfade
      2.2 Spalten & Parameter
      2.3 WFS (Gebäudepolygone)
    3. Eingabewerte prüfen
    4. Geodaten laden
      4.1 Gebäudepolygone via WFS
      4.2 Gebäudepolygone je EGID
      4.3 Hochwasser-Tiefenpolygone
    5. Worst-Case-Punkt bestimmen
    6. Aufbereitung
    7. Ausführen
================================================================================
"""


### 1. Bibliotheken  -----------------------------------------------------------

import json
import math
import os
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape

import geopandas as gpd
import pandas as pd


### 2. Konfiguration  ----------------------------------------------------------

ARBEITSVERZEICHNIS   = "C:/"

## 2.1 Pfade  - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

# Eingabedateien
INPUT_GEBAEUDE       = "Input/gebaeude.csv"                    # TODO: Pfad anpassen
INPUT_HOCHWASSER     = "Input/hochwasser_tiefen.gpkg"          # TODO: Pfad anpassen
INPUT_POLYGONE       = None          # None = aktuelle Polygone per WFS laden, sonst Pfad

# Ausgabedatei
OUTPUT_CSV           = "Output/gebaeude_climada_worst_case.csv"

## 2.2 Spalten & Parameter  - - - - - - - - - - - - - - - - - - - - - - - - - -

COL_EGID             = "EGID"                  # EGID-Spalte in der Gebäude-CSV
COL_EGID_POLYGONE    = "EGID"                  # EGID-Spalte in der lokalen Polygondatei
COL_OST              = "OstKoordinate"
COL_NORD             = "NordKoordinate"
COL_TIEFE            = "ueberschwemmung_tiefe_ug_in_m"

BUFFER_M             = 1.5                     # Buffer um das Gebäudepolygon in Metern
LV95                 = "EPSG:2056"

## 2.3 WFS (Gebäudepolygone)  - - - - - - - - - - - - - - - - - - - - - - - - -

WFS_URL              = "https://geodienste.ch/db/av_0/deu"
WFS_LAYER            = "ms:LCSF"
WFS_COL_EGID         = "GWR_EGID"
WFS_KANTON           = "BL"
WFS_BATCH            = 50                      # EGIDs pro Abfrage
WFS_MAX_FEATURES     = 1000                    # Polygone pro Abfrage


### 3. Eingabewerte prüfen  ----------------------------------------------------

def normalized_egid(value):
    """Vereinheitlicht eine EGID (z.B. ' 00427637 ' oder '427637.0' -> '427637')."""
    text = (value or "").strip()
    if text.lower() in ("", "nan", "none", "<na>"):
        return None
    ohne_nachkomma = text.removesuffix(".0")
    return str(int(ohne_nachkomma)) if ohne_nachkomma.isdecimal() else text


def parse_depth(value, column):
    """Wassertiefe als Zahl; None wenn leer, Fehler wenn ungültig oder negativ."""
    if pd.isna(value) or str(value).strip() == "":
        return None
    try:
        tiefe = float(value)
    except (TypeError, ValueError):
        tiefe = math.nan
    if not math.isfinite(tiefe) or tiefe < 0:
        raise ValueError(f"Ungültiger Wert in '{column}': {value!r}")
    return tiefe


def pruefe_koordinaten(df, spalte):
    """Bricht ab, wenn eine Koordinate fehlt oder keine Zahl ist."""
    zahlen = pd.to_numeric(df[spalte], errors="coerce")
    ungueltig = zahlen.isna() | (zahlen.abs() == math.inf)
    if ungueltig.any():
        zeilen = [i + 2 for i in df.index[ungueltig][:10]]     # +2: Kopfzeile, Start bei 1
        raise ValueError(
            f"Ungültige Werte in '{spalte}' in {ungueltig.sum()} Zeile(n), z.B. {zeilen}"
        )


def pruefe_geometrien(gdf, name):
    """Entfernt leere Geometrien und verlangt gültige Polygone."""
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    if not gdf.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ValueError(f"{name}: nur Polygone erlaubt.")
    n_ungueltig = (~gdf.geometry.is_valid).sum()
    if n_ungueltig > 0:
        raise ValueError(f"{name}: {n_ungueltig} ungültige Geometrien, bitte zuerst reparieren.")
    return gdf


### 4. Geodaten laden  ---------------------------------------------------------

## 4.1 Gebäudepolygone via WFS  - - - - - - - - - - - - - - - - - - - - - - - -

def wfs_bedingung(feld, wert):
    """Ein einzelner 'Feld = Wert'-Filter in WFS-Schreibweise."""
    return (
        "<ogc:PropertyIsEqualTo>"
        f"<ogc:PropertyName>{feld}</ogc:PropertyName>"
        f"<ogc:Literal>{escape(wert)}</ogc:Literal>"
        "</ogc:PropertyIsEqualTo>"
    )


def wfs_abfrage(egids):
    """Lädt die Polygone für einen Block von EGIDs."""
    egid_filter = "".join(wfs_bedingung(WFS_COL_EGID, egid) for egid in egids)
    if len(egids) > 1:
        egid_filter = f"<ogc:Or>{egid_filter}</ogc:Or>"

    parameter = {
        "SERVICE":      "WFS",
        "VERSION":      "2.0.0",
        "REQUEST":      "GetFeature",
        "TYPENAMES":    WFS_LAYER,
        "COUNT":        WFS_MAX_FEATURES,
        "OUTPUTFORMAT": "application/json; subtype=geojson",
        "FILTER":       '<ogc:Filter xmlns:ogc="http://www.opengis.net/ogc">'
                        f"<ogc:And>{wfs_bedingung('Kanton', WFS_KANTON)}{egid_filter}</ogc:And>"
                        "</ogc:Filter>",
    }
    request = Request(
        f"{WFS_URL}?{urlencode(parameter)}",
        headers={"Accept": "application/json", "User-Agent": "Risikoberechnung/1.0"},
    )
    with urlopen(request, timeout=60) as response:
        antwort = json.load(response)

    if antwort.get("type") != "FeatureCollection":
        raise ValueError("Der WFS hat keine GeoJSON FeatureCollection geliefert.")

    features = antwort.get("features", [])
    treffer = antwort.get("numberMatched")
    if treffer not in (None, "unknown") and int(treffer) > len(features):
        raise ValueError("WFS-Antwort abgeschnitten: WFS_BATCH verkleinern.")
    return features


def fetch_live_building_polygons(egids):
    """Lädt die aktuellen Gebäudepolygone zu allen EGIDs."""
    egids = sorted(egids)
    if not all(egid.isdecimal() for egid in egids):
        raise ValueError("Für den WFS dürfen EGIDs nur aus Ziffern bestehen.")
    if not egids:
        return gpd.GeoDataFrame({WFS_COL_EGID: []}, geometry=[], crs=LV95)

    features = []
    for start in range(0, len(egids), WFS_BATCH):
        features += wfs_abfrage(egids[start:start + WFS_BATCH])

    print(f"  WFS: {len(egids)} EGIDs angefragt, {len(features)} Polygone erhalten.")
    return gpd.GeoDataFrame.from_features(features, crs=LV95)


## 4.2 Gebäudepolygone je EGID  - - - - - - - - - - - - - - - - - - - - - - - -

def lade_gebaeudepolygone(pfad, egid_spalte, egids):
    """Gibt {EGID: Geometrie} zurück. Mehrere Polygone je EGID werden vereinigt."""
    if pfad is None:
        gebaeude = fetch_live_building_polygons(egids)
        egid_spalte = WFS_COL_EGID
    else:
        gebaeude = gpd.read_file(pfad)

    if gebaeude.crs is None:
        raise ValueError("Gebäudepolygone haben kein CRS.")
    if egid_spalte not in gebaeude.columns:
        raise ValueError(f"Spalte '{egid_spalte}' fehlt in den Gebäudepolygonen.")

    gebaeude = gebaeude.to_crs(LV95)
    gebaeude["_egid"] = gebaeude[egid_spalte].map(
        lambda wert: normalized_egid(None if wert is None else str(wert))
    )
    gebaeude = pruefe_geometrien(gebaeude[gebaeude["_egid"].notna()], "Gebäudepolygone")

    return gebaeude[["_egid", "geometry"]].dissolve(by="_egid").geometry.to_dict()


## 4.3 Hochwasser-Tiefenpolygone  - - - - - - - - - - - - - - - - - - - - - - -

def lade_hochwasser(pfad, tiefe_spalte):
    hochwasser = gpd.read_file(pfad)

    if hochwasser.crs is None:
        raise ValueError(f"Tiefenpolygone haben kein CRS: {pfad}")
    if tiefe_spalte not in hochwasser.columns:
        raise ValueError(f"Spalte '{tiefe_spalte}' fehlt in {pfad}")

    hochwasser = hochwasser.to_crs(LV95)
    hochwasser["_feature_id"] = hochwasser.index.astype(str)
    hochwasser["_depth"] = hochwasser[tiefe_spalte].map(
        lambda wert: parse_depth(wert, tiefe_spalte)
    )
    return pruefe_geometrien(hochwasser[hochwasser["_depth"].notna()], "Tiefenpolygone")


### 5. Worst-Case-Punkt bestimmen  ---------------------------------------------

def worst_case_point(geometry, hazards, buffer_m):
    """
    Sucht im gebufferten Gebäude die Fläche mit der grössten Wassertiefe.
    Rückgabe: (x, y, Tiefe, Feature-ID) oder None ohne Überschneidung.
    """
    flaeche = geometry.buffer(buffer_m)
    bester = None

    # Der räumliche Index liefert nur Polygone, die in der Nähe liegen
    for position in hazards.sindex.intersection(flaeche.bounds):
        hochwasser = hazards.iloc[position]
        schnitt = flaeche.intersection(hochwasser.geometry)

        if schnitt.area > 0 and (bester is None or hochwasser["_depth"] > bester[2]):
            punkt = schnitt.representative_point()      # liegt sicher in der Fläche
            bester = (punkt.x, punkt.y, float(hochwasser["_depth"]), hochwasser["_feature_id"])

    return bester


### 6. Aufbereitung  -----------------------------------------------------------

def prepare(buildings_path, building_polygons_path, hazard_path, output_path,
            egid_column, polygon_egid_column, x_column, y_column,
            depth_column, buffer_m):

    buildings_path, hazard_path, output_path = map(Path, (buildings_path, hazard_path, output_path))

    # Eingabedateien dürfen nicht überschrieben werden
    eingaben = [buildings_path, hazard_path, building_polygons_path]
    if output_path.resolve() in [Path(p).resolve() for p in eingaben if p is not None]:
        raise ValueError("Die Ausgabe darf keine Eingabedatei überschreiben.")

    ## Gebäude-CSV laden (alles als Text, damit die Werte unverändert bleiben)
    print(f"\nLade Gebäude: {buildings_path}")
    df = pd.read_csv(buildings_path, dtype=str, keep_default_na=False,
                     index_col=False, encoding="utf-8-sig")
    print(f"  {len(df)} Zeilen")

    fehlend = [c for c in (egid_column, x_column, y_column) if c not in df.columns]
    if fehlend:
        raise ValueError(f"Spalten fehlen in {buildings_path}: {fehlend}")

    spalte_ost_original  = f"{x_column}_Original"
    spalte_nord_original = f"{y_column}_Original"
    neue_spalten = sorted([spalte_ost_original, spalte_nord_original,
                           "WorstCaseWassertiefe_m", "WorstCaseFeatureId", "WorstCaseStatus"])
    vorhanden = [c for c in neue_spalten if c in df.columns]
    if vorhanden:
        raise ValueError(f"Die CSV enthält bereits Ausgabespalten: {vorhanden}")

    pruefe_koordinaten(df, x_column)
    pruefe_koordinaten(df, y_column)

    ## Geodaten laden
    print("Lade Geodaten...")
    egids = df[egid_column].map(normalized_egid)
    polygone = lade_gebaeudepolygone(building_polygons_path, polygon_egid_column,
                                     set(egids.dropna()))
    hochwasser = lade_hochwasser(hazard_path, depth_column)

    ## Neue Spalten anlegen
    df = df.reindex(columns=list(df.columns) + neue_spalten, fill_value="")
    df[spalte_ost_original]  = df[x_column]
    df[spalte_nord_original] = df[y_column]

    ## Je Gebäude den kritischen Punkt setzen
    print("Bestimme Worst-Case-Punkte...")
    for i, egid in egids.items():
        if pd.isna(egid):
            df.at[i, "WorstCaseStatus"] = "missing_egid"
            continue
        if egid not in polygone:
            df.at[i, "WorstCaseStatus"] = "no_building_polygon"
            continue

        ergebnis = worst_case_point(polygone[egid], hochwasser, buffer_m)
        if ergebnis is None:
            df.at[i, "WorstCaseStatus"] = "no_hazard_intersection"
            continue

        x, y, tiefe, feature_id = ergebnis
        df.at[i, x_column]                 = f"{x:.3f}"
        df.at[i, y_column]                 = f"{y:.3f}"
        df.at[i, "WorstCaseWassertiefe_m"] = f"{tiefe:.3f}"
        df.at[i, "WorstCaseFeatureId"]     = feature_id
        df.at[i, "WorstCaseStatus"]        = "ok"

    ## Speichern
    output_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(output_path, index=False, encoding="utf-8")
    print(f"  CSV gespeichert: {output_path}")

    ## Zusammenfassung
    print("\n" + "=" * 60)
    print("ZUSAMMENFASSUNG")
    print("=" * 60)
    print(f"  Gebäude total: {len(df)}")
    print("\n  Verteilung Status:")
    print(df["WorstCaseStatus"].value_counts().to_string())
    print("=" * 60)

    return len(df)


### 7. Ausführen  --------------------------------------------------------------

if __name__ == "__main__":
    start_time = time.time()
    os.chdir(ARBEITSVERZEICHNIS)

    prepare(INPUT_GEBAEUDE, INPUT_POLYGONE, INPUT_HOCHWASSER, OUTPUT_CSV,
            COL_EGID, COL_EGID_POLYGONE, COL_OST, COL_NORD,
            COL_TIEFE, BUFFER_M)

    print(f"\n--- Runtime: {round(time.time() - start_time, 2)} seconds ---")
