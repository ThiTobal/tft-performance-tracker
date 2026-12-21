"""Tests for climbers_export.py. Run with: python -m unittest discover -s tests"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import climbers_export  # noqa: E402

DAY = 86400
NOW = 1_800_000_000


def make_db(path, runs, snapshots, identities=()):
    """runs: [(run_id, ts)], snapshots: [(run_id, region, pid, riot_id, lp, games)]."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE pipeline_runs (run_id INTEGER PRIMARY KEY, run_timestamp INTEGER, run_datetime TEXT);
        CREATE TABLE player_identities (player_id TEXT PRIMARY KEY, riot_id TEXT, last_updated TEXT);
        CREATE TABLE player_snapshots (
            run_id INTEGER, region TEXT, player_id TEXT, riot_id TEXT, tier TEXT,
            league_points INTEGER, total_games INTEGER, total_top4 INTEGER, total_top4_pct REAL,
            lp_gain INTEGER DEFAULT 0, window_games INTEGER DEFAULT 0, window_top4 INTEGER DEFAULT 0,
            window_top4_pct REAL DEFAULT 0.0, window_top1 INTEGER, window_top1_pct REAL,
            PRIMARY KEY (run_id, region, player_id));
    """)
    conn.executemany("INSERT INTO pipeline_runs VALUES (?, ?, '')", runs)
    conn.executemany(
        "INSERT INTO player_snapshots (run_id, region, player_id, riot_id, tier, league_points,"
        " total_games, total_top4, total_top4_pct) VALUES (?, ?, ?, ?, 'MASTER', ?, ?, 0, 0)",
        snapshots,
    )
    conn.executemany("INSERT INTO player_identities VALUES (?, ?, '2026-12-21')", identities)
    conn.commit()
    conn.close()


class BuildClimbersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ranks_by_lp_between_first_and_last_snapshot_in_window(self):
        runs = [(1, NOW - 10 * DAY), (2, NOW - 2 * DAY), (3, NOW - DAY), (4, NOW)]
        snaps = [
            # run 1 is outside the 3-day window and must be ignored
            (1, "br1", "a", "A#1", 0, 0),
            (2, "br1", "a", "A#1", 500, 100), (4, "br1", "a", "A#1", 700, 110),   # +200, 10 games
            (2, "br1", "b", "B#1", 100, 50), (3, "br1", "b", "B#1", 300, 55),
            (4, "br1", "b", "B#1", 500, 62),                                     # +400, 12 games
            (2, "na1", "c", "C#1", 0, 10), (4, "na1", "c", "C#1", 50, 13),       # +50
        ]
        make_db(self.db, runs, snaps)
        out = climbers_export.build_climbers(self.db, now=NOW, window_days=3, top_n=25)
        self.assertEqual(out["window_days"], 3)
        self.assertEqual(out["snapshots"], 3)
        self.assertEqual(out["regions"]["BR1"], [
            {"riot_id": "B#1", "lp_gained": 400, "games": 12},
            {"riot_id": "A#1", "lp_gained": 200, "games": 10},
        ])
        self.assertEqual(out["regions"]["NA1"], [{"riot_id": "C#1", "lp_gained": 50, "games": 3}])
        self.assertTrue(out["generated_at"].endswith("Z"))

    def test_needs_two_snapshots_in_window(self):
        make_db(self.db, [(1, NOW - 10 * DAY), (2, NOW)],
                [(1, "br1", "a", "A#1", 0, 0), (2, "br1", "a", "A#1", 900, 50)])
        self.assertIsNone(climbers_export.build_climbers(self.db, now=NOW))

    def test_skips_players_without_games_or_riot_id_and_uses_identity_cache(self):
        runs = [(1, NOW - DAY), (2, NOW)]
        snaps = [
            (1, "kr", "idle", "Idle#1", 100, 20), (2, "kr", "idle", "Idle#1", 100, 20),  # no games
            (1, "kr", "anon", None, 0, 0), (2, "kr", "anon", None, 300, 5),             # no name anywhere
            (1, "kr", "cached", None, 0, 0), (2, "kr", "cached", None, 200, 4),         # name from cache
            (2, "kr", "new", "New#1", 999, 4),                                          # only one snapshot
        ]
        make_db(self.db, runs, snaps, identities=[("cached", "Cached#KR")])
        out = climbers_export.build_climbers(self.db, now=NOW)
        self.assertEqual(out["regions"]["KR"], [{"riot_id": "Cached#KR", "lp_gained": 200, "games": 4}])
        self.assertEqual(out["skipped_unnamed"], 1)

    def test_top_n_per_region_and_latest_riot_id_wins(self):
        runs = [(1, NOW - DAY), (2, NOW)]
        snaps = []
        for i in range(5):
            snaps += [(1, "euw1", f"p{i}", f"Old{i}#E", 0, 0), (2, "euw1", f"p{i}", f"P{i}#E", 10 * i, 2)]
        make_db(self.db, runs, snaps)
        out = climbers_export.build_climbers(self.db, now=NOW, top_n=2)
        self.assertEqual([p["riot_id"] for p in out["regions"]["EUW1"]], ["P4#E", "P3#E"])

    def test_main_writes_file_and_removes_stale_one_when_not_enough_data(self):
        out_path = os.path.join(self.tmp.name, "climbers.json")
        make_db(self.db, [(1, NOW - DAY), (2, NOW)],
                [(1, "br1", "a", "A#1", 0, 0), (2, "br1", "a", "A#1", 90, 3)])
        climbers_export.main([self.db, out_path, "--now", str(NOW)])
        with open(out_path) as f:
            self.assertEqual(json.load(f)["regions"]["BR1"][0]["riot_id"], "A#1")

        db2 = os.path.join(self.tmp.name, "t2.db")
        make_db(db2, [(1, NOW)], [(1, "br1", "a", "A#1", 0, 0)])
        climbers_export.main([db2, out_path, "--now", str(NOW)])
        self.assertFalse(os.path.exists(out_path))

    def test_module_makes_no_network_calls(self):
        with open(climbers_export.__file__) as f:
            src = f.read()
        for word in ("requests", "urllib", "http", "riot_request", "RIOT_API_KEY"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
