"""
================================================================================
VORBEREITUNG DER WASSER-RISIKODATEN FÜR CLIMADA – BASEL-LANDSCHAFT
================================================================================

Beschreibung:
    Bereitet Gebäudedaten und historische Hochwasserschäden vor, ordnet
    optional Gefahrenkarten-Szenarien den Gebäuden zu und erstellt einen
    Bericht über die Voraussetzungen für eine spätere CLIMADA-EAD-Berechnung.

Filter und Annahmen:
    Gebäude ohne Neuwert oder mit einem Neuwert unter CHF 20'000 werden
    ausgeschlossen. Die Kantonszugehörigkeit wird gemäss fachlicher Vorgabe
    als Basel-Landschaft (BL) angenommen. Für vorbereitete Gebäudedaten werden
    gespeicherte Originalkoordinaten verwendet, nicht der Worst-Case-Punkt.

Wichtig:
    Dieses Skript berechnet aktuell keinen modellierten EAD. Dafür fehlen noch
    Ereignishäufigkeiten und geeignete Vulnerabilitätsfunktionen; ausserdem
    muss die CLIMADA-Hazard-/Impact-Berechnung ergänzt werden. Der
    annualisierte historische Schaden ist nur ein Vergleichswert.

Struktur:
    1. Bibliotheken
    2. Konfiguration und Standardpfade
    3. Datenmodell für historische Referenzergebnisse
    4. Gebäude-Exposures prüfen und filtern
    5. Historische Hochwasserschäden zusammenfassen
    6. Hazard-, Häufigkeits- und Vulnerabilitätsdaten prüfen
    7. Readiness-Bericht und CSV-Dateien schreiben
    8. Gesamtablauf der Datenaufbereitung
    9. Kommandozeile und Start
================================================================================
"""

# 1. Bibliotheken
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from climada_berechnung import (
    DEFAULT_HAZARD_OUTPUT,
    bounds_for_points,
    is_rejected,
    normalized,
    parse_amount,
    parse_coordinate,
    parse_date,
    read_csv,
    require_columns,
    write_hazard_scenarios,
)


# 2. Konfiguration und Standardpfade
# 2.1 Ein- und Ausgabedateien
ROOT = Path(__file__).resolve().parent
# TODO: Für produktive Läufe die Dummy-Dateien durch reale Quelldateien ersetzen.
# TODO: Speicherpfade anpassen, wenn Ein- oder Ausgaben an anderen Orten liegen.
DEFAULT_BUILDINGS = ROOT / "Datendummyi" / "gebaeudestamm_dummy.csv"
DEFAULT_CLAIMS = ROOT / "Datendummyi" / "historische_schaeden.csv"
DEFAULT_EXPOSURES_OUTPUT = ROOT / "Datendummyi" / "ead_wasser_bl_exposures.csv"
DEFAULT_HISTORICAL_OUTPUT = (
    ROOT / "Datendummyi" / "ead_wasser_bl_historische_referenz.csv"
)
DEFAULT_READINESS_OUTPUT = ROOT / "Datendummyi" / "ead_wasser_bl_bereitschaft.json"

# 2.2 Fachliche Filter und Annahmen
# TODO: Spaltenname, Schadenursache und Schadenart an die realen Claims anpassen.
LOSS_COLUMN = "GeschaetzterLeistungBetrag"
FLOOD_CAUSE = "Hochwasser"
FLOOD_TYPE = "Elementarschaden"
OBSERVATION_YEAR_DAYS = Decimal("365.2425")
# TODO: Schwellenwert nur ändern, wenn die fachliche Filterregel angepasst wird.
MINIMUM_BUILDING_VALUE_CHF = Decimal("20000")
# TODO: Nur anpassen, falls künftig ein anderer Kanton ausgewertet wird.
ASSUMED_CANTON = "BL"


# 3. Datenmodell für die historische Referenz
@dataclass
class HistoricalSummary:
    rows: list[dict[str, str]]
    totals: dict[str, Decimal]
    counts: dict[str, int]
    missing_amounts: dict[str, int]
    statistics: dict[str, int]
    observed_years: Decimal


