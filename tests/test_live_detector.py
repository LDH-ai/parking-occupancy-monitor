import json
from unittest.mock import patch

import numpy as np

from parking_monitor import live_state
from parking_monitor.live_detector import LiveDetector, install


def setup_camera(tmp_path):
    roi = {
        "schema_version": 1,
        "reference_size": [160, 80],
        "slots": [
            {"slot_id": "A01", "zone": "A", "vertices": [[10, 10], [60, 10], [60, 65], [10, 65]]},
            {"slot_id": "A02", "zone": "A", "vertices": [[90, 10], [140, 10], [140, 65], [90, 65]]},
        ],
    }
    rng = np.random.default_rng(5)
    texture = rng.integers(-8, 9, size=(80, 80), dtype=np.int16)
    base = np.tile(texture, (1, 2))
    empty = np.repeat((127 + base).astype(np.uint8)[:, :, None], 3, axis=2)
    occupied = np.repeat((127 + base * np.array([1] * 80 + [10] * 80)).astype(np.uint8)[:, :, None], 3, axis=2)
    config = tmp_path / "installation.json"
    install(roi, empty, {"A01": "free", "A02": "free"}, ["A01"], config)
    database = tmp_path / "live.sqlite3"
    detector = LiveDetector(roi, json.loads(config.read_text(encoding="utf-8")), database)
    return detector, database, empty, occupied


def test_d_events_need_two_seconds_and_snapshot_is_atomic(tmp_path):
    detector, database, empty, occupied = setup_camera(tmp_path)
    with patch("parking_monitor.live_detector.time.monotonic", side_effect=[0, .5, 2.49, 2.5]):
        assert detector.process(empty, "one")["slots"]["A02"]["state"] == "free"
        detector.process(occupied, "one")
        assert detector.process(occupied, "one")["slots"]["A02"]["state"] == "free"
        assert detector.process(occupied, "one")["slots"]["A02"]["state"] == "occupied"
    result = live_state.public_status(database)
    assert result["slots"]["A02"]["state"] == "occupied"
    assert [(event["slot"], event["state"]) for event in result["events"]] == [("A02", "occupied")]


def test_reference_review_waits_until_due_and_skips_occupied_reference(tmp_path):
    detector, database, empty, _ = setup_camera(tmp_path)
    start = detector.reference_updated
    with patch("parking_monitor.live_detector.time.time", side_effect=[start + 599, start + 600, start + 1200]):
        detector.process(empty, "one")
        assert live_state.read(database)["reference_updated"] == start
        detector.process(empty, "one")
        assert live_state.read(database)["reference_updated"] == start + 600
        detector.detector.state[0] = 1
        detector.process(empty, "one")
    assert live_state.read(database)["reference_updated"] == start + 600


def test_reference_only_area_is_used_as_reference_but_never_published(tmp_path):
    """만차 대비 기준 전용 영역(정자 앞 바닥)은 기준으로만 쓰고 칸 수·입출차 기록에는 넣지 않는다."""
    roi = {
        "schema_version": 1,
        "reference_size": [160, 80],
        "slots": [
            {"slot_id": "A01", "zone": "A", "vertices": [[10, 10], [60, 10], [60, 65], [10, 65]]},
            {"slot_id": "R01", "zone": "기준", "reference_only": True,
             "vertices": [[90, 10], [140, 10], [140, 65], [90, 65]]},
        ],
    }
    rng = np.random.default_rng(5)
    texture = np.tile(rng.integers(-8, 9, size=(80, 80), dtype=np.int16), (1, 2))
    full = np.repeat((127 + texture * np.array([10] * 80 + [1] * 80)).astype(np.uint8)[:, :, None], 3, axis=2)
    busy = np.repeat((127 + texture * 10).astype(np.uint8)[:, :, None], 3, axis=2)
    config = tmp_path / "installation.json"
    install(roi, full, {"A01": "occupied", "R01": "free"}, ["R01"], config)
    database = tmp_path / "live.sqlite3"
    detector = LiveDetector(roi, json.loads(config.read_text(encoding="utf-8")), database)
    with patch("parking_monitor.live_detector.time.monotonic", side_effect=[0, .5, 3]):
        result = detector.process(full, "one")
        assert result["slots"]["R01"]["reference_only"] is True
        detector.process(busy, "one")
        assert detector.process(busy, "one")["slots"]["R01"]["state"] == "occupied"
    status = live_state.public_status(database)
    assert list(status["slots"]) == ["A01"]
    assert status["slots"]["A01"]["state"] == "occupied"
    assert status["events"] == []
