"""SQLite persistence: raw snapshots (so any run can be replayed) and flagged events.

Why store the raw payload: detection logic will change as the noise filters are tuned.
If only flagged events were saved, there would be no way to rerun the new logic on the
same market data, and a precision study could not be reproduced.
"""

from __future__ import annotations

import csv
import gzip
import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from arbsentinel.pipeline import Event
from arbsentinel.review import LABELS, PrecisionReport

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id        INTEGER PRIMARY KEY,
    source    TEXT NOT NULL,
    as_of     TEXT NOT NULL,
    payload   BLOB NOT NULL,
    content_hash TEXT,
    UNIQUE (source, as_of)
);
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY,
    snapshot_id  INTEGER NOT NULL REFERENCES snapshots(id),
    config_id    TEXT NOT NULL,
    kind         TEXT NOT NULL,
    root         TEXT NOT NULL,
    expiry       TEXT NOT NULL,
    sell_strike  REAL NOT NULL,
    buy_strike   REAL NOT NULL,
    edge_points  REAL NOT NULL,
    floor_points REAL NOT NULL,
    summary      TEXT NOT NULL,
    n_pairs      INTEGER NOT NULL DEFAULT 1,
    label        TEXT CHECK (label IN ('real','noise','unclear')),
    note         TEXT,
    UNIQUE (snapshot_id, config_id, kind, root, expiry, sell_strike, buy_strike)
);
"""

CSV_COLUMNS = ["id", "snapshot_as_of", "kind", "root", "expiry", "sell_strike", "buy_strike",
               "edge_points", "floor_points", "n_pairs", "summary", "label", "note"]


class LabelFileError(ValueError):
    pass


class ConfigAmbiguousError(ValueError):
    """Events from several scan settings exist; blending them would corrupt a precision figure."""


class Store:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- snapshots ----------------------------------------------------------

    def add_snapshot(self, source: str, as_of: datetime, payload: dict,
                     content_hash: str | None = None) -> int | None:
        """Store a raw payload. Returns its id, or None if this exact snapshot was stored."""
        blob = gzip.compress(json.dumps(payload, separators=(",", ":")).encode())
        cur = self.db.execute(
            "INSERT OR IGNORE INTO snapshots (source, as_of, payload, content_hash) VALUES (?,?,?,?)",
            (source, as_of.astimezone(timezone.utc).isoformat(), blob, content_hash),
        )
        self.db.commit()
        return cur.lastrowid if cur.rowcount else None

    def last_content_hash(self, source: str) -> str | None:
        row = self.db.execute(
            "SELECT content_hash FROM snapshots WHERE source = ? ORDER BY as_of DESC LIMIT 1", (source,)
        ).fetchone()
        return row["content_hash"] if row else None

    def snapshots(self, source: str | None = None) -> Iterator[tuple[int, str, dict]]:
        query = "SELECT id, as_of, payload FROM snapshots"
        args: tuple = ()
        if source:
            query, args = query + " WHERE source = ?", (source,)
        for row in self.db.execute(query + " ORDER BY as_of", args):
            yield row["id"], row["as_of"], json.loads(gzip.decompress(row["payload"]))

    def count_snapshots(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]

    # ---- events -------------------------------------------------------------

    def add_events(self, snapshot_id: int, config_id: str, events: list[Event]) -> int:
        """Insert events; ones already stored for this snapshot+config are ignored."""
        before = self.db.total_changes
        self.db.executemany(
            "INSERT OR IGNORE INTO events (snapshot_id, config_id, kind, root, expiry, sell_strike,"
            " buy_strike, edge_points, floor_points, summary, n_pairs) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(snapshot_id, config_id, e.kind, e.root, e.expiry.isoformat(), e.sell_strike, e.buy_strike,
              e.edge_points, e.floor_points, e.summary, e.n_pairs) for e in events],
        )
        self.db.commit()
        return self.db.total_changes - before

    def config_ids(self) -> list[tuple[str, int]]:
        return [(r["config_id"], r["n"]) for r in self.db.execute(
            "SELECT config_id, COUNT(*) AS n FROM events GROUP BY config_id ORDER BY MIN(id)")]

    def _resolve_config(self, config_id: str | None) -> str | None:
        """The config to work on. Several configs and none chosen is an error, never a blend."""
        known = self.config_ids()
        if config_id is not None:
            if config_id not in {c for c, _ in known}:
                raise ConfigAmbiguousError(f"no events for config {config_id!r}")
            return config_id
        if len(known) > 1:
            listing = ", ".join(f"{c} ({n} events)" for c, n in known)
            raise ConfigAmbiguousError(f"events exist for several configs; pass --config-id. Found: {listing}")
        return known[0][0] if known else None

    def export_events_csv(self, path: str | Path, only_unlabeled: bool = False,
                          config_id: str | None = None) -> int:
        config = self._resolve_config(config_id)
        clauses, args = [], []
        if only_unlabeled:
            clauses.append("e.label IS NULL")
        if config is not None:
            clauses.append("e.config_id = ?")
            args.append(config)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.db.execute(
            "SELECT e.id, s.as_of AS snapshot_as_of, e.kind, e.root, e.expiry, e.sell_strike,"
            " e.buy_strike, e.edge_points, e.floor_points, e.n_pairs, e.summary, e.label, e.note"
            f" FROM events e JOIN snapshots s ON s.id = e.snapshot_id {where} ORDER BY e.id", args
        ).fetchall()
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(CSV_COLUMNS)
            for r in rows:
                writer.writerow([r[c] if r[c] is not None else "" for c in CSV_COLUMNS])
        return len(rows)

    def import_labels_csv(self, path: str | Path) -> int:
        """Apply labels from an edited export. All-or-nothing: one bad row changes nothing."""
        updates = []
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames or "id" not in reader.fieldnames or "label" not in reader.fieldnames:
                raise LabelFileError("CSV needs 'id' and 'label' columns")
            for line, row in enumerate(reader, start=2):
                label = (row["label"] or "").strip().lower()
                if not label:
                    continue
                if label not in LABELS:
                    raise LabelFileError(f"line {line}: label {label!r} not one of {LABELS}")
                try:
                    event_id = int(row["id"])
                except ValueError as exc:
                    raise LabelFileError(f"line {line}: bad id {row['id']!r}") from exc
                updates.append((label, (row.get("note") or "").strip() or None, event_id))
        known = {r[0] for r in self.db.execute("SELECT id FROM events")}
        missing = [u[2] for u in updates if u[2] not in known]
        if missing:
            raise LabelFileError(f"unknown event ids: {missing[:5]}")
        self.db.executemany("UPDATE events SET label = ?, note = ? WHERE id = ?", updates)
        self.db.commit()
        return len(updates)

    def precision_report(self, config_id: str | None = None) -> PrecisionReport:
        config = self._resolve_config(config_id)
        where, args = ("WHERE config_id = ?", (config,)) if config is not None else ("", ())
        counts = {r["label"]: r["n"] for r in self.db.execute(
            f"SELECT label, COUNT(*) AS n FROM events {where} GROUP BY label", args)}
        return PrecisionReport(
            real=counts.get("real", 0), noise=counts.get("noise", 0),
            unclear=counts.get("unclear", 0), unlabeled=counts.get(None, 0),
        )

    def event_context(self, event_id: int) -> tuple[sqlite3.Row, dict]:
        """The stored event row and the raw snapshot payload it was found in."""
        row = self.db.execute(
            "SELECT e.*, s.as_of AS snapshot_as_of, s.payload AS payload FROM events e"
            " JOIN snapshots s ON s.id = e.snapshot_id WHERE e.id = ?", (event_id,)).fetchone()
        if row is None:
            raise LabelFileError(f"no event with id {event_id}")
        return row, json.loads(gzip.decompress(row["payload"]))

    def summary(self) -> dict:
        """Counts for a quick look at a recording: snapshots, time span, events per config."""
        first, last, n = self.db.execute("SELECT MIN(as_of), MAX(as_of), COUNT(*) FROM snapshots").fetchone()
        configs = []
        for r in self.db.execute(
            "SELECT config_id, COUNT(*) AS n, SUM(label IS NOT NULL) AS labelled FROM events"
            " GROUP BY config_id ORDER BY MIN(id)"
        ):
            configs.append({"config_id": r["config_id"], "events": r["n"], "labelled": r["labelled"] or 0})
        return {"snapshots": n, "first": first, "last": last, "configs": configs}

    def count_events(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
