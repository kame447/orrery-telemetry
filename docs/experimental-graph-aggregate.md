# Experimental persistent graph aggregation

The dashboard normally reads Mail without altering its schema. This experimental
index is disabled unless explicitly installed by an operator. No installer or
dashboard request creates it.

It maintains per-project timestamp diagnostics and per-(project, sender ID,
recipient ID, recipient kind) communication counts and last timestamps.
Ordinary message/recipient inserts update the derived tables in the same
transaction. Agent names and project membership are resolved when reading.
The graph continues to derive activity and unresolved lineage from source data.

Edits, deletes, replacement of existing source keys, unsupported values, or a
schema version change cause the reader to use the original SQL. A verified
rebuild is required before the incremental path is used again. A rolled-back
transaction also rolls back the summary changes. Missing or unexpected index
objects are not trusted. This index is not a substitute for the authoritative
Mail database.

Test this on a disposable copy first. The database must already use WAL mode.
With all Mail writers stopped and a verified backup, an operator may explicitly
run:

```sh
python3 scripts/graph-aggregate.py /path/to/copy.sqlite3 rebuild --offline
python3 scripts/graph-aggregate.py /path/to/copy.sqlite3 remove --offline
```

The offline flag is an operator assertion, not service-state detection. Rebuild
takes a write transaction and scans the existing history. The trigger work
also adds cost to each write; disk or SQLite errors in those triggers can
abort the original write. An unexpected or incomplete index schema is refused,
not overwritten. This experiment does not authorize installing the index on a
live database or changing a foreign Mail schema.
