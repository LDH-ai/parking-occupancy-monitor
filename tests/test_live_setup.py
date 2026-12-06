import json
from contextlib import closing
import sqlite3
from unittest.mock import patch

import numpy as np
import pytest

from parking_monitor import live_state
from parking_monitor.live_capture import DetectorHolder
from parking_monitor.live_setup import SetupState, previous_choices
from parking_monitor.roi import save_roi


def scene():
    rng = np.random.default_rng(5)
    texture = np.tile(rng.integers(-8, 9, size=(80, 80), dtype=np.int16), (1, 2))
    empty = np.repeat((127 + texture).astype(np.uint8)[:, :, None], 3, axis=2)
    occupied = np.repeat((127 + texture * np.array([1] * 80 + [10] * 80)).astype(np.uint8)[:, :, None], 3, axis=2)
    return empty, occupied


def draw_two_bays(state):
    state.step = "roi"
    for x, y in [(10, 10), (60, 10), (60, 65), (10, 65), (90, 10), (140, 10), (140, 65), (90, 65)]:
        state.click(x, y)


def test_setup_requires_every_state_and_an_empty_reference(tmp_path):
    empty, _ = scene()
    state = SetupState(empty)
    draw_two_bays(state)
    assert state.slot_ids() == ["A01", "A02"]
    with pytest.raises(ValueError, match="initial state"):
        state.save(tmp_path / "roi.json", tmp_path / "installation.json")
    state.step = "state"
    state.click(30, 30)                     # A01 -> free
    state.click(100, 30)                    # A02 -> free
    state.click(100, 30)                    # A02 -> occupied
    state.step = "reference"
    with pytest.raises(ValueError, match="not marked empty"):
        state.click(100, 30)
    state.click(30, 30)
    result = state.save(tmp_path / "roi.json", tmp_path / "installation.json")
    saved = json.loads((tmp_path / "installation.json").read_text(encoding="utf-8"))
    assert result["reference_slots"] == ["A01"]
    assert saved["initial_states"] == {"A01": "free", "A02": "occupied"}


def test_recalibration_keeps_backup_and_capture_reloads(tmp_path):
    empty, occupied = scene()
    roi_path, installation = tmp_path / "roi.json", tmp_path / "installation.json"
    database = tmp_path / "live.sqlite3"
    state = SetupState(empty)
    draw_two_bays(state)
    state.states = {"A01": "free", "A02": "free"}
    state.references = ["A01"]
    state.save(roi_path, installation)
    holder = DetectorHolder(roi_path, installation, database, latest=tmp_path / "latest.jpg", beat_every=0)
    holder.process(empty, "tab")
    assert (tmp_path / "latest.jpg").is_file()
    first = live_state.read(database)["installation"]

    # 재보정: 같은 ROI로 A02를 점유로 다시 지정해 저장하면 수신 중인 검출기가 다음 프레임에서 새 설정을 쓴다.
    again = SetupState(occupied, json.loads(roi_path.read_text(encoding="utf-8")), {"A01": "free", "A02": "occupied"},
                       ["A01"])
    with patch("parking_monitor.live_detector.time.strftime", return_value="backup"):
        again.save(roi_path, installation)
    assert (tmp_path / "installation.backup.json").is_file()
    import os
    stat = installation.stat()
    os.utime(installation, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    result = holder.process(occupied, "tab")
    assert result["slots"]["A02"]["state"] == "occupied"
    assert live_state.read(database)["installation"] != first


def test_receiver_stores_frame_before_first_installation(tmp_path):
    empty, _ = scene()
    roi = tmp_path / "roi.json"
    installation = tmp_path / "installation.json"
    database = tmp_path / "live.sqlite3"
    latest = tmp_path / "latest.jpg"
    holder = DetectorHolder(roi, installation, database, latest=latest, beat_every=0)

    assert holder.process(empty, "tab") == {"slots": {}, "setup_required": True}
    assert latest.is_file()
    assert live_state.read(database) is None

    state = SetupState(empty)
    draw_two_bays(state)
    state.states = {"A01": "free", "A02": "free"}
    state.references = ["A01"]
    state.save(roi, installation)
    assert holder.process(empty, "tab")["slots"]["A01"]["state"] == "free"


def test_wal_heartbeat_and_slot_rows(tmp_path):
    database = tmp_path / "live.sqlite3"
    live_state.initialize(database)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    live_state.start(database, "inst", "roi", 100.0, 1.0, 100.0)
    assert live_state.read(database) is None            # 첫 프레임 전에는 판정 대기
    slots = {"A01": {"zone": "A", "state": "free", "score": 1.0},
             "A02": {"zone": "A", "state": "occupied", "score": 3.0}}
    live_state.record(database, "inst", "roi", 101.0, 1.0, 100.0, slots, [])
    live_state.record(database, "inst", "roi", 102.0, 1.0, 100.0,
                      {**slots, "A01": {"zone": "A", "state": "occupied", "score": 2.0}}, [("A01", "occupied")])
    live_state.beat(database, 110.0)
    status = live_state.read(database)
    assert (status["alive"], status["observed"]) == (110.0, 102.0)
    assert status["slots"]["A01"]["changed"] == 102.0 and status["slots"]["A02"]["changed"] == 101.0
    assert [(e["slot"], e["state"]) for e in status["events"]] == [("A01", "occupied")]


def test_previous_choices_use_fresh_live_states_only(tmp_path):
    empty, _ = scene()
    state = SetupState(empty)
    draw_two_bays(state)
    roi = state.roi
    save_roi(tmp_path / "roi.json", roi)
    installation = tmp_path / "installation.json"
    installation.write_text(json.dumps({"roi_hash": live_state.roi_identity(roi), "reference_slots": ["A01"],
                                        "initial_states": {"A01": "free", "A02": "free"}}), encoding="utf-8")
    states, refs = previous_choices(roi, installation, tmp_path / "missing.sqlite3")
    assert states == {"A01": "free", "A02": "free"} and refs == ["A01"]
