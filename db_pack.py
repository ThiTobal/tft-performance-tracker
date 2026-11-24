"""Packs the SQLite database for storage in the private data repo, and unpacks it.

GitHub refuses files over 100 MB. The lookup indexes are more than half the raw file and
rebuild in under a second, so the packed copy leaves them out and is xz-compressed
(the repeated player IDs compress about 10x). The pipeline and the dashboard recreate the
indexes when they open the database.

    python db_pack.py pack   data/tft_analytics.db   data/tft_analytics.db.xz
    python db_pack.py unpack data/tft_analytics.db.xz data/tft_analytics.db
"""
import lzma
import os
import sqlite3
import sys
import tempfile

DROPPED_INDEXES = ("idx_snapshots_lookup", "idx_snapshots_run")


def pack(db_path: str, out_path: str) -> int:
    """Writes an index-free, xz-compressed copy of db_path to out_path. Returns its size in bytes."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "copy.db")
        src = sqlite3.connect(db_path)
        src.execute("VACUUM INTO ?", (copy,))
        src.close()
        conn = sqlite3.connect(copy)
        for name in DROPPED_INDEXES:
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        conn.commit()
        conn.execute("VACUUM")
        conn.close()
        with open(copy, "rb") as f, lzma.open(out_path, "wb", preset=6) as out:
            while chunk := f.read(1 << 20):
                out.write(chunk)
    return os.path.getsize(out_path)


def unpack(packed_path: str, db_path: str) -> None:
    """Restores the database from a packed copy (indexes are recreated by whoever opens it)."""
    with lzma.open(packed_path, "rb") as src, open(db_path, "wb") as out:
        while chunk := src.read(1 << 20):
            out.write(chunk)


def ensure_indexes(db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_lookup ON player_snapshots(player_id, run_id)")
    conn.commit()
    conn.close()


if __name__ == "__main__":
    action, src, dst = sys.argv[1:4]
    if action == "pack":
        size = pack(src, dst)
        print(f"Packed {os.path.getsize(src) / 1e6:.1f} MB -> {size / 1e6:.1f} MB")
        if size > 95_000_000:
            sys.exit("Packed database is close to GitHub's 100 MB file limit; not saving.")
    elif action == "unpack":
        unpack(src, dst)
    else:
        sys.exit(f"Unknown action {action!r}")