# 4. Gebäude-Exposures prüfen und filtern
# 4.1 Koordinaten aus Roh- oder vorbereiteter CSV auswählen
def _source_coordinates(
    buildings_path: Path,
    columns: list[str],
) -> tuple[str, str]:
    original_x = "OstKoordinate_Original"
    original_y = "NordKoordinate_Original"
    if (original_x in columns) != (original_y in columns):
        raise ValueError(
            f"{buildings_path} must contain both {original_x} and {original_y}."
        )
    if original_x in columns:
        return original_x, original_y
    return "OstKoordinate", "NordKoordinate"


# 4.2 Gebäudewerte prüfen und nicht geeignete Gebäude ausschliessen
def prepare_exposures(
    buildings_path: Path,
    columns: list[str],
    buildings: list[dict[str, str]],
) -> tuple[
    list[dict[str, str]],
    dict[str, tuple[float, float]],
    dict[str, int],
    set[str],
]:
    x_column, y_column = _source_coordinates(buildings_path, columns)
    require_columns(
        buildings_path,
        columns,
        {"GebaeudeId", "GebaeudeNeuwert", x_column, y_column},
    )

    exposure_rows: list[dict[str, str]] = []
    points: dict[str, tuple[float, float]] = {}
    ids: set[str] = set()
    value_count = 0
    excluded_missing_value_count = 0
    excluded_below_minimum_count = 0

    for row_number, building in enumerate(buildings, start=2):
        building_id = (building.get("GebaeudeId") or "").strip()
        if not building_id:
            raise ValueError(f"Missing GebaeudeId on buildings CSV row {row_number}")
        if building_id in ids:
            raise ValueError(f"Duplicate GebaeudeId in buildings CSV: {building_id}")
        ids.add(building_id)

        raw_value = (building.get("GebaeudeNeuwert") or "").strip()
        if not raw_value:
            excluded_missing_value_count += 1
            continue
        try:
            building_value = Decimal(raw_value)
        except InvalidOperation as exc:
            raise ValueError(
                "Invalid GebaeudeNeuwert on buildings CSV row "
                f"{row_number}: {raw_value!r}"
            ) from exc
        if not building_value.is_finite() or building_value < 0:
            raise ValueError(
                "GebaeudeNeuwert must be a non-negative number on buildings "
                f"CSV row {row_number}: {raw_value!r}"
            )
        if building_value < MINIMUM_BUILDING_VALUE_CHF:
            excluded_below_minimum_count += 1
            continue

        x = parse_coordinate(building.get(x_column, ""), x_column, row_number)
        y = parse_coordinate(building.get(y_column, ""), y_column, row_number)
        points[building_id] = (x, y)
        formatted_value = f"{building_value:.2f}"
        exposure_status = "value_available"
        value_count += 1

        exposure_rows.append(
            {
                "GebaeudeId": building_id,
                "GebaeudeIdentifikation": (
                    building.get("GebaeudeIdentifikation") or ""
                ).strip(),
                "EGID": (building.get("EGID") or "").strip(),
                "Gebaeudeklasse": (building.get("GebaeudeBezeichnung") or "").strip(),
                "GebaeudeNeuwert_CHF": formatted_value,
                "OstKoordinate_LV95": f"{x:.3f}",
                "NordKoordinate_LV95": f"{y:.3f}",
                "KoordinatenCRS": "EPSG:2056",
                "Baujahr": (building.get("Baujahr") or "").strip(),
                "KubaturTotal": (building.get("KubaturTotal") or "").strip(),
                "WorstCaseStatus": (building.get("WorstCaseStatus") or "").strip(),
                "WorstCaseWassertiefe_m": (
                    building.get("WorstCaseWassertiefe_m") or ""
                ).strip(),
                "Expositionsstatus": exposure_status,
            }
        )

    statistics = {
        "buildings_total": len(buildings),
        "buildings_included": len(exposure_rows),
        "buildings_with_eligible_value": value_count,
        "buildings_excluded_missing_value": excluded_missing_value_count,
        "buildings_excluded_below_minimum_value": excluded_below_minimum_count,
        "minimum_building_value_chf": int(MINIMUM_BUILDING_VALUE_CHF),
    }
    return exposure_rows, points, statistics, ids


