#!/usr/bin/env python3
"""Explicit offline administration of the experimental Mail graph index."""
import argparse
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard import graph_aggregate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Existing Mail SQLite database")
    parser.add_argument("action", choices=("rebuild", "remove"))
    parser.add_argument("--offline", action="store_true",
                        help="Confirm Mail and other DB writers have been stopped and a backup exists")
    args = parser.parse_args()
    if not args.offline:
        parser.error("Offline maintenance and a verified backup are required (--offline)")
    path = args.database.resolve(strict=True)
    con = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)
    try:
        getattr(graph_aggregate, args.action)(con)
    finally:
        con.close()
    print("Graph index", args.action, "completed.")


if __name__ == "__main__":
    main()
