"""Denmark's surveyed roads (danishroads.py): the width measured between GeoDanmark's road edges taken where the map
has none, wider or narrower than the estimate; the map's own width wins; a one-way road takes only its own line; a
yard's width is no road's; nothing outside the shards; the Danish lane rule; and tools/build_dk_roads.py's measure."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))
import danishroads  # noqa: E402
import germanroads  # noqa: E402
import markings  # noqa: E402
import roads  # noqa: E402
import test_german_roads as de  # noqa: E402

LAT, LON = 57.048, 9.919        # Aalborg, Nytorv
EAST = [(-400.0, 0.0), (400.0, 0.0)]


class DanishRoadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for name, value in (("LAT", LAT), ("LON", LON), ("M_LON", 111320.0 * np.cos(np.radians(LAT)))):
            p = mock.patch.object(de, name, value)      # (test_german_roads' helpers, at Aalborg)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(danishroads, "LOCAL", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.reset()
        self.addCleanup(self.reset)
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def reset():
        danishroads._state["shards"].clear()
        danishroads._state["sig"] = None

    def shard(self, axes, built="2026-11-29T00:00:00Z"):
        de.write_shard(self.tmp.name, [(pts, width, 0, surf, 6, 0) for pts, width, surf in axes])
        with open(os.path.join(self.tmp.name, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({"built": built}, fh)
        self.reset()

    def specs(self, feats):
        return roads._road_specs(feats, None, False)

    def test_the_measured_width_replaces_the_class_guess_both_ways(self):
        plain = roads.carriageway("tertiary", "paved", False)
        for width in (plain + 2.3, plain - 1.2):
            self.shard([(EAST, width, 0)])
            sp = self.specs(de.features([[(-300.0, 1.0), (300.0, 1.5)]], ["tertiary"]))[0]
            self.assertAlmostEqual(sp.width, round(width, 1), places=5)

    def test_a_mapped_width_wins(self):
        self.shard([(EAST, 8.2, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"], widths=[(0, 6.0)])
        self.assertEqual(self.specs(f)[0].width, 6.0)
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"], osm={"osm_width": ["6.4"]})
        self.assertAlmostEqual(self.specs(f)[0].width, 6.4, places=5)
        self.assertIsNone(danishroads.surveyed_width(f, 0, self.specs(f)[0]))

    def test_a_crossing_or_distant_road_and_no_shard_take_nothing(self):
        plain = roads.carriageway("tertiary", "paved", False)
        cross = de.features([[(0.0, -300.0), (0.0, 300.0)]], ["tertiary"])
        far = de.features([[(-300.0, 20.0), (300.0, 20.0)]], ["tertiary"])
        self.assertEqual(self.specs(cross)[0].width, plain)         # (no shard at all)
        self.assertIsNone(danishroads.axes_for(cross))
        self.shard([(EAST, 9.0, 0)])
        cross = de.features([[(0.0, -300.0), (0.0, 300.0)]], ["tertiary"])
        self.assertEqual(self.specs(cross)[0].width, plain)
        self.assertEqual(self.specs(far)[0].width, plain)

    def test_a_line_without_a_width_gives_none(self):
        self.shard([(EAST, 0.0, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"])
        with mock.patch.object(danishroads, "ON", False):
            plain = self.specs(f)[0].width
        self.assertEqual(self.specs(f)[0].width, plain)

    def test_a_yards_width_is_no_service_roads(self):
        self.shard([(EAST, 15.1, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["service"])
        sp = self.specs(f)[0]
        self.assertEqual(sp.width, roads.carriageway("service", "paved", False))
        self.assertIsNone(danishroads.surveyed_width(f, 0, sp))
        self.shard([(EAST, 6.5, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["service"])
        self.assertEqual(self.specs(f)[0].width, 6.5)

    def test_a_one_way_road_takes_its_own_line_only(self):
        self.shard([(EAST, 4.0, 0)])
        own = de.features([[(-300.0, 1.0), (300.0, 1.0)]], ["residential"], oneway=[0])
        self.assertEqual(self.specs(own)[0].width, 4.0)
        self.shard([(EAST, 14.0, 0)])
        beside = de.features([[(-300.0, 5.0), (300.0, 5.0)]], ["residential"], oneway=[0])
        before = roads.carriageway("residential", "paved", False, None, True)
        self.assertEqual(self.specs(beside)[0].width, before)       # (5 m off a single line, no divided road's half)

    def test_the_lane_rule(self):
        for width, lanes in ((5.0, 1), (5.5, 2), (8.4, 2), (9.6, None)):
            self.shard([(EAST, width, 0)])
            sp = self.specs(de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["unclassified"]))[0]
            self.assertEqual(sp.width, width)
            self.assertEqual(sp.lanes, lanes, width)
        self.shard([(EAST, 7.0, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"], osm={"osm_lanes": ["3"]})
        self.assertEqual(self.specs(f)[0].lanes, 3)                 # (OpenStreetMap's lanes win)
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["residential"])
        self.assertIsNone(self.specs(f)[0].lanes)                   # (a town street: its width alone)

    def test_a_living_street_is_a_shared_surface(self):
        self.shard([(EAST, 5.4, 0)])
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)], [(-300.0, 60.0), (300.0, 60.0)],
                         [(-300.0, 0.5), (300.0, 0.5)]], ["living_street", "living_street", "residential"])
        a, b, c = self.specs(f)
        self.assertEqual((a.sides, b.sides), ((), ()))              # (with a measured width and without)
        self.assertFalse(roads.has_sidewalks(a))
        self.assertIsNone(c.sides)
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["living_street"], osm={"osm_sidewalk": ["both"]})
        self.assertTrue(self.specs(f)[0].sides)                     # (OpenStreetMap's sidewalks stay)

    def test_a_pedestrian_street_the_survey_has_is_drawn(self):
        self.shard([(EAST, 0.0, 0)])
        def feats():
            return de.features([[(-300.0, 0.5), (300.0, 0.5)], [(-300.0, 60.0), (300.0, 60.0)]],
                               ["pedestrian", "pedestrian"])
        f = feats()
        a, b = self.specs(f)
        self.assertEqual((a.cls, a.sides, a.width), ("pedestrian", (), roads.carriageway("pedestrian", "paved", False)))
        self.assertFalse(roads.has_sidewalks(a))
        self.assertIsNone(b)                                        # (no centre line under it: a path, no road)
        self.assertEqual(roads.walk_streets(f).tolist(), [True, False])
        with mock.patch.object(danishroads, "ON", False):
            self.assertEqual(self.specs(feats()), [None, None])
        with mock.patch.object(danishroads, "LOCAL", os.path.join(self.tmp.name, "none")):
            self.reset()
            self.assertEqual(self.specs(feats()), [None, None])     # (and none anywhere without shards)

    def test_a_named_pedestrian_way_is_a_street_without_a_centre_line(self):
        self.shard([(EAST, 0.0, 0)])
        f = de.features([[(-300.0, 9.0), (300.0, 9.0)], [(-300.0, -9.0), (300.0, -9.0)]],
                        ["pedestrian", "pedestrian"], names=["Algade", None])
        a, b = self.specs(f)
        self.assertEqual(a.cls, "pedestrian")                       # (GeoDanmark maps Algade as a path: no shard line)
        self.assertIsNone(b)                                        # (an unnamed one stays a path)

    def test_a_roundabout_ring_takes_a_survey_width_in_range_only(self):
        import math
        circle = [(30.0 * math.cos(a / 8.0 * 2 * math.pi), 30.0 * math.sin(a / 8.0 * 2 * math.pi)) for a in range(9)]
        for width, want in ((8.0, 8.0), (16.0, None)):
            self.shard([(circle, width, 0)])
            f = de.features([circle], ["residential"], osm={"osm_junction": ["roundabout"]})
            sp = self.specs(f)[0]
            if want is None:
                self.assertNotEqual(sp.width, width)        # (a ray through a gap: the ring's own estimate)
            else:
                self.assertAlmostEqual(sp.width, want, places=5)

    def test_the_signature_follows_the_build_and_off_is_off(self):
        self.assertEqual(danishroads.signature(), f"{danishroads.VERSION}:unstamped")
        self.shard([(EAST, 9.0, 0)], built="A")
        a = danishroads.signature()
        self.shard([(EAST, 9.0, 0)], built="B")
        self.assertNotEqual(a, danishroads.signature())
        f = de.features([[(-300.0, 0.0), (300.0, 0.0)]], ["tertiary"])
        with mock.patch.object(danishroads, "ON", False):
            self.assertEqual(self.specs(f)[0].width, roads.carriageway("tertiary", "paved", False))

    def test_germany_is_not_asked(self):
        self.assertEqual(danishroads.tiles_over(49.2, 7.0, 49.4, 7.1), [])
        self.assertTrue(danishroads.tiles_over(57.0, 9.9, 57.1, 10.0))
        self.assertEqual(germanroads.tiles_over(57.0, 9.9, 57.1, 10.0), [])


class MarkingsTest(unittest.TestCase):
    def test_denmark(self):
        st = markings.style("DK")
        self.assertEqual((st.centre, st.centre_rural, st.centre_urban), ("line_white", (5.0, 10.0), (2.5, 5.0)))
        self.assertEqual((st.w, st.edge_motorway, st.min_centre_m), (0.10, 0.30, 5.8))


class MeasureTest(unittest.TestCase):
    def test_width_between_the_edges(self):
        try:
            from shapely.geometry import LineString
            from shapely.strtree import STRtree
        except ImportError:
            self.skipTest("shapely (the build tool's) not installed")
        import build_dk_roads
        edges = [LineString([(0, 3.5), (100, 3.5)]), LineString([(0, -4.0), (100, -4.0)]),
                 LineString([(50, -30), (50, 30)])]                 # (a side road's edge across the line)
        line = np.array([(5.0, 0.0), (95.0, 0.0)])
        self.assertAlmostEqual(build_dk_roads.measure(line, STRtree(edges), edges), 7.5)
        one = [edges[0]]
        self.assertIsNone(build_dk_roads.measure(line, STRtree(one), one))     # (an edge on one side only)


if __name__ == "__main__":
    unittest.main()