# 5. Historische Hochwasserschäden zusammenfassen
def summarize_historical_losses(
    buildings: list[dict[str, str]],
    claims: list[dict[str, str]],
    start: date,
    end: date,
    known_building_ids: set[str] | None = None,
) -> HistoricalSummary:
    if end < start:
        raise ValueError("The observation end date must not be before its start date.")

    totals: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    missing_amounts: dict[str, int] = {}
    identifications: dict[str, str] = {}
    for row_number, building in enumerate(buildings, start=2):
        building_id = (building.get("GebaeudeId") or "").strip()
        if not building_id:
            raise ValueError(f"Missing GebaeudeId on buildings CSV row {row_number}")
        if building_id in totals:
            raise ValueError(f"Duplicate GebaeudeId in buildings CSV: {building_id}")
        totals[building_id] = Decimal(0)
        counts[building_id] = 0
        missing_amounts[building_id] = 0
        identifications[building_id] = (
            building.get("GebaeudeIdentifikation") or ""
        ).strip()

    statistics = {
        "flood_claims": 0,
        "rejected_claims": 0,
        "out_of_period_claims": 0,
        "claims_without_amount": 0,
        "claims_excluded_by_building_filter": 0,
    }

    for row_number, claim in enumerate(claims, start=2):
        if (
            normalized(claim.get("Schadenart")) != normalized(FLOOD_TYPE)
            or normalized(claim.get("Schadenursache")) != normalized(FLOOD_CAUSE)
        ):
            continue
        statistics["flood_claims"] += 1

        building_id = (claim.get("GebaeudeId") or "").strip()
        if building_id not in totals:
            if known_building_ids is not None and building_id in known_building_ids:
                statistics["claims_excluded_by_building_filter"] += 1
                continue
            raise ValueError(
                f"Flood claim on claims CSV row {row_number} references unknown "
                f"GebaeudeId {building_id!r}"
            )
        claim_identification = (
            claim.get("GebaeudeIdentifikation") or ""
        ).strip()
        if (
            claim_identification
            and identifications[building_id]
            and claim_identification != identifications[building_id]
        ):
            raise ValueError(
                f"GebaeudeIdentifikation mismatch for GebaeudeId {building_id!r}"
            )

        if is_rejected(claim.get("IstAbgelehnt", ""), row_number):
            statistics["rejected_claims"] += 1
            continue
        claim_date = parse_date(claim.get("Schadendatum", ""), row_number)
        if claim_date < start or claim_date > end:
            statistics["out_of_period_claims"] += 1
            continue

        amount = parse_amount(claim.get(LOSS_COLUMN, ""), row_number)
        if amount is None:
            statistics["claims_without_amount"] += 1
            missing_amounts[building_id] += 1
            continue
        totals[building_id] += amount
        counts[building_id] += 1

    observed_years = Decimal((end - start).days + 1) / OBSERVATION_YEAR_DAYS
    output_rows = []
    for building in buildings:
        building_id = building["GebaeudeId"].strip()
        output_rows.append(
            {
                **building,
                "HistorischeHochwasserSchadenfaelle": str(counts[building_id]),
                "HistorischeHochwasserFaelleOhneBetrag": str(
                    missing_amounts[building_id]
                ),
                "HistorischerHochwasserschadenCHF": f"{totals[building_id]:.2f}",
                "HistorischerHochwasserJahresverlustCHF": (
                    f"{totals[building_id] / observed_years:.2f}"
                ),
            }
        )

    return HistoricalSummary(
        rows=output_rows,
        totals=totals,
        counts=counts,
        missing_amounts=missing_amounts,
        statistics=statistics,
        observed_years=observed_years,
    )


# 6. Voraussetzungen für eine spätere CLIMADA-Berechnung prüfen
# 6.1 Jährliche Ereignishäufigkeiten prüfen
def _validate_event_frequencies(
    path: Path | None,
    expected_event_ids: set[str],
) -> tuple[bool, list[str]]:
    if path is None:
        return False, sorted(expected_event_ids)
    # TODO: Jährliche Häufigkeiten fachlich herleiten; nicht ungeprüft 1/Jährlichkeit setzen.
    columns, rows = read_csv(path)
    require_columns(path, columns, {"EreignisId", "JaehrlicheHaeufigkeit"})

    frequencies: dict[str, Decimal] = {}
    for row_number, row in enumerate(rows, start=2):
        event_id = (row.get("EreignisId") or "").strip()
        if not event_id:
            raise ValueError(f"Missing EreignisId on frequency CSV row {row_number}")
        if event_id in frequencies:
            raise ValueError(f"Duplicate EreignisId in frequency CSV: {event_id}")
        raw_frequency = (row.get("JaehrlicheHaeufigkeit") or "").strip()
        try:
            frequency = Decimal(raw_frequency)
        except InvalidOperation as exc:
            raise ValueError(
                f"Invalid JaehrlicheHaeufigkeit on frequency CSV row "
                f"{row_number}: {raw_frequency!r}"
            ) from exc
        if not frequency.is_finite() or frequency <= 0:
            raise ValueError(
                "JaehrlicheHaeufigkeit must be a finite positive number on "
                f"frequency CSV row {row_number}: {raw_frequency!r}"
            )
        frequencies[event_id] = frequency
    return True, sorted(expected_event_ids.difference(frequencies))


