import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from climada_berechnung import (
    geometry_bounds,
    point_in_geometry,
    write_hazard_scenarios,
)


class FloodMapGeometryTests(unittest.TestCase):
    def test_polygon_contains_inside_point_and_boundary(self) -> None:
        geometry = {
            "type": "Polygon",
            "coordinates": [
                [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],
            ],
        }

        self.assertTrue(point_in_geometry(5, 5, geometry))
        self.assertTrue(point_in_geometry(0, 5, geometry))
        self.assertFalse(point_in_geometry(11, 5, geometry))

    def test_polygon_hole_is_not_assigned_as_hazard(self) -> None:
        geometry = {
            "type": "Polygon",
            "coordinates": [
                [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],
                [[3, 3], [7, 3], [7, 7], [3, 7], [3, 3]],
            ],
        }

        self.assertTrue(point_in_geometry(2, 2, geometry))
        self.assertFalse(point_in_geometry(5, 5, geometry))

    def test_multipolygon_and_geometry_bounds(self) -> None:
        geometry = {
            "type": "MultiPolygon",
            "coordinates": [
                [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]],
                [[[5, 5], [8, 5], [8, 9], [5, 9], [5, 5]]],
            ],
        }

        self.assertTrue(point_in_geometry(6, 6, geometry))
        self.assertFalse(point_in_geometry(3, 3, geometry))
        self.assertEqual(geometry_bounds(geometry), (0, 0, 8, 9))

    def test_scenario_export_keeps_both_depth_fields_and_max_overlap(self) -> None:
        geometry = {
            "type": "Polygon",
            "coordinates": [
                [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],
            ],
        }
        features = [
            {
                "id": "feature-1",
                "geometry": geometry,
                "properties": {
                    "prozessquelle": "source-1",
                    "jaehrlichkeit": 30,
                    "extremszenario": False,
                    "teilszenariowahrscheinlichkeit": 1.0,
                    "ueberschwemmung_tiefe_og_in_m": 0.5,
                    "ueberschwemmung_tiefe_ug_in_m": 0.25,
                },
            },
            {
                "id": "feature-2",
                "geometry": geometry,
                "properties": {
                    "prozessquelle": "source-1",
                    "jaehrlichkeit": 30,
                    "extremszenario": False,
                    "teilszenariowahrscheinlichkeit": 1.0,
                    "ueberschwemmung_tiefe_og_in_m": 1.25,
                    "ueberschwemmung_tiefe_ug_in_m": 0.75,
                },
            },
        ]
        buildings = [
            {
                "GebaeudeId": "1",
                "GebaeudeIdentifikation": "GEB-1",
                "OstKoordinate": "2600000",
                "NordKoordinate": "1200000",
            },
        ]
        points = {"1": (5, 5)}

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = Path(temp_dir) / "hazard.csv"
            with patch(
                "climada_berechnung.fetch_flood_map_features",
                return_value=features,
            ):
                count = write_hazard_scenarios(
                    buildings,
                    output_path,
                    (0, 0, 10, 10),
                    0,
                    points,
                )

            with output_path.open(encoding="utf-8", newline="") as file:
                rows = list(csv.DictReader(file))

        self.assertEqual(count, 1)
        self.assertEqual(rows[0]["Wassertiefe_OG_m"], "1.250")
        self.assertEqual(rows[0]["Wassertiefe_UG_m"], "0.750")
        self.assertEqual(rows[0]["GefahrenkartenFeatures"], "2")
        self.assertEqual(rows[0]["KoordinatenCRS"], "EPSG:2056")


if __name__ == "__main__":
    unittest.main()
