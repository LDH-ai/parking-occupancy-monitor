"""SQLite state shared by the laptop detector and the read-only dashboard.

검출 프로세스만 쓰고 화면은 읽기 전용으로 연다. WAL 모드라서 읽기가 쓰기를 막지 않는다.

- heartbeat: 검출 프로세스 생존 시각(alive)과 마지막 프레임 처리 시각(observed), 저장 기준값
- slot_state: 칸별 현재 상태(칸마다 한 행)
- events: 확정된 입출차 기록
"""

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


def is_reference_only(slot):
    """주차면이 아니라 빈 바닥 기준으로만 쓰는 영역(예: 만차 대비 정자 앞 바닥). 판정 영역이 아니라 표시만 바꾸므로
    roi_identity에는 넣지 않는다(패치 전 앱에서 만든 설치 설정도 그대로 맞는다)."""
    flag = slot.get("reference_only", False)
    if type(flag) is not bool:
        raise ValueError("reference_only must be true or false")
    return flag


def public_roi(roi):
    """관람객 화면용: 기준 전용 영역을 뺀 주차면만 남긴 사본."""
    if roi is None:
        return None
    return {**roi, "slots": [slot for slot in roi["slots"] if not is_reference_only(slot)]}


def connect(path):
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA busy_timeout = 5000")
    return db


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db:
        db.execute("PRAGMA journal_mode = WAL")
        with db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS heartbeat (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                installation TEXT NOT NULL,
                roi_hash TEXT NOT NULL,
                started REAL NOT NULL,
                alive REAL NOT NULL,
                observed REAL,
                reference REAL NOT NULL,
                reference_updated REAL NOT NULL
              );
              CREATE TABLE IF NOT EXISTS slot_state (
                slot TEXT PRIMARY KEY,
                position INTEGER NOT NULL,
                zone TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('free', 'occupied', 'unknown')),
                score REAL,
                changed REAL NOT NULL
              );
              CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                installation TEXT NOT NULL,
                observed REAL NOT NULL,
                slot TEXT NOT NULL,
                state TEXT NOT NULL
              );
              CREATE INDEX IF NOT EXISTS events_installation ON events(installation, id);
            """)


def read(path=LIVE_DB):
    """한 읽기 트랜잭션에서 heartbeat·칸 상태·최근 기록 100건을 읽는다. 처리한 프레임이 없으면 None."""
    path = Path(path)
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        try:
            beat = db.execute("SELECT * FROM heartbeat WHERE id = 1").fetchone()
        except sqlite3.OperationalError:
            return None
        if beat is None or beat["observed"] is None:
            return None
        slots = db.execute("SELECT slot, zone, state, score, changed FROM slot_state ORDER BY position").fetchall()
        events = db.execute("""
          SELECT observed, slot, state FROM events
          WHERE installation = ? ORDER BY id DESC LIMIT 100
        """, (beat["installation"],)).fetchall()
    fields = ("installation", "roi_hash", "started", "alive", "observed", "reference", "reference_updated")
    return {**{key: beat[key] for key in fields},
            "slots": {row["slot"]: {"zone": row["zone"], "state": row["state"], "score": row["score"],
                                    "changed": row["changed"]} for row in slots},
            "events": [dict(row) for row in events]}


def public_status(path=LIVE_DB):
    state = read(path)
    if state is None:
        return None
    return {key: state[key] for key in ("roi_hash", "alive", "observed", "reference_updated", "slots", "events")}


def start(path, installation, roi_hash, started, reference, reference_updated):
    """검출 프로세스 시작·재설치 시 heartbeat를 새로 쓰고 이전 칸 상태를 지운다(첫 프레임 전까지 판정 대기)."""
    with closing(connect(path)) as db, db:
        db.execute("DELETE FROM slot_state")
        db.execute("""
          INSERT INTO heartbeat (id, installation, roi_hash, started, alive, observed, reference, reference_updated)
          VALUES (1, ?, ?, ?, ?, NULL, ?, ?)
          ON CONFLICT(id) DO UPDATE SET installation=excluded.installation, roi_hash=excluded.roi_hash,
            started=excluded.started, alive=excluded.alive, observed=NULL,
            reference=excluded.reference, reference_updated=excluded.reference_updated
        """, (installation, roi_hash, started, started, reference, reference_updated))


def beat(path, alive):
    """프레임이 끊겨도 검출 프로세스가 살아 있음을 알린다."""
    with closing(connect(path)) as db, db:
        db.execute("UPDATE heartbeat SET alive = ? WHERE id = 1", (alive,))


def record(path, installation, roi_hash, observed, reference, reference_updated, slots, events):
    """프레임 한 장의 결과(heartbeat·칸 상태·확정 기록)를 한 트랜잭션으로 쓴다."""
    with closing(connect(path)) as db, db:
        db.execute("""
          INSERT INTO heartbeat (id, installation, roi_hash, started, alive, observed, reference, reference_updated)
          VALUES (1, ?, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(id) DO UPDATE SET installation=excluded.installation, roi_hash=excluded.roi_hash,
            alive=excluded.alive, observed=excluded.observed, reference=excluded.reference,
            reference_updated=excluded.reference_updated
        """, (installation, roi_hash, observed, observed, observed, reference, reference_updated))
        before = {slot: (state, changed) for slot, state, changed in
                  db.execute("SELECT slot, state, changed FROM slot_state")}
        db.execute("DELETE FROM slot_state")
        db.executemany(
            "INSERT INTO slot_state (slot, position, zone, state, score, changed) VALUES (?, ?, ?, ?, ?, ?)",
            ((slot, position, item["zone"], item["state"], item.get("score"),
              before[slot][1] if before.get(slot, (None,))[0] == item["state"] else observed)
             for position, (slot, item) in enumerate(slots.items())))
        db.executemany("INSERT INTO events (installation, observed, slot, state) VALUES (?, ?, ?, ?)",
                       ((installation, observed, slot, state) for slot, state in events))