# 6.2 Tiefen-Schadensfunktionen und Gebäudeklassen prüfen
def _validate_vulnerability_table(
    path: Path | None,
    required_classes: set[str],
) -> tuple[bool, list[str]]:
    if path is None:
        return False, sorted(required_classes)
    # TODO: Kurven müssen fachlich kalibriert und für die verwendeten Klassen passend sein.
    columns, rows = read_csv(path)
    require_columns(
        path,
        columns,
        {"Gebaeudeklasse", "Wassertiefe_m", "Schadensanteil"},
    )

    depths_by_class: dict[str, set[Decimal]] = {}
    seen_points: set[tuple[str, Decimal]] = set()
    for row_number, row in enumerate(rows, start=2):
        building_class = (row.get("Gebaeudeklasse") or "").strip()
        if not building_class:
            raise ValueError(
                f"Missing Gebaeudeklasse on vulnerability CSV row {row_number}"
            )
        values: dict[str, Decimal] = {}
        for column in ("Wassertiefe_m", "Schadensanteil"):
            raw_value = (row.get(column) or "").strip()
            try:
                values[column] = Decimal(raw_value)
            except InvalidOperation as exc:
                raise ValueError(
                    f"Invalid {column} on vulnerability CSV row "
                    f"{row_number}: {raw_value!r}"
                ) from exc
            if not values[column].is_finite():
                raise ValueError(
                    f"{column} must be finite on vulnerability CSV row {row_number}"
                )

        depth = values["Wassertiefe_m"]
        damage_ratio = values["Schadensanteil"]
        if depth < 0 or not Decimal(0) <= damage_ratio <= Decimal(1):
            raise ValueError(
                "Vulnerability depths must be non-negative and damage ratios "
                f"must be between 0 and 1 (CSV row {row_number})."
            )
        key = (building_class, depth)
        if key in seen_points:
            raise ValueError(
                "Duplicate vulnerability point for "
                f"{building_class!r} at {depth} m."
            )
        seen_points.add(key)
        depths_by_class.setdefault(building_class, set()).add(depth)

    insufficient_curves = sorted(
        building_class
        for building_class, depths in depths_by_class.items()
        if len(depths) < 2
    )
    if insufficient_curves:
        raise ValueError(
            "Each vulnerability class needs at least two depth points: "
            + ", ".join(insufficient_curves)
        )
    missing_classes = sorted(required_classes.difference(depths_by_class))
    return True, missing_classes


