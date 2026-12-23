import csv
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from climada_ead_wasser_bl import prepare


class EadPreparationTests(unittest.TestCase):
    def test_prepared_coordinates_and_historical_losses_are_exported_without_ead(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            buildings_path = root / "buildings.csv"
            claims_path = root / "claims.csv"
            scenario_path = root / "missing_scenarios.csv"
            exposures_path = root / "exposures.csv"
            historical_path = root / "historical.csv"
            readiness_path = root / "readiness.json"

            with buildings_path.open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=[
                        "GebaeudeId",
                        "GebaeudeIdentifikation",
                        "EGID",
                        "GebaeudeBezeichnung",
                        "GebaeudeNeuwert",
                        "OstKoordinate",
                        "NordKoordinate",
                        "OstKoordinate_Original",
                        "NordKoordinate_Original",
                        "WorstCaseStatus",
                        "WorstCaseWassertiefe_m",
                    ],
                )
                writer.writeheader()
                writer.writerows(
                    [
                        {
                            "GebaeudeId": "1",
                            "GebaeudeIdentifikation": "GEB-1",
                            "EGID": "123",
                            "GebaeudeBezeichnung": "Wohnhaus",
                            "GebaeudeNeuwert": "",
                            "OstKoordinate": "2600100",
                            "NordKoordinate": "1200100",
                            "OstKoordinate_Original": "2600000",
                            "NordKoordinate_Original": "1200000",
                            "WorstCaseStatus": "ok",
                            "WorstCaseWassertiefe_m": "1.2",
                        },
                        {
                            "GebaeudeId": "2",
                            "GebaeudeIdentifikation": "GEB-2",
                            "EGID": "124",
                            "GebaeudeBezeichnung": "Wohnhaus",
                            "GebaeudeNeuwert": "19999.99",
                            "OstKoordinate": "2600200",
                            "NordKoordinate": "1200200",
                            "OstKoordinate_Original": "2600200",
                            "NordKoordinate_Original": "1200200",
                            "WorstCaseStatus": "ok",
                            "WorstCaseWassertiefe_m": "0.5",
                        },
                        {
                            "GebaeudeId": "3",
                            "GebaeudeIdentifikation": "GEB-3",
                            "EGID": "125",
                            "GebaeudeBezeichnung": "Wohnhaus",
                            "GebaeudeNeuwert": "20000",
                            "OstKoordinate": "2600300",
                            "NordKoordinate": "1200300",
                            "OstKoordinate_Original": "2600300",
                            "NordKoordinate_Original": "1200300",
                            "WorstCaseStatus": "ok",
                            "WorstCaseWassertiefe_m": "0.7",
                        },
                    ]
                )

            with claims_path.open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=[
                        "GebaeudeId",
                        "GebaeudeIdentifikation",
                        "Schadendatum",
                        "Schadenart",
                        "Schadenursache",
                        "IstAbgelehnt",
                        "GeschaetzterLeistungBetrag",
                    ],
                )
                writer.writeheader()
                writer.writerows(
                    [
                        {
                            "GebaeudeId": str(building_id),
                            "GebaeudeIdentifikation": f"GEB-{building_id}",
                            "Schadendatum": "2020-01-01",
                            "Schadenart": "Elementarschaden",
                            "Schadenursache": "Hochwasser",
                            "IstAbgelehnt": "False",
                            "GeschaetzterLeistungBetrag": "1200",
                        }
                        for building_id in (1, 2, 3)
                    ]
                )

            report = prepare(
                buildings_path,
                claims_path,
                scenario_path,
                None,
                None,
                exposures_path,
                historical_path,
                readiness_path,
                date(2020, 1, 1),
                date(2020, 1, 1),
                False,
                100.0,
            )

            with exposures_path.open(encoding="utf-8", newline="") as file:
                exposures = list(csv.DictReader(file))
            with historical_path.open(encoding="utf-8", newline="") as file:
                historical_rows = list(csv.DictReader(file))
            saved_report = json.loads(readiness_path.read_text(encoding="utf-8"))

        self.assertEqual(len(exposures), 1)
        self.assertEqual(exposures[0]["GebaeudeId"], "3")
        self.assertEqual(exposures[0]["OstKoordinate_LV95"], "2600300.000")
        self.assertEqual(exposures[0]["NordKoordinate_LV95"], "1200300.000")
        self.assertEqual(exposures[0]["Expositionsstatus"], "value_available")
        self.assertEqual(len(historical_rows), 1)
        self.assertEqual(historical_rows[0]["GebaeudeId"], "3")
        self.assertEqual(
            historical_rows[0]["HistorischerHochwasserschadenCHF"],
            "1200.00",
        )
        self.assertFalse(report["ead_calculated"])
        self.assertFalse(saved_report["ead_calculated"])
        self.assertEqual(report["kanton"], "BL")
        self.assertEqual(report["exposure"]["buildings_included"], 1)
        self.assertEqual(report["exposure"]["buildings_excluded_missing_value"], 1)
        self.assertEqual(
            report["exposure"]["buildings_excluded_below_minimum_value"],
            1,
        )
        self.assertEqual(
            report["historische_schaeden"]["claims_excluded_by_building_filter"],
            2,
        )
        self.assertTrue(
            any("Annual event frequencies" in blocker for blocker in report["blockers"])
        )


if __name__ == "__main__":
    unittest.main()
