import csv
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import geopandas as gpd
from shapely.geometry import Point, Polygon

from climada_datenaufbereitung import (
    fetch_live_building_polygons,
    normalized_egid,
    parse_depth,
    prepare,
    worst_case_point,
)


class WorstCasePointTests(unittest.TestCase):
    def test_uses_point_in_intersection_with_maximum_depth(self) -> None:
        building = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
        hazards = gpd.GeoDataFrame(
            {
                "_depth": [0.3, 1.25],
                "_feature_id": ["shallow", "deep"],
            },
            geometry=[
                Polygon([(0, 0), (6, 0), (6, 10), (0, 10)]),
                Polygon([(6, 0), (10, 0), (10, 10), (6, 10)]),
            ],
            crs="EPSG:2056",
        )

        result = worst_case_point(building, hazards, 1.5)

        self.assertIsNotNone(result)
        assert result is not None
        x, y, depth, feature_id = result
        self.assertEqual(depth, 1.25)
        self.assertEqual(feature_id, "deep")
        self.assertGreaterEqual(x, 6)
        self.assertLessEqual(x, 11.5)
        self.assertGreaterEqual(y, -1.5)
        self.assertLessEqual(y, 11.5)
        self.assertTrue(hazards.geometry.iloc[1].covers(Point(x, y)))

    def test_returns_none_when_buffer_does_not_intersect_hazard(self) -> None:
        building = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
        hazards = gpd.GeoDataFrame(
            {"_depth": [1.0], "_feature_id": ["far"]},
            geometry=[Polygon([(5, 5), (6, 5), (6, 6), (5, 6)])],
            crs="EPSG:2056",
        )

        self.assertIsNone(worst_case_point(building, hazards, 1.5))


class InputNormalizationTests(unittest.TestCase):
    def test_normalizes_numeric_egid_representations(self) -> None:
        self.assertEqual(normalized_egid(" 00427637 "), "427637")
        self.assertEqual(normalized_egid("427637.0"), "427637")
        self.assertIsNone(normalized_egid(""))
        self.assertIsNone(normalized_egid("nan"))

    def test_missing_depth_is_ignored_and_invalid_depth_is_rejected(self) -> None:
        self.assertIsNone(parse_depth(float("nan"), "depth"))
        with self.assertRaises(ValueError):
            parse_depth(-0.1, "depth")

    def test_live_wfs_fetch_uses_egid_filter_and_lv95(self) -> None:
        response_data = {
            "type": "FeatureCollection",
            "numberMatched": 1,
            "features": [
                {
                    "type": "Feature",
                    "properties": {"GWR_EGID": "427637", "Art": "Gebaeude"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[
                            [2626094.0, 1257353.0],
                            [2626119.0, 1257353.0],
                            [2626119.0, 1257339.0],
                            [2626094.0, 1257339.0],
                            [2626094.0, 1257353.0],
                        ]],
                    },
                }
            ],
        }
        with patch(
            "climada_datenaufbereitung.urlopen",
            return_value=BytesIO(json.dumps(response_data).encode("utf-8")),
        ) as mocked_urlopen:
            polygons = fetch_live_building_polygons({"427637", "123"})

        request = mocked_urlopen.call_args.args[0]
        params = parse_qs(urlsplit(request.full_url).query)
        self.assertIn("GWR_EGID", params["FILTER"][0])
        self.assertIn("427637", params["FILTER"][0])
        self.assertIn("Kanton", params["FILTER"][0])
        self.assertIn("BL", params["FILTER"][0])
        self.assertEqual(polygons.crs.to_epsg(), 2056)
        self.assertEqual(polygons.iloc[0]["GWR_EGID"], "427637")


class PreparationTests(unittest.TestCase):
    def test_joins_by_egid_and_preserves_original_coordinates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            buildings_path = root / "buildings.csv"
            polygons_path = root / "building_polygons.gpkg"
            hazards_path = root / "hazard_polygons.gpkg"
            output_path = root / "prepared.csv"
            with buildings_path.open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(
                    file,
                    fieldnames=[
                        "EGID",
                        "OstKoordinate",
                        "NordKoordinate",
                        "GebaeudeNeuwert",
                    ],
                )
                writer.writeheader()
                writer.writerows(
                    [
                        {
                            "EGID": "123",
                            "OstKoordinate": "2600000",
                            "NordKoordinate": "1200000",
                            "GebaeudeNeuwert": "500000",
                        },
                        {
                            "EGID": "",
                            "OstKoordinate": "2600001",
                            "NordKoordinate": "1200001",
                            "GebaeudeNeuwert": "200000",
                        },
                    ]
                )

            gpd.GeoDataFrame(
                {"EGID": [123]},
                geometry=[
                    Polygon(
                        [
                            (2600000, 1200000),
                            (2600010, 1200000),
                            (2600010, 1200010),
                            (2600000, 1200010),
                        ]
                    )
                ],
                crs="EPSG:2056",
            ).to_file(polygons_path, driver="GPKG")
            gpd.GeoDataFrame(
                {
                    "ueberschwemmung_tiefe_ug_in_m": [0.25, 1.1],
                    "feature": ["shallow", "critical"],
                },
                geometry=[
                    Polygon(
                        [
                            (2600000, 1200000),
                            (2600005, 1200000),
                            (2600005, 1200010),
                            (2600000, 1200010),
                        ]
                    ),
                    Polygon(
                        [
                            (2600005, 1200000),
                            (2600010, 1200000),
                            (2600010, 1200010),
                            (2600005, 1200010),
                        ]
                    ),
                ],
                crs="EPSG:2056",
            ).to_file(hazards_path, driver="GPKG")

            count = prepare(
                buildings_path,
                polygons_path,
                hazards_path,
                output_path,
                "EGID",
                "EGID",
                "OstKoordinate",
                "NordKoordinate",
                "ueberschwemmung_tiefe_ug_in_m",
                1.5,
            )

            with output_path.open(encoding="utf-8", newline="") as file:
                rows = list(csv.DictReader(file))

        self.assertEqual(count, 2)
        self.assertEqual(rows[0]["WorstCaseStatus"], "ok")
        self.assertEqual(rows[0]["WorstCaseWassertiefe_m"], "1.100")
        self.assertEqual(rows[0]["EGID"], "123")
        self.assertEqual(rows[0]["OstKoordinate_Original"], "2600000")
        self.assertNotEqual(rows[0]["OstKoordinate"], "2600000")
        self.assertEqual(rows[1]["WorstCaseStatus"], "missing_egid")
        self.assertEqual(rows[1]["OstKoordinate"], "2600001")


if __name__ == "__main__":
    unittest.main()
