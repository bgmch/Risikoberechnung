"""Bereitet Gebäude-Exposures für die CLIMADA-Berechnung auf.

Zweck
-----
Verschiebt den CSV-Gebäudepunkt innerhalb des zugehörigen EGID-Polygons an
die Stelle mit der höchsten Wassertiefe, damit CLIMADA konservativ rechnet.

Ablauf
------
1. Gebäudestamm und Gebäude-Polygone über die EGID verknüpfen.
2. Gebäudegeometrien standardmässig um 1,5 m puffern und mit
   Hochwasser-Tiefenpolygonen verschneiden.
3. Pro CSV-Zeile einen Punkt aus der Schnittfläche mit der grössten Tiefe
   auswählen und die Koordinaten nach LV95 (EPSG:2056) ausgeben.

Eingaben und Ausgabe
--------------------
Benötigt werden eine Gebäude-CSV und Hochwasser-Tiefenpolygone. Aktuelle
Gebäude-Polygone mit EGID werden standardmässig per WFS geladen; alternativ
kann eine lokale Polygondatei angegeben werden. Die Ausgabe-CSV behält alle
Eingabespalten, aktualisiert die Koordinaten bei erfolgreicher Zuordnung und
ergänzt Originalkoordinaten, maximale Tiefe, Feature-ID und Verarbeitungsstatus.
Ohne passende EGID, Gebäudegeometrie oder Hochwasserüberschneidung bleiben die
ursprünglichen Koordinaten erhalten.

Hinweis
-------
Die maximale Tiefe wird aus dem Attribut des überlappenden Polygons gewählt.
Innerhalb eines Tiefenpolygons ist dieser Wert konstant; ein pixelgenaues
Maximum erfordert einen Rasterlayer.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape

try:
    import geopandas as gpd
    import pandas as pd
except ImportError as exc:
    raise SystemExit(
        "GeoPandas is required. Install it with: "
        "python -m pip install -r requirements-geospatial.txt"
    ) from exc


# Konfiguration und Standardwerte
ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = ROOT / "gebaeude_climada_worst_case.csv"
LV95 = "EPSG:2056"
DEFAULT_EGID_COLUMN = "EGID"
DEFAULT_X_COLUMN = "OstKoordinate"
DEFAULT_Y_COLUMN = "NordKoordinate"
DEFAULT_DEPTH_COLUMN = "ueberschwemmung_tiefe_ug_in_m"
BUILDING_WFS_URL = "https://geodienste.ch/db/av_0/deu"
BUILDING_WFS_TYPE = "ms:LCSF"
BUILDING_WFS_EGID_COLUMN = "GWR_EGID"
BUILDING_WFS_CANTON = "BL"
BUILDING_WFS_BATCH_SIZE = 50


# CSV einlesen und Eingabewerte prüfen
def read_buildings(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {path}")
        return reader.fieldnames, list(reader)


def normalized_egid(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text or text.casefold() in {"nan", "none", "<na>"}:
        return None
    if text.isdecimal():
        return str(int(text))
    if text.endswith(".0") and text[:-2].isdecimal():
        return str(int(text[:-2]))
    return text


def parse_coordinate(value: str, column: str, row_number: int) -> float:
    try:
        coordinate = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid {column} on buildings CSV row {row_number}: {value!r}"
        ) from exc
    if not math.isfinite(coordinate):
        raise ValueError(
            f"Invalid {column} on buildings CSV row {row_number}: {value!r}"
        )
    return coordinate


def require_columns(path: Path, actual: list[str], required: set[str]) -> None:
    missing = sorted(required.difference(actual))
    if missing:
        raise ValueError(f"{path} is missing required columns: {', '.join(missing)}")


# Gebäude- und Hochwassergeometrien laden und vereinheitlichen
def fetch_live_building_polygons(egids: set[str]) -> gpd.GeoDataFrame:
    requested_egids = sorted(egids)
    if any(not egid.isdecimal() for egid in requested_egids):
        raise ValueError("EGID values for the official WFS must contain digits only.")
    if not requested_egids:
        return gpd.GeoDataFrame(
            {"GWR_EGID": [], "geometry": []},
            geometry="geometry",
            crs=LV95,
        )

    features: list[dict] = []
    for offset in range(0, len(requested_egids), BUILDING_WFS_BATCH_SIZE):
        batch = requested_egids[offset : offset + BUILDING_WFS_BATCH_SIZE]
        conditions = "".join(
            "<ogc:PropertyIsEqualTo>"
            "<ogc:PropertyName>GWR_EGID</ogc:PropertyName>"
            f"<ogc:Literal>{escape(egid)}</ogc:Literal>"
            "</ogc:PropertyIsEqualTo>"
            for egid in batch
        )
        filter_body = (
            conditions
            if len(batch) == 1
            else f"<ogc:Or>{conditions}</ogc:Or>"
        )
        canton_filter = (
            "<ogc:PropertyIsEqualTo>"
            "<ogc:PropertyName>Kanton</ogc:PropertyName>"
            f"<ogc:Literal>{BUILDING_WFS_CANTON}</ogc:Literal>"
            "</ogc:PropertyIsEqualTo>"
        )
        filter_xml = (
            '<ogc:Filter xmlns:ogc="http://www.opengis.net/ogc">'
            f"<ogc:And>{canton_filter}{filter_body}</ogc:And>"
            "</ogc:Filter>"
        )
        query = urlencode(
            {
                "SERVICE": "WFS",
                "VERSION": "2.0.0",
                "REQUEST": "GetFeature",
                "TYPENAMES": BUILDING_WFS_TYPE,
                "COUNT": "1000",
                "OUTPUTFORMAT": "application/json; subtype=geojson",
                "FILTER": filter_xml,
            }
        )
        request = Request(
            f"{BUILDING_WFS_URL}?{query}",
            headers={
                "Accept": "application/json",
                "User-Agent": "Risikoberechnung/1.0",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                page = json.load(response)
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                "Could not retrieve current building polygons from the official "
                f"AV WFS for EGID batch starting at {offset + 1}."
            ) from exc

        if page.get("type") != "FeatureCollection":
            raise ValueError("Official AV WFS did not return a GeoJSON FeatureCollection")
        batch_features = page.get("features", [])
        matched = page.get("numberMatched")
        if matched not in (None, "unknown") and int(matched) > len(batch_features):
            raise ValueError(
                "The official AV WFS truncated an EGID batch; reduce "
                "BUILDING_WFS_BATCH_SIZE or increase the WFS count."
            )
        features.extend(batch_features)

    print(
        f"Official AV WFS: {len(requested_egids)} EGIDs requested; "
        f"{len(features)} building polygons returned."
    )
    return gpd.GeoDataFrame.from_features(features, crs=LV95)


def read_building_geometries(
    path: Path | None,
    egid_column: str,
    requested_egids: set[str],
) -> dict[str, object]:
    if path is None:
        buildings = fetch_live_building_polygons(requested_egids)
        egid_column = BUILDING_WFS_EGID_COLUMN
    else:
        buildings = gpd.read_file(path)
    if buildings.crs is None:
        source = "official AV WFS" if path is None else str(path)
        raise ValueError(f"Building polygons have no CRS: {source}")
    if egid_column not in buildings.columns:
        source = "official AV WFS" if path is None else str(path)
        raise ValueError(
            f"Building polygons are missing EGID field {egid_column!r}: {source}"
        )
    buildings = buildings.to_crs(LV95)
    buildings["_egid_key"] = buildings[egid_column].map(
        lambda value: normalized_egid(None if value is None else str(value))
    )
    buildings = buildings[
        buildings["_egid_key"].notna()
        & buildings.geometry.notna()
        & ~buildings.geometry.is_empty
    ]
    unsupported = ~buildings.geometry.geom_type.isin({"Polygon", "MultiPolygon"})
    if unsupported.any():
        raise ValueError("Building layer must contain polygon geometries only.")
    if not buildings.geometry.is_valid.all():
        invalid_count = int((~buildings.geometry.is_valid).sum())
        raise ValueError(
            f"Building polygon layer contains {invalid_count} invalid geometries; "
            "repair them before processing."
        )
    dissolved = buildings[["_egid_key", "geometry"]].dissolve(by="_egid_key")
    return {
        egid: geometry
        for egid, geometry in zip(dissolved.index, dissolved.geometry)
    }


def read_hazard_geometries(
    path: Path,
    depth_column: str,
) -> gpd.GeoDataFrame:
    hazards = gpd.read_file(path)
    if hazards.crs is None:
        raise ValueError(f"Flood-depth polygons have no CRS: {path}")
    if depth_column not in hazards.columns:
        raise ValueError(
            f"Flood-depth polygons are missing depth field {depth_column!r}: {path}"
        )
    hazards = hazards.to_crs(LV95)
    hazards["_feature_id"] = hazards.index.map(str)
    hazards["_depth"] = hazards[depth_column].map(
        lambda value: parse_depth(value, depth_column)
    )
    hazards = hazards[
        hazards["_depth"].notna()
        & hazards.geometry.notna()
        & ~hazards.geometry.is_empty
    ].copy()
    if not hazards.geometry.is_valid.all():
        invalid_count = int((~hazards.geometry.is_valid).sum())
        raise ValueError(
            f"Flood-depth layer contains {invalid_count} invalid geometries; "
            "repair them before processing."
        )
    unsupported = ~hazards.geometry.geom_type.isin({"Polygon", "MultiPolygon"})
    if unsupported.any():
        raise ValueError("Flood-depth layer must contain polygon geometries only.")
    return hazards


def parse_depth(value: object, column: str) -> float | None:
    if pd.isna(value) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        depth = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {column} value: {value!r}") from exc
    if not math.isfinite(depth) or depth < 0:
        raise ValueError(f"{column} must be a finite, non-negative value: {value!r}")
    return depth


# Polygon mit der grössten Wassertiefe und repräsentativen Punkt bestimmen
def worst_case_point(
    geometry: object,
    hazards: gpd.GeoDataFrame,
    buffer_m: float,
) -> tuple[float, float, float, str] | None:
    buffered = geometry.buffer(buffer_m)
    candidates = hazards.sindex.intersection(buffered.bounds)
    best: tuple[float, float, float, str] | None = None
    for position in candidates:
        hazard = hazards.iloc[position]
        intersection = buffered.intersection(hazard.geometry)
        if intersection.is_empty or intersection.area <= 0:
            continue
        depth = float(hazard["_depth"])
        if best is None or depth > best[2]:
            point = intersection.representative_point()
            best = (
                float(point.x),
                float(point.y),
                depth,
                str(hazard["_feature_id"]),
            )
    return best


# Verarbeitung: EGID-Zuordnung, Worst-Case-Koordinaten und CSV-Ausgabe
def prepare(
    buildings_path: Path,
    building_polygons_path: Path | None,
    hazard_path: Path,
    output_path: Path,
    egid_column: str,
    polygon_egid_column: str,
    x_column: str,
    y_column: str,
    depth_column: str,
    buffer_m: float,
) -> int:
    # Eingaben validieren und verhindern, dass eine Quelldatei überschrieben wird.
    input_paths = {buildings_path.resolve(), hazard_path.resolve()}
    if building_polygons_path is not None:
        input_paths.add(building_polygons_path.resolve())
    if output_path.resolve() in input_paths:
        raise ValueError("Output path must not overwrite an input file.")

    columns, rows = read_buildings(buildings_path)
    require_columns(
        buildings_path,
        columns,
        {egid_column, x_column, y_column},
    )
    original_x_column = f"{x_column}_Original"
    original_y_column = f"{y_column}_Original"
    added_columns = {
        original_x_column,
        original_y_column,
        "WorstCaseWassertiefe_m",
        "WorstCaseFeatureId",
        "WorstCaseStatus",
    }
    collisions = added_columns.intersection(columns)
    if collisions:
        raise ValueError(
            "Input CSV already contains output columns: "
            + ", ".join(sorted(collisions))
        )

    # Gebäudepolygone aktuell über WFS laden oder optionale lokale Datei nutzen.
    requested_egids = {
        egid
        for row in rows
        if (egid := normalized_egid(row.get(egid_column))) is not None
    }
    building_geometries = read_building_geometries(
        building_polygons_path, polygon_egid_column, requested_egids
    )
    # GIS-Layer in LV95 laden; Gebäude mit gleicher EGID werden vereinigt.
    hazards = read_hazard_geometries(hazard_path, depth_column)
    output_columns = columns + sorted(added_columns)

    # Je CSV-Zeile die EGID-Geometrie suchen und den kritischen Punkt setzen.
    for row_number, row in enumerate(rows, start=2):
        original_x = parse_coordinate(row[x_column], x_column, row_number)
        original_y = parse_coordinate(row[y_column], y_column, row_number)
        row[original_x_column] = row[x_column]
        row[original_y_column] = row[y_column]
        row["WorstCaseWassertiefe_m"] = ""
        row["WorstCaseFeatureId"] = ""

        egid = normalized_egid(row.get(egid_column))
        geometry = building_geometries.get(egid) if egid is not None else None
        if geometry is None:
            row["WorstCaseStatus"] = (
                "missing_egid" if egid is None else "no_building_polygon"
            )
            continue

        result = worst_case_point(geometry, hazards, buffer_m)
        if result is None:
            row["WorstCaseStatus"] = "no_hazard_intersection"
            continue

        x, y, depth, feature_id = result
        row[x_column] = f"{x:.3f}"
        row[y_column] = f"{y:.3f}"
        row["WorstCaseWassertiefe_m"] = f"{depth:.3f}"
        row["WorstCaseFeatureId"] = feature_id
        row["WorstCaseStatus"] = "ok"

    # Vollständige Gebäudetabelle inklusive Originalkoordinaten exportieren.
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=output_columns)
        writer.writeheader()
        writer.writerows(rows)

    counts: dict[str, int] = {}
    for row in rows:
        status = row["WorstCaseStatus"]
        counts[status] = counts.get(status, 0) + 1
    print(f"Prepared buildings: {len(rows)} -> {output_path}")
    print(f"Result statuses: {counts}")
    return len(rows)


# Kommandozeilenargumente und Startparameter
def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Join building polygons by EGID and move each exposure to the "
            "maximum-depth intersection point."
        )
    )
    parser.add_argument("--buildings", type=Path, required=True)
    parser.add_argument(
        "--building-polygons",
        type=Path,
        help=(
            "Optional local building polygon file. If omitted, current polygons "
            "are retrieved from the official Basel-Landschaft AV WFS by EGID."
        ),
    )
    parser.add_argument("--hazard-polygons", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--egid-column", default=DEFAULT_EGID_COLUMN)
    parser.add_argument("--polygon-egid-column", default=DEFAULT_EGID_COLUMN)
    parser.add_argument("--x-column", default=DEFAULT_X_COLUMN)
    parser.add_argument("--y-column", default=DEFAULT_Y_COLUMN)
    parser.add_argument("--depth-column", default=DEFAULT_DEPTH_COLUMN)
    parser.add_argument(
        "--buffer-m",
        type=float,
        default=1.5,
        help="Building polygon buffer in LV95 metres (default: 1.5).",
    )
    args = parser.parse_args()
    if not math.isfinite(args.buffer_m) or args.buffer_m < 0:
        parser.error("--buffer-m must be a finite non-negative number")
    prepare(
        args.buildings,
        args.building_polygons,
        args.hazard_polygons,
        args.output,
        args.egid_column,
        args.polygon_egid_column,
        args.x_column,
        args.y_column,
        args.depth_column,
        args.buffer_m,
    )


if __name__ == "__main__":
    main()
