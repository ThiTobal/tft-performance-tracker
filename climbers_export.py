"""Writes climbers.json: the players who gained the most LP in the last few days, per region.

Reads only the snapshots the pipeline already stored (player_snapshots, pipeline_runs,
player_identities). It makes no Riot API calls and stores no match data.

For each player present in both the first and the last snapshot inside the window:
    lp_gained = LP at the last snapshot - LP at the first
    games     = total games at the last snapshot - total games at the first
Players with no games in the window, or with no known Riot ID, are left out. Riot IDs are
written instead of PUUIDs because PUUIDs are encrypted per Riot application.

If the window holds fewer than two snapshots, no file is written (and an old one is removed),
so a reader never mistakes stale data for fresh.

    python climbers_export.py data/tft_analytics.db data/climbers.json [--days 3] [--top 25]
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

WINDOW_DAYS = 3
TOP_N = 25


def build_climbers(db_path, now=None, window_days=WINDOW_DAYS, top_n=TOP_N):
    """Returns the climbers dict, or None if the window holds fewer than two snapshots."""
    now = int(now if now is not None else time.time())
    start = now - window_days * 86400
    conn = sqlite3.connect(db_path)
    try:
        runs = [r[0] for r in conn.execute(
            "SELECT run_id FROM pipeline_runs WHERE run_timestamp >= ? AND run_timestamp <= ?"
            " AND run_id IN (SELECT DISTINCT run_id FROM player_snapshots) ORDER BY run_timestamp",
            (start, now),
        )]
        if len(runs) < 2:
            return None
        first_run, last_run = runs[0], runs[-1]
        identities = dict(conn.execute("SELECT player_id, riot_id FROM player_identities"))

        # Earliest and latest snapshot of each player inside the window.
        rows = conn.execute(f"""
            WITH w AS (
                SELECT s.region, s.player_id, s.riot_id, s.league_points, s.total_games, r.run_timestamp
                FROM player_snapshots s JOIN pipeline_runs r ON r.run_id = s.run_id
                WHERE s.run_id IN ({",".join("?" * len(runs))})
            ),
            ranked AS (
                SELECT *,
                    ROW_NUMBER() OVER (PARTITION BY region, player_id ORDER BY run_timestamp ASC)  AS rn_first,
                    ROW_NUMBER() OVER (PARTITION BY region, player_id ORDER BY run_timestamp DESC) AS rn_last
                FROM w
            )
            SELECT l.region, l.player_id, l.riot_id,
                   l.league_points - f.league_points AS lp_gained,
                   l.total_games - f.total_games AS games
            FROM ranked l JOIN ranked f ON f.region = l.region AND f.player_id = l.player_id
            WHERE l.rn_last = 1 AND f.rn_first = 1 AND l.run_timestamp > f.run_timestamp
        """, runs).fetchall()
    finally:
        conn.close()

    by_region = {}
    skipped_unnamed = 0
    for region, pid, riot_id, lp_gained, games in rows:
        if games <= 0:
            continue
        riot_id = riot_id or identities.get(pid)
        if not riot_id:
            skipped_unnamed += 1
            continue
        by_region.setdefault(region.upper(), []).append(
            {"riot_id": riot_id, "lp_gained": int(lp_gained), "games": int(games)}
        )
    for region, players in by_region.items():
        players.sort(key=lambda p: (-p["lp_gained"], p["riot_id"]))
        by_region[region] = players[:top_n]

    def iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "generated_at": iso(now),
        "window_days": window_days,
        "window_start": iso(start),
        "snapshots": len(runs),
        "first_snapshot_run": first_run,
        "last_snapshot_run": last_run,
        "top_n": top_n,
        "skipped_unnamed": skipped_unnamed,
        "regions": dict(sorted(by_region.items())),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("db")
    ap.add_argument("out")
    ap.add_argument("--days", type=int, default=WINDOW_DAYS)
    ap.add_argument("--top", type=int, default=TOP_N)
    ap.add_argument("--now", type=int, default=None, help="Unix time to treat as now (tests)")
    args = ap.parse_args(argv)

    data = build_climbers(args.db, now=args.now, window_days=args.days, top_n=args.top)
    if data is None:
        if os.path.exists(args.out):
            os.remove(args.out)
        msg = f"climbers.json not written: fewer than 2 snapshots in the last {args.days} days."
        print(msg)
        return msg
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    counts = ", ".join(f"{r} {len(p)}" for r, p in data["regions"].items()) or "none"
    msg = (f"climbers.json: {data['snapshots']} snapshots in {args.days} days; players per region: {counts}; "
           f"skipped {data['skipped_unnamed']} without a Riot ID.")
    print(msg)
    return msg


if __name__ == "__main__":
    result = main()
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary and result:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(result + "\n")
    sys.exit(0)