# 6.3 Gefahrenkarten-Szenarien und Wassertiefen prüfen
def inspect_hazard_scenarios(
    path: Path | None,
    building_ids: set[str],
) -> dict[str, object]:
    if path is None or not path.is_file():
        return {
            "scenario_rows": 0,
            "event_ids": [],
            "rows_without_depth": 0,
            "scenario_file_available": False,
        }

    columns, rows = read_csv(path)
    require_columns(
        path,
        columns,
        {
            "GebaeudeId",
            "EreignisId",
            "Jaehrlichkeit_Jahre",
            "Wassertiefe_OG_m",
            "Wassertiefe_UG_m",
        },
    )
    event_ids: set[str] = set()
    seen_scenarios: set[tuple[str, str]] = set()
    rows_without_depth = 0

    for row_number, row in enumerate(rows, start=2):
        building_id = (row.get("GebaeudeId") or "").strip()
        event_id = (row.get("EreignisId") or "").strip()
        return_period = (row.get("Jaehrlichkeit_Jahre") or "").strip()
        if building_id not in building_ids:
            raise ValueError(
                f"Hazard scenario on CSV row {row_number} references unknown "
                f"GebaeudeId {building_id!r}"
            )
        if not event_id:
            raise ValueError(f"Missing EreignisId on hazard CSV row {row_number}")
        if not return_period:
            raise ValueError(
                f"Missing Jaehrlichkeit_Jahre on hazard CSV row {row_number}"
            )
        key = (building_id, event_id)
        if key in seen_scenarios:
            raise ValueError(
                "Duplicate building/event combination in hazard scenario CSV: "
                f"{building_id!r}/{event_id!r}"
            )
        seen_scenarios.add(key)
        event_ids.add(event_id)

        has_depth = False
        for column in ("Wassertiefe_OG_m", "Wassertiefe_UG_m"):
            raw_depth = (row.get(column) or "").strip()
            if not raw_depth:
                continue
            try:
                depth = float(raw_depth)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid {column} on hazard CSV row {row_number}: "
                    f"{raw_depth!r}"
                ) from exc
            if not math.isfinite(depth) or depth < 0:
                raise ValueError(
                    f"{column} must be finite and non-negative on hazard CSV "
                    f"row {row_number}: {raw_depth!r}"
                )
            has_depth = True
        if not has_depth:
            rows_without_depth += 1

    return {
        "scenario_rows": len(rows),
        "event_ids": sorted(event_ids),
        "rows_without_depth": rows_without_depth,
        "scenario_file_available": bool(rows),
    }


# 6.4 Fehlende Voraussetzungen als Readiness-Status ausweisen
def assess_readiness(
    scenario_statistics: dict[str, object],
    missing_frequency_events: list[str],
    missing_vulnerability_classes: list[str],
    frequency_table_available: bool,
    vulnerability_table_available: bool,
    climada_available: bool,
) -> dict[str, object]:
    blockers: list[str] = []
    if not scenario_statistics["scenario_file_available"]:
        blockers.append("No usable flood-depth scenario table is available.")
    elif scenario_statistics["rows_without_depth"]:
        blockers.append(
            f"{scenario_statistics['rows_without_depth']} hazard rows have no "
            "numeric water depth."
        )
    if not frequency_table_available:
        blockers.append("Annual event frequencies have not been supplied.")
    elif missing_frequency_events:
        blockers.append(
            "Annual frequencies are missing for event IDs: "
            + ", ".join(missing_frequency_events)
        )
    if not vulnerability_table_available:
        blockers.append("No depth-damage vulnerability table has been supplied.")
    elif missing_vulnerability_classes:
        blockers.append(
            "Vulnerability curves are missing for building classes: "
            + ", ".join(missing_vulnerability_classes)
        )
    if not climada_available:
        blockers.append("The CLIMADA package is not installed in this Python environment.")

    # TODO: CLIMADA Hazard, Exposure und Impact berechnen und den EAD aggregieren.
    blockers.append(
        "The CLIMADA Hazard/Exposure/Impact calculation is not implemented in "
        "this preparation scaffold."
    )
    return {
        "status": "blocked",
        "ead_calculated": False,
        "blockers": blockers,
    }


# 7. CSV-Ausgaben und Dateipfade verwalten
def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _guard_output_paths(input_paths: list[Path], output_paths: list[Path]) -> None:
    resolved_inputs = {path.resolve() for path in input_paths}
    for output_path in output_paths:
        if output_path.resolve() in resolved_inputs:
            raise ValueError(f"Output path must not overwrite an input file: {output_path}")
    if len({path.resolve() for path in output_paths}) != len(output_paths):
        raise ValueError("Output paths must be different from each other.")


