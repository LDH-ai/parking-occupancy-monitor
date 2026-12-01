"""SQLite state shared by the laptop detector and the read-only dashboard."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


ROOT = Path(__file__).resolve().parents[2]
LIVE_DB = ROOT / "results/live/parking.sqlite3"
STALE_AFTER = 5


def roi_identity(roi):
    geometry = [roi["reference_size"], [
        [slot["slot_id"], slot["zone"], slot["vertices"]] for slot in roi["slots"]]]
    return sha256(json.dumps(geometry, ensure_ascii=False).encode()).hexdigest()


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
          CREATE TABLE IF NOT EXISTS live_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            installation TEXT NOT NULL,
            roi_hash TEXT NOT NULL,
            observed REAL NOT NULL,
            reference REAL NOT NULL,
            reference_updated REAL NOT NULL,
            slots TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS live_events (
            id INTEGER PRIMARY KEY,
            installation TEXT NOT NULL,
            observed REAL NOT NULL,
            slot TEXT NOT NULL,
            state TEXT NOT NULL
          );
          CREATE INDEX IF NOT EXISTS live_events_installation ON live_events(installation, id);
        """)


def read(path=LIVE_DB):
    path = Path(path)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        state = db.execute("SELECT * FROM live_state WHERE id = 1").fetchone()
        if state is None:
            return None
        events = db.execute("""
          SELECT observed, slot, state FROM live_events
          WHERE installation = ? ORDER BY id DESC LIMIT 100
        """, (state["installation"],)).fetchall()
    return {**dict(state), "slots": json.loads(state["slots"]), "events": [dict(row) for row in events]}


def public_status(path=LIVE_DB):
    state = read(path)
    if state is None:
        return None
    return {key: state[key] for key in ("roi_hash", "observed", "reference_updated", "slots", "events")}


def record(path, installation, roi_hash, observed, reference, reference_updated, slots, events):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
          INSERT INTO live_state (id, installation, roi_hash, observed, reference, reference_updated, slots)
          VALUES (1, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(id) DO UPDATE SET installation=excluded.installation,
            roi_hash=excluded.roi_hash, observed=excluded.observed, reference=excluded.reference,
            reference_updated=excluded.reference_updated, slots=excluded.slots
        """, (installation, roi_hash, observed, reference, reference_updated, json.dumps(slots, allow_nan=False)))
        db.executemany("INSERT INTO live_events (installation, observed, slot, state) VALUES (?, ?, ?, ?)",
                       ((installation, observed, slot, state) for slot, state in events))
