import json

import numpy as np
import pytest

from parking_monitor import live_detector, live_state
from parking_monitor.live_cloud import CloudProcessor
from parking_monitor.live_setup import SetupState


def frames():
    rng = np.random.default_rng(5)
    texture = np.tile(rng.integers(-8, 9, size=(80, 80), dtype=np.int16), (1, 2))
    empty = np.repeat((127 + texture).astype(np.uint8)[:, :, None], 3, axis=2)
    occupied = np.repeat((127 + texture * np.array([1] * 80 + [10] * 80)).astype(np.uint8)[:, :, None], 3, axis=2)
    return empty, occupied


def configured(tmp_path):
    empty, occupied = frames()
    state = SetupState(empty)
    for x, y in [(10, 10), (60, 10), (60, 65), (10, 65), (90, 10), (140, 10), (140, 65), (90, 65)]:
        state.click(x, y)
    state.states, state.references = {"A01": "free", "A02": "free"}, ["A01"]
    state.save(tmp_path / "made_roi.json", tmp_path / "made_installation.json")
    shared = CloudProcessor(tmp_path / "roi.json", tmp_path / "installation.json", tmp_path / "live.sqlite3",
                            fps=5, latest=tmp_path / "latest.jpg", beat_every=0)
    return shared, empty, occupied


def test_cloud_processor_waits_for_upload_then_throttles_to_fps(tmp_path):
    shared, empty, occupied = configured(tmp_path)
    assert shared.submit(empty, "phone", now=0) is None and "관리 화면" in shared.last_error
    shared.install((tmp_path / "made_roi.json").read_bytes(), (tmp_path / "made_installation.json").read_bytes())
    assert shared.submit(empty, "phone", now=1.0) is not None
    assert shared.submit(empty, "phone", now=1.1) is None          # 0.2초 간격(5 fps)보다 빠른 프레임은 버림
    assert shared.submit(empty, "phone", now=1.2) is not None
    assert shared.latest_jpeg() is not None
    assert live_state.read(tmp_path / "live.sqlite3")["slots"]["A02"]["state"] == "free"


def test_cloud_upload_rejects_mismatched_documents(tmp_path):
    shared, _, _ = configured(tmp_path)
    roi = json.loads((tmp_path / "made_roi.json").read_text(encoding="utf-8"))
    roi["slots"][0]["vertices"][0] = [12, 10]
    with pytest.raises(ValueError, match="ROI"):
        shared.install(json.dumps(roi).encode(), (tmp_path / "made_installation.json").read_bytes())
    assert not shared.ready()


def test_second_phone_is_refused_while_first_is_live(tmp_path):
    shared, empty, _ = configured(tmp_path)
    shared.install((tmp_path / "made_roi.json").read_bytes(), (tmp_path / "made_installation.json").read_bytes())
    shared.submit(empty, "phone-a", now=0)
    assert shared.submit(empty, "phone-b", now=1) is None and "이미 수신" in shared.last_error


def test_install_from_current_frame_without_laptop(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(live_detector.time, "monotonic", lambda: clock[0])   # 검출기의 2초 유지 판정용 시계
    shared, empty, occupied = configured(tmp_path)
    (tmp_path / "roi.json").write_bytes((tmp_path / "made_roi.json").read_bytes())
    with pytest.raises(ValueError, match="프레임"):
        shared.install_from_frame({"A01": "free", "A02": "free"}, ["A01"])
    assert shared.submit(empty, "phone", now=0) is None             # 설치 전: 판정 없이 프레임만 저장
    assert shared.latest_jpeg() is not None and shared.overlay_jpeg() is not None
    shared.install_from_frame({"A01": "free", "A02": "free"}, ["A01"])
    assert shared.ready()
    assert shared.submit(empty, "phone", now=1.0)["slots"]["A02"]["state"] == "free"
    for step in range(15):                                            # 3초간 점유 장면 → 2초 유지 후 점유 확정
        clock[0] += .2
        result = shared.submit(occupied, "phone", now=2.0 + step * .2)
    assert result["slots"]["A02"]["state"] == "occupied"
    assert result["slots"]["A01"]["state"] == "free"


def test_install_from_frame_rejects_reference_marked_occupied(tmp_path):
    shared, empty, _ = configured(tmp_path)
    (tmp_path / "roi.json").write_bytes((tmp_path / "made_roi.json").read_bytes())
    shared.submit(empty, "phone", now=0)
    with pytest.raises(ValueError, match="기준 칸"):
        shared.install_from_frame({"A01": "occupied", "A02": "free"}, ["A01"])
    assert not shared.installation_path.is_file()