# 8. Gesamtablauf der Datenaufbereitung
def prepare(
    buildings_path: Path,
    claims_path: Path,
    scenario_path: Path,
    frequency_path: Path | None,
    vulnerability_path: Path | None,
    exposures_output: Path,
    historical_output: Path,
    readiness_output: Path,
    start: date,
    end: date,
    include_hazard_map: bool,
    hazard_buffer_m: float,
) -> dict[str, object]:
    input_paths = [buildings_path, claims_path, scenario_path]
    if frequency_path is not None:
        input_paths.append(frequency_path)
    if vulnerability_path is not None:
        input_paths.append(vulnerability_path)
    if include_hazard_map:
        protected_map_inputs = [buildings_path, claims_path]
        if frequency_path is not None:
            protected_map_inputs.append(frequency_path)
        if vulnerability_path is not None:
            protected_map_inputs.append(vulnerability_path)
        _guard_output_paths(protected_map_inputs, [scenario_path])
    _guard_output_paths(
        input_paths,
        [exposures_output, historical_output, readiness_output],
    )

    # 8.1 Gebäude einlesen, filtern und Exposures vorbereiten
    building_columns, buildings = read_csv(buildings_path)
    exposure_rows, points, exposure_statistics, all_building_ids = prepare_exposures(
        buildings_path, building_columns, buildings
    )
    if not points:
        raise ValueError("The buildings CSV contains no buildings.")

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

    # 8.2 Historische Schäden für die eingeschlossenen Gebäude referenzieren
    historical = summarize_historical_losses(
        [building for building in buildings if building["GebaeudeId"].strip() in points],
        claims,
        start,
        end,
        known_building_ids=all_building_ids,
    )

    # 8.3 Gefahrenkarten-Szenarien optional abrufen und zuordnen
    if include_hazard_map:
        map_buildings = []
        for building in buildings:
            building_id = building["GebaeudeId"].strip()
            if building_id not in points:
                continue
            x, y = points[building_id]
            map_buildings.append(
                {
                    **building,
                    "OstKoordinate": f"{x:.3f}",
                    "NordKoordinate": f"{y:.3f}",
                }
            )
        write_hazard_scenarios(
            map_buildings,
            scenario_path,
            bounds_for_points(points),
            hazard_buffer_m,
            points,
        )

    # 8.4 Szenarien sowie Häufigkeits- und Vulnerabilitätsdaten prüfen
    scenario_statistics = inspect_hazard_scenarios(
        scenario_path,
        set(points),
    )
    expected_event_ids = set(scenario_statistics["event_ids"])
    frequency_available, missing_frequency_events = _validate_event_frequencies(
        frequency_path,
        expected_event_ids,
    )
    building_classes = {
        row["Gebaeudeklasse"] for row in exposure_rows if row["Gebaeudeklasse"]
    }
    # TODO: Bei Bedarf GebaeudeBezeichnung auf fachlich definierte Vulnerabilitätsklassen mappen.
    vulnerability_available, missing_vulnerability_classes = (
        _validate_vulnerability_table(vulnerability_path, building_classes)
    )
    climada_available = importlib.util.find_spec("climada") is not None
    readiness = assess_readiness(
        scenario_statistics,
        missing_frequency_events,
        missing_vulnerability_classes,
        frequency_available,
        vulnerability_available,
        climada_available,
    )

    # 8.5 Vorbereitete Tabellen und Bereitschaftsbericht exportieren
    exposure_columns = [
        "GebaeudeId",
        "GebaeudeIdentifikation",
        "EGID",
        "Gebaeudeklasse",
        "GebaeudeNeuwert_CHF",
        "OstKoordinate_LV95",
        "NordKoordinate_LV95",
        "KoordinatenCRS",
        "Baujahr",
        "KubaturTotal",
        "WorstCaseStatus",
        "WorstCaseWassertiefe_m",
        "Expositionsstatus",
    ]
    historical_columns = building_columns + [
        "HistorischeHochwasserSchadenfaelle",
        "HistorischeHochwasserFaelleOhneBetrag",
        "HistorischerHochwasserschadenCHF",
        "HistorischerHochwasserJahresverlustCHF",
    ]
    write_csv(exposures_output, exposure_columns, exposure_rows)
    write_csv(historical_output, historical_columns, historical.rows)

    readiness_report: dict[str, object] = {
        "gebiet": "Kanton Basel-Landschaft",
        "beobachtungszeitraum": {
            "von": start.isoformat(),
            "bis": end.isoformat(),
            "jahre": str(historical.observed_years),
        },
        "inputs": {
            "gebaeude": str(buildings_path),
            "schaeden": str(claims_path),
            "gefahren_szenarien": (
                str(scenario_path) if scenario_statistics["scenario_file_available"] else None
            ),
            "ereignishaeufigkeiten": (
                str(frequency_path) if frequency_available else None
            ),
            "vulnerabilitaet": (
                str(vulnerability_path) if vulnerability_available else None
            ),
        },
        "exposure": exposure_statistics,
        "kanton": ASSUMED_CANTON,
        "kantonszugehoerigkeit_basis": (
            "fachliche Vorgabe des Nutzers; nicht als CSV-Feld enthalten"
        ),
        "historische_schaeden": historical.statistics,
        "gefahren_szenarien": scenario_statistics,
        "climada_verfuegbar": climada_available,
        "historischer_jahresverlust_chf": f"{sum(historical.totals.values(), Decimal(0)) / historical.observed_years:.2f}",
        "referenz_hinweis": (
            "Der annualisierte historische Verlust ist ein Vergleichswert und "
            "kein CLIMADA-EAD."
        ),
        "outputs": {
            "exposures": str(exposures_output),
            "historische_referenz": str(historical_output),
        },
        **readiness,
    }
    readiness_output.parent.mkdir(parents=True, exist_ok=True)
    with readiness_output.open("w", encoding="utf-8") as file:
        json.dump(readiness_report, file, ensure_ascii=False, indent=2)
        file.write("\n")

    print(f"CLIMADA-oriented exposures: {len(exposure_rows)} -> {exposures_output}")
    print(f"Historical reference: {historical_output}")
    print(f"EAD readiness report: {readiness_output}")
    print(f"EAD calculated: {readiness['ead_calculated']}")
    for blocker in readiness["blockers"]:
        print(f"Blocked: {blocker}")
    return readiness_report


