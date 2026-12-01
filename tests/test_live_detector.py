from dataclasses import asdict
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np

from experiment_v4.online import REFERENCE_FLOOR
from parking_monitor import live_state
from parking_monitor.live_detector import PARAMS, LiveDetector, install


def test_live_detector_matches_the_frozen_parameters():
    config_path = Path(__file__).resolve().parents[1] / "configs/frozen_final.json"
    frozen = json.loads(config_path.read_text(encoding="utf-8"))
    assert asdict(PARAMS) == frozen["params"]
    assert REFERENCE_FLOOR[PARAMS.feature] == frozen["denominator_floor"][PARAMS.feature]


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
