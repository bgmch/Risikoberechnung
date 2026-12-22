"""Create a per-building historical flood-loss benchmark.

This is an empirical reference calculation, not a CLIMADA hazard-impact run.
It uses historical claims because this project does not yet include flood
hazard intensities or a vulnerability function.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
DEFAULT_BUILDINGS = ROOT / "Datendummyi" / "gebaeudestamm_dummy.csv"
DEFAULT_CLAIMS = ROOT / "Datendummyi" / "historische_schaeden.csv"
DEFAULT_OUTPUT = ROOT / "Datendummyi" / "hochwasser_jahresverluste_historisch.csv"
DEFAULT_HAZARD_OUTPUT = ROOT / "Datendummyi" / "hochwasser_hazard_szenarien.csv"
LOSS_COLUMN = "GeschaetzterLeistungBetrag"
FLOOD_CAUSE = "Hochwasser"
FLOOD_TYPE = "Elementarschaden"
FLOOD_MAP_COLLECTIONS = {
    "gefahrengebiet_wasser",
    "ueberschwemmung_tiefe",
}
FLOOD_MAP_ITEMS_URL = (
    "https://www.geodienste.ch/db/gefahrenkarten_v1_3_0/deu/ogcapi/"
    "collections/{collection_id}/items"
)
LV95_CRS = "http://www.opengis.net/def/crs/EPSG/0/2056"
MAP_PAGE_SIZE = 5000
MAP_INDEX_CELL_SIZE_M = 1000


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {path}")
        return reader.fieldnames, list(reader)


def require_columns(path: Path, actual: list[str], required: set[str]) -> None:
    missing = sorted(required.difference(actual))
    if missing:
        raise ValueError(f"{path} is missing required columns: {', '.join(missing)}")


def normalized(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def parse_date(value: str, row_number: int) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(
            f"Invalid Schadendatum on claims CSV row {row_number}: {value!r}"
        ) from exc


def parse_amount(value: str, row_number: int) -> Decimal | None:
    if not value.strip():
        return None
    try:
        amount = Decimal(value.strip())
    except InvalidOperation as exc:
        raise ValueError(
            f"Invalid {LOSS_COLUMN} on claims CSV row {row_number}: {value!r}"
        ) from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError(
            f"{LOSS_COLUMN} must be a non-negative number on claims CSV row "
            f"{row_number}: {value!r}"
        )
    return amount


def is_rejected(value: str, row_number: int) -> bool:
    normalized_value = normalized(value)
    if normalized_value in {"true", "1", "yes", "ja"}:
        return True
    if normalized_value in {"false", "0", "no", "nein", ""}:
        return False
    raise ValueError(
        f"Invalid IstAbgelehnt value on claims CSV row {row_number}: {value!r}"
    )


def parse_coordinate(value: str, column: str, row_number: int) -> float:
    try:
        coordinate = float(value)
    except ValueError as exc:
        raise ValueError(
            f"Invalid {column} on buildings CSV row {row_number}: {value!r}"
        ) from exc
    if not math.isfinite(coordinate):
        raise ValueError(
            f"Invalid {column} on buildings CSV row {row_number}: {value!r}"
        )
    return coordinate


def geometry_bounds(geometry: dict) -> tuple[float, float, float, float]:
    coordinates = geometry.get("coordinates")
    if not coordinates:
        raise ValueError("Flood map feature has no geometry coordinates")

    xs: list[float] = []
    ys: list[float] = []

    def collect(value: object) -> None:
        if (
            isinstance(value, list)
            and len(value) >= 2
            and isinstance(value[0], (int, float))
            and isinstance(value[1], (int, float))
        ):
            xs.append(float(value[0]))
            ys.append(float(value[1]))
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(coordinates)
    if not xs or not ys:
        raise ValueError("Flood map feature has invalid geometry coordinates")
    return min(xs), min(ys), max(xs), max(ys)


def ring_relation(x: float, y: float, ring: list[list[float]]) -> int:
    """Return 1 inside, 0 on the boundary, and -1 outside a polygon ring."""
    inside = False
    previous_x, previous_y = ring[-1]
    for current_x, current_y in ring:
        cross = (x - previous_x) * (current_y - previous_y) - (
            y - previous_y
        ) * (current_x - previous_x)
        if (
            abs(cross) <= 1e-8
            and min(previous_x, current_x) - 1e-8 <= x <= max(previous_x, current_x) + 1e-8
            and min(previous_y, current_y) - 1e-8 <= y <= max(previous_y, current_y) + 1e-8
        ):
            return 0
        if (current_y > y) != (previous_y > y):
            crossing_x = previous_x + (
                (y - previous_y)
                * (current_x - previous_x)
                / (current_y - previous_y)
            )
            if x < crossing_x:
                inside = not inside
        previous_x, previous_y = current_x, current_y
    return 1 if inside else -1


def point_in_polygon(x: float, y: float, rings: list[list[list[float]]]) -> bool:
    if not rings:
        return False
    exterior = ring_relation(x, y, rings[0])
    if exterior < 0:
        return False
    if exterior == 0:
        return True
    for hole in rings[1:]:
        relation = ring_relation(x, y, hole)
        if relation == 0:
            return True
        if relation > 0:
            return False
    return True


def point_in_geometry(x: float, y: float, geometry: dict) -> bool:
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if geometry_type == "Polygon":
        return point_in_polygon(x, y, coordinates)
    if geometry_type == "MultiPolygon":
        return any(point_in_polygon(x, y, polygon) for polygon in coordinates)
    raise ValueError(f"Unsupported flood map geometry type: {geometry_type!r}")


def fetch_flood_map_features(
    collection_id: str,
    bbox: tuple[float, float, float, float],
    buffer_m: float,
) -> list[dict]:
    if collection_id not in FLOOD_MAP_COLLECTIONS:
        raise ValueError(f"Unsupported flood map collection: {collection_id}")
    xmin, ymin, xmax, ymax = bbox
    query_bbox = (
        xmin - buffer_m,
        ymin - buffer_m,
        xmax + buffer_m,
        ymax + buffer_m,
    )
    query = urlencode(
        {
            "f": "json",
            "limit": MAP_PAGE_SIZE,
            "bbox": ",".join(f"{coordinate:.3f}" for coordinate in query_bbox),
            "bbox-crs": LV95_CRS,
            "crs": LV95_CRS,
        }
    )
    collection_url = FLOOD_MAP_ITEMS_URL.format(collection_id=collection_id)
    next_url: str | None = f"{collection_url}?{query}"
    allowed_host = urlsplit(collection_url).hostname
    features_by_id: dict[str, dict] = {}
    matched_count: int | None = None

    while next_url:
        parsed_url = urlsplit(next_url)
        if (
            parsed_url.scheme != "https"
            or parsed_url.hostname != allowed_host
            or not parsed_url.path.startswith(
                f"/db/gefahrenkarten_v1_3_0/deu/ogcapi/collections/"
                f"{collection_id}/items"
            )
        ):
            raise ValueError(f"Unexpected flood map pagination URL: {next_url}")
        request = Request(
            next_url,
            headers={
                "Accept": "application/geo+json, application/json",
                "User-Agent": "Risikoberechnung/1.0",
            },
        )
        try:
            with urlopen(request, timeout=60) as response:
                page = json.load(response)
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not retrieve flood map from {next_url}") from exc

        if page.get("type") != "FeatureCollection":
            raise ValueError("Flood map API did not return a GeoJSON FeatureCollection")
        page_matched = page.get("numberMatched")
        if page_matched is not None:
            if matched_count is None:
                matched_count = int(page_matched)
            elif int(page_matched) != matched_count:
                raise ValueError("Flood map result count changed while paging")

        for feature in page.get("features", []):
            properties = feature.get("properties") or {}
            if normalized(properties.get("kanton")) != "bl":
                continue
            feature_id = str(feature.get("id", ""))
            if not feature_id:
                raise ValueError("Flood map feature is missing its ID")
            features_by_id[feature_id] = feature

        next_url = next(
            (
                link.get("href")
                for link in page.get("links", [])
                if link.get("rel") == "next"
            ),
            None,
        )

    if matched_count is not None:
        print(
            f"{collection_id}: {matched_count} features in API result; "
            f"BL features retained: {len(features_by_id)}"
        )
    return list(features_by_id.values())


def build_spatial_index(
    features: list[dict],
    bbox: tuple[float, float, float, float],
    buffer_m: float,
) -> dict[tuple[int, int], list[dict]]:
    cell_index: dict[tuple[int, int], list[dict]] = {}
    for feature in features:
        geometry = feature.get("geometry")
        if not geometry:
            continue
        bounds = geometry_bounds(geometry)
        clipped = (
            max(bounds[0], bbox[0] - buffer_m),
            max(bounds[1], bbox[1] - buffer_m),
            min(bounds[2], bbox[2] + buffer_m),
            min(bounds[3], bbox[3] + buffer_m),
        )
        if clipped[0] > clipped[2] or clipped[1] > clipped[3]:
            continue
        min_cell_x = math.floor(clipped[0] / MAP_INDEX_CELL_SIZE_M)
        max_cell_x = math.floor(clipped[2] / MAP_INDEX_CELL_SIZE_M)
        min_cell_y = math.floor(clipped[1] / MAP_INDEX_CELL_SIZE_M)
        max_cell_y = math.floor(clipped[3] / MAP_INDEX_CELL_SIZE_M)
        for cell_x in range(min_cell_x, max_cell_x + 1):
            for cell_y in range(min_cell_y, max_cell_y + 1):
                cell_index.setdefault((cell_x, cell_y), []).append(feature)
    return cell_index


def matching_features(
    x: float,
    y: float,
    cell_index: dict[tuple[int, int], list[dict]],
) -> list[dict]:
    cell = (
        math.floor(x / MAP_INDEX_CELL_SIZE_M),
        math.floor(y / MAP_INDEX_CELL_SIZE_M),
    )
    matches = []
    seen: set[str] = set()
    for feature in cell_index.get(cell, []):
        feature_id = str(feature.get("id", ""))
        if feature_id and feature_id not in seen and point_in_geometry(
            x, y, feature["geometry"]
        ):
            matches.append(feature)
            seen.add(feature_id)
    return matches


def building_points(
    buildings: list[dict[str, str]],
) -> dict[str, tuple[float, float]]:
    points = {}
    for row_number, building in enumerate(buildings, start=2):
        building_id = building["GebaeudeId"].strip()
        points[building_id] = (
            parse_coordinate(building["OstKoordinate"], "OstKoordinate", row_number),
            parse_coordinate(building["NordKoordinate"], "NordKoordinate", row_number),
        )
    return points


def bounds_for_points(
    points: dict[str, tuple[float, float]],
) -> tuple[float, float, float, float]:
    if not points:
        raise ValueError("The buildings CSV contains no buildings")
    xs = [point[0] for point in points.values()]
    ys = [point[1] for point in points.values()]
    return min(xs), min(ys), max(xs), max(ys)


def assign_flood_map(
    points: dict[str, tuple[float, float]],
    bbox: tuple[float, float, float, float],
    buffer_m: float,
) -> dict[str, tuple[str, int]]:
    print(f"Retrieving official water hazard map for LV95 bbox: {bbox}")
    features = fetch_flood_map_features("gefahrengebiet_wasser", bbox, buffer_m)
    cell_index = build_spatial_index(features, bbox, buffer_m)

    results: dict[str, tuple[str, int]] = {}
    for building_id, (x, y) in points.items():
        levels: set[str] = set()
        matches = matching_features(x, y, cell_index)
        for feature in matches:
            level = (feature.get("properties") or {}).get("gefahrenstufe")
            if level:
                levels.add(str(level).strip())
        results[building_id] = (
            "; ".join(sorted(levels, key=str.casefold)),
            len(matches),
        )
    return results


def parse_map_number(value: object, feature_id: str, column: str) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid {column} value in flood map feature {feature_id}: {value!r}"
        ) from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(
            f"Invalid {column} value in flood map feature {feature_id}: {value!r}"
        )
    return number


def write_hazard_scenarios(
    buildings: list[dict[str, str]],
    output_path: Path,
    bbox: tuple[float, float, float, float],
    buffer_m: float,
    points: dict[str, tuple[float, float]],
) -> int:
    features = fetch_flood_map_features("ueberschwemmung_tiefe", bbox, buffer_m)
    cell_index = build_spatial_index(features, bbox, buffer_m)
    building_attributes = {
        row["GebaeudeId"].strip(): row
        for row in buildings
    }
    scenarios: dict[tuple[str, str, str, str], dict[str, object]] = {}

    for building_id, (x, y) in points.items():
        for feature in matching_features(x, y, cell_index):
            feature_id = str(feature["id"])
            properties = feature.get("properties") or {}
            source_id = str(properties.get("prozessquelle") or "").strip()
            return_period = properties.get("jaehrlichkeit")
            if not source_id or return_period is None:
                raise ValueError(
                    f"Flood depth feature {feature_id} is missing "
                    "prozessquelle or jaehrlichkeit"
                )
            extreme = str(bool(properties.get("extremszenario", False))).lower()
            key = building_id, source_id, str(return_period), extreme
            row = scenarios.setdefault(
                key,
                {
                    "GebaeudeId": building_id,
                    "GebaeudeIdentifikation": building_attributes[building_id].get(
                        "GebaeudeIdentifikation", ""
                    ),
                    "OstKoordinate_LV95": building_attributes[building_id][
                        "OstKoordinate"
                    ],
                    "NordKoordinate_LV95": building_attributes[building_id][
                        "NordKoordinate"
                    ],
                    "KoordinatenCRS": "EPSG:2056",
                    "EreignisId": (
                        f"BL-WASSER-{source_id}-{return_period}"
                        f"{'-EXTREM' if extreme == 'true' else ''}"
                    ),
                    "Jaehrlichkeit_Jahre": return_period,
                    "Extremszenario": extreme,
                    "Prozessquelle": source_id,
                    "TeilszenarioWahrscheinlichkeit": properties.get(
                        "teilszenariowahrscheinlichkeit", ""
                    ),
                    "Wassertiefe_OG_m": None,
                    "Wassertiefe_UG_m": None,
                    "GefahrenkartenFeatures": 0,
                },
            )
            probability = properties.get("teilszenariowahrscheinlichkeit", "")
            if probability != row["TeilszenarioWahrscheinlichkeit"]:
                raise ValueError(
                    f"Conflicting teilszenariowahrscheinlichkeit values for "
                    f"event {row['EreignisId']}"
                )
            row["GefahrenkartenFeatures"] = int(row["GefahrenkartenFeatures"]) + 1
            for output_column, source_column in (
                ("Wassertiefe_OG_m", "ueberschwemmung_tiefe_og_in_m"),
                ("Wassertiefe_UG_m", "ueberschwemmung_tiefe_ug_in_m"),
            ):
                depth = parse_map_number(
                    properties.get(source_column), feature_id, source_column
                )
                previous = row[output_column]
                if depth is not None and (previous is None or depth > previous):
                    row[output_column] = depth

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_columns = [
        "GebaeudeId",
        "GebaeudeIdentifikation",
        "OstKoordinate_LV95",
        "NordKoordinate_LV95",
        "KoordinatenCRS",
        "EreignisId",
        "Jaehrlichkeit_Jahre",
        "Extremszenario",
        "Prozessquelle",
        "TeilszenarioWahrscheinlichkeit",
        "Wassertiefe_OG_m",
        "Wassertiefe_UG_m",
        "GefahrenkartenFeatures",
    ]
    with output_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=output_columns)
        writer.writeheader()
        for row in sorted(
            scenarios.values(),
            key=lambda item: (
                str(item["GebaeudeId"]),
                str(item["Jaehrlichkeit_Jahre"]),
                str(item["Prozessquelle"]),
            ),
        ):
            writer.writerow(
                {
                    **row,
                    "Wassertiefe_OG_m": (
                        "" if row["Wassertiefe_OG_m"] is None
                        else f"{row['Wassertiefe_OG_m']:.3f}"
                    ),
                    "Wassertiefe_UG_m": (
                        "" if row["Wassertiefe_UG_m"] is None
                        else f"{row['Wassertiefe_UG_m']:.3f}"
                    ),
                }
            )
    print(f"CLIMADA hazard scenario rows: {len(scenarios)} -> {output_path}")
    return len(scenarios)


def calculate(
    buildings_path: Path,
    claims_path: Path,
    output_path: Path,
    start: date,
    end: date,
    include_hazard_map: bool,
    hazard_buffer_m: float,
    hazard_output_path: Path,
) -> None:
    if end < start:
        raise ValueError("The observation end date must not be before its start date.")

    building_columns, buildings = read_csv(buildings_path)
    require_columns(buildings_path, building_columns, {"GebaeudeId"})
    if include_hazard_map:
        require_columns(
            buildings_path,
            building_columns,
            {"OstKoordinate", "NordKoordinate"},
        )
    claim_columns, claims = read_csv(claims_path)
    require_columns(
        claims_path,
        claim_columns,
        {
            "GebaeudeId",
            "Schadendatum",
            "Schadenart",
            "Schadenursache",
            "IstAbgelehnt",
            LOSS_COLUMN,
        },
    )

    totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    missing_amounts: dict[str, int] = {}
    identifications: dict[str, str] = {}
    known_building_ids: set[str] = set()
    for row_number, building in enumerate(buildings, start=2):
        building_id = (building.get("GebaeudeId") or "").strip()
        if not building_id:
            raise ValueError(f"Missing GebaeudeId on buildings CSV row {row_number}")
        if building_id in known_building_ids:
            raise ValueError(f"Duplicate GebaeudeId in buildings CSV: {building_id}")
        known_building_ids.add(building_id)
        totals[building_id] = Decimal(0)
        counts[building_id] = 0
        missing_amounts[building_id] = 0
        identifications[building_id] = (
            building.get("GebaeudeIdentifikation") or ""
        ).strip()

    hazard_map = {}
    if include_hazard_map:
        points = building_points(buildings)
        bbox = bounds_for_points(points)
        hazard_map = assign_flood_map(points, bbox, hazard_buffer_m)
        write_hazard_scenarios(
            buildings,
            hazard_output_path,
            bbox,
            hazard_buffer_m,
            points,
        )

    flood_claims = 0
    rejected_claims = 0
    out_of_period_claims = 0
    claims_without_amount = 0

    for row_number, claim in enumerate(claims, start=2):
        if (
            normalized(claim.get("Schadenart")) != normalized(FLOOD_TYPE)
            or normalized(claim.get("Schadenursache")) != normalized(FLOOD_CAUSE)
        ):
            continue
        flood_claims += 1

        building_id = (claim.get("GebaeudeId") or "").strip()
        if building_id not in known_building_ids:
            raise ValueError(
                f"Flood claim on claims CSV row {row_number} references unknown "
                f"GebaeudeId {building_id!r}"
            )
        claim_identification = (
            claim.get("GebaeudeIdentifikation") or ""
        ).strip()
        if (
            claim_identification
            and identifications.get(building_id)
            and claim_identification != identifications[building_id]
        ):
            raise ValueError(
                f"GebaeudeIdentifikation mismatch for GebaeudeId {building_id!r}"
            )

        if is_rejected(claim.get("IstAbgelehnt", ""), row_number):
            rejected_claims += 1
            continue
        claim_date = parse_date(claim.get("Schadendatum", ""), row_number)
        if claim_date < start or claim_date > end:
            out_of_period_claims += 1
            continue

        amount = parse_amount(claim.get(LOSS_COLUMN, ""), row_number)
        if amount is None:
            claims_without_amount += 1
            missing_amounts[building_id] += 1
            continue
        totals[building_id] += amount
        counts[building_id] += 1

    observed_years = Decimal((end - start).days + 1) / Decimal("365.2425")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_columns = building_columns + [
        "HistorischeHochwasserSchadenfaelle",
        "HistorischeHochwasserFaelleOhneBetrag",
        "HistorischerHochwasserschadenCHF",
        "HistorischerHochwasserJahresverlustCHF",
    ]
    if include_hazard_map:
        output_columns += [
            "GefahrengebietWasserStufe",
            "GefahrengebietWasserTreffer",
        ]
    with output_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=output_columns)
        writer.writeheader()
        for building in buildings:
            building_id = building["GebaeudeId"].strip()
            row = {
                **building,
                "HistorischeHochwasserSchadenfaelle": counts[building_id],
                "HistorischeHochwasserFaelleOhneBetrag": missing_amounts[building_id],
                "HistorischerHochwasserschadenCHF": f"{totals[building_id]:.2f}",
                "HistorischerHochwasserJahresverlustCHF": (
                    f"{totals[building_id] / observed_years:.2f}"
                ),
            }
            if include_hazard_map:
                level, matches = hazard_map[building_id]
                row["GefahrengebietWasserStufe"] = level
                row["GefahrengebietWasserTreffer"] = matches
            writer.writerow(row)

    total_loss = sum(totals.values(), Decimal(0))
    print(f"Buildings in output: {len(buildings)}")
    print(f"Flood claims (Elementarschaden / Hochwasser): {flood_claims}")
    print(f"Rejected flood claims excluded: {rejected_claims}")
    print(f"Flood claims outside observation period: {out_of_period_claims}")
    print(f"Flood claims with no estimate excluded: {claims_without_amount}")
    print(f"Observation period: {start.isoformat()} to {end.isoformat()}")
    print(f"Annualized historical flood loss (all buildings): CHF {total_loss / observed_years:.2f}")
    print(f"Per-building results: {output_path}")
    if include_hazard_map:
        print(
            "Water hazard map: "
            f"{FLOOD_MAP_ITEMS_URL.format(collection_id='gefahrengebiet_wasser')}"
        )
        print(
            "Numeric depth scenarios are exported, but no CLIMADA frequency "
            "or impact calculation is performed."
        )
    print("This is not a CLIMADA hazard-impact calculation.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Calculate an empirical historical flood-loss benchmark per building."
    )
    parser.add_argument("--buildings", type=Path, default=DEFAULT_BUILDINGS)
    parser.add_argument("--claims", type=Path, default=DEFAULT_CLAIMS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--hazard-scenarios-output",
        type=Path,
        default=DEFAULT_HAZARD_OUTPUT,
        help="Output CSV for per-building water-depth scenario intensities.",
    )
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(1996, 1, 1))
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(2026, 12, 15))
    parser.add_argument(
        "--include-hazard-map",
        action="store_true",
        help="Fetch the official BL water hazard zones and spatially match buildings.",
    )
    parser.add_argument(
        "--hazard-buffer-m",
        type=float,
        default=100.0,
        help="Expand the API query bbox by this many LV95 metres (default: 100).",
    )
    args = parser.parse_args()
    if args.hazard_buffer_m < 0 or not math.isfinite(args.hazard_buffer_m):
        parser.error("--hazard-buffer-m must be a finite non-negative number")
    if args.include_hazard_map and (
        args.output.resolve() == args.hazard_scenarios_output.resolve()
    ):
        parser.error("--output and --hazard-scenarios-output must be different files")
    calculate(
        args.buildings,
        args.claims,
        args.output,
        args.start_date,
        args.end_date,
        args.include_hazard_map,
        args.hazard_buffer_m,
        args.hazard_scenarios_output,
    )


if __name__ == "__main__":
    main()