# 9. Kommandozeile und Start
def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Prepare Basel-Landschaft flood risk inputs and report whether a "
            "CLIMADA EAD calculation is ready."
        )
    )
    parser.add_argument("--buildings", type=Path, default=DEFAULT_BUILDINGS)
    parser.add_argument("--claims", type=Path, default=DEFAULT_CLAIMS)
    # TODO: Szenario-CSV-Pfad an die tatsächlich erzeugte oder gelieferte Datei anpassen.
    parser.add_argument("--hazard-scenarios", type=Path, default=DEFAULT_HAZARD_OUTPUT)
    # TODO: Datei mit fachlich bestimmten Häufigkeiten für alle Ereignis-IDs bereitstellen.
    parser.add_argument(
        "--event-frequencies",
        type=Path,
        help="CSV with EreignisId and JaehrlicheHaeufigkeit columns.",
    )
    # TODO: Kalibrierte Tiefen-Schadenskurven für alle Gebäudeklassen bereitstellen.
    parser.add_argument(
        "--vulnerability-table",
        type=Path,
        help=(
            "CSV with Gebaeudeklasse, Wassertiefe_m and Schadensanteil columns."
        ),
    )
    parser.add_argument(
        "--exposures-output",
        type=Path,
        default=DEFAULT_EXPOSURES_OUTPUT,
    )
    parser.add_argument(
        "--historical-output",
        type=Path,
        default=DEFAULT_HISTORICAL_OUTPUT,
    )
    parser.add_argument(
        "--readiness-output",
        type=Path,
        default=DEFAULT_READINESS_OUTPUT,
    )
    # TODO: Beobachtungszeitraum anhand des tatsächlichen Schadendaten-Zeitraums setzen.
    parser.add_argument("--start-date", type=date.fromisoformat, default=date(1996, 1, 1))
    parser.add_argument("--end-date", type=date.fromisoformat, default=date(2026, 12, 15))
    # TODO: Vor Nutzung Datenquelle, Abdeckung und Szenario-Interpretation verifizieren.
    parser.add_argument(
        "--include-hazard-map",
        action="store_true",
        help=(
            "Fetch and spatially assign official water-depth scenarios using "
            "the existing climada_berechnung map integration."
        ),
    )
    # TODO: Nur ändern, wenn der räumliche Abfragepuffer fachlich angepasst werden muss.
    parser.add_argument("--hazard-buffer-m", type=float, default=100.0)
    args = parser.parse_args()
    if not math.isfinite(args.hazard_buffer_m) or args.hazard_buffer_m < 0:
        parser.error("--hazard-buffer-m must be finite and non-negative")
    prepare(
        args.buildings,
        args.claims,
        args.hazard_scenarios,
        args.event_frequencies,
        args.vulnerability_table,
        args.exposures_output,
        args.historical_output,
        args.readiness_output,
        args.start_date,
        args.end_date,
        args.include_hazard_map,
        args.hazard_buffer_m,
    )


if __name__ == "__main__":
    main()
