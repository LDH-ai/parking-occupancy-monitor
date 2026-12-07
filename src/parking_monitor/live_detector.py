"""Installed D detector and frame-to-SQLite transaction for a fixed camera."""

from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import shutil
from threading import Lock
import time

import numpy as np

from experiment_v4.features import frame_features
from experiment_v4.geometry import Cell
from experiment_v4.online import FREE, HOLD, OCCUPIED, REFERENCE_FLOOR
from experiment_v4.stored import StoredParams, StoredStream

from . import live_state
from .live_state import is_reference_only


PARAMS = StoredParams(k=1, b=.5, e=.5, h=2, feature="S", initial="installer", anchor_floor=1)
REFRESH_SECONDS = 600
NAMES = {FREE: "free", OCCUPIED: "occupied", HOLD: "unknown"}
INITIAL = {"free": FREE, "occupied": OCCUPIED}


def camera_scale(roi, frame):
    size = (frame.shape[1], frame.shape[0])
    reference = roi["reference_size"]
    scale = (size[0] / reference[0], size[1] / reference[1])
    if abs(scale[0] / scale[1] - 1) > .01:
        raise ValueError("ROI 기준 화면과 수신 영상의 가로세로 비율이 다릅니다.")
    return scale


def cells_for(roi):
    return [Cell(slot["slot_id"], "slot", np.asarray(slot["vertices"], dtype=float)) for slot in roi["slots"]]


def normalized(rows):
    light = max(float(np.mean([row["mean"] for row in rows])), 1e-6)
    return np.array([row["S"] for row in rows]) / light, light


def reference_value(rows, indices, light):
    return max(float(np.mean([rows[index]["S"] for index in indices])), REFERENCE_FLOOR["S"]) / light


def validate_installation(roi, installation):
    if not isinstance(installation, dict) or installation.get("roi_hash") != live_state.roi_identity(roi):
        raise ValueError("설치 데이터가 현재 ROI와 일치하지 않습니다.")
    ids = [slot["slot_id"] for slot in roi["slots"]]
    if all(is_reference_only(slot) for slot in roi["slots"]):
        raise ValueError("기준 전용이 아닌 주차면이 하나 이상 있어야 합니다.")
    states = installation.get("initial_states")
    refs = installation.get("reference_slots")
    anchors = installation.get("anchors")
    if not isinstance(states, dict) or set(states) != set(ids) or any(
            not isinstance(state, str) or state not in INITIAL for state in states.values()):
        raise ValueError("모든 주차면의 처음 상태를 free 또는 occupied로 지정하세요.")
    if (not isinstance(refs, list) or not refs or any(not isinstance(slot, str) for slot in refs)
            or len(set(refs)) != len(refs) or any(states.get(slot) != "free" for slot in refs)):
        raise ValueError("설치 시 빈자리로 확인한 기준 칸을 지정하세요.")
    if (not isinstance(anchors, list) or len(anchors) != len(ids)
            or any(type(x) not in (float, int) or not isfinite(x) or x < 0 for x in anchors)):
        raise ValueError("설치 시 계산한 사건 기준점을 확인하세요.")
    for key in ("reference", "installed_at"):
        value = installation.get(key)
        if type(value) not in (float, int) or not isfinite(value) or value <= 0:
            raise ValueError("저장 기준값 또는 설치 시각이 올바르지 않습니다.")
    return [ids.index(slot) for slot in refs]


def install(roi, frame, states, reference_slots, output, replace=False):
    scale = camera_scale(roi, frame)
    rows, _ = frame_features(frame, cells_for(roi), scale=scale, margin=.05)
    values, light = normalized(rows)
    ids = [slot["slot_id"] for slot in roi["slots"]]
    if not reference_slots or any(slot not in ids for slot in reference_slots):
        raise ValueError("ROI에 있는 기준 칸을 지정하세요.")
    reference = reference_value(rows, [ids.index(slot) for slot in reference_slots], light)
    configuration = {
        "roi_hash": live_state.roi_identity(roi), "initial_states": states, "reference_slots": reference_slots,
        "reference": reference, "anchors": (values / reference).tolist(), "installed_at": time.time(),
    }
    validate_installation(roi, configuration)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not replace:
        with output.open("x", encoding="utf-8") as handle:
            json.dump(configuration, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        return configuration
    # 재보정: 이전 설치 설정을 시각 붙은 사본으로 남기고 새 설정으로 원자적으로 교체한다.
    if output.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        shutil.copy2(output, output.with_name(f"{output.stem}.{stamp}{output.suffix}"))
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(json.dumps(configuration, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    os.replace(temporary, output)
    return configuration


class LiveDetector:
    def __init__(self, roi, installation, database):
        self.ref_indices = validate_installation(roi, installation)
        self.roi = roi
        self.roi_hash = installation["roi_hash"]
        self.database = database
        self.lock = Lock()
        self.last_frame = None
        self.client = None
        self.identity = sha256(json.dumps(installation, sort_keys=True).encode()).hexdigest()
        live_state.initialize(database)
        saved = live_state.read(database)
        current = saved is not None and saved["installation"] == self.identity
        reference = saved["reference"] if current else installation["reference"]
        self.reference_updated = saved["reference_updated"] if current else installation["installed_at"]
        initial = [INITIAL[installation["initial_states"][slot["slot_id"]]] for slot in roi["slots"]]
        if current:
            fresh = 0 <= time.time() - saved["observed"] <= live_state.STALE_AFTER
            initial = [INITIAL.get(saved["slots"][slot["slot_id"]]["state"], HOLD) if fresh else HOLD
                       for slot in roi["slots"]]
        self.detector = StoredStream(cells_for(roi), reference, PARAMS, initial)
        if not current:
            self.detector.anchor[:] = installation["anchors"]
        live_state.start(database, self.identity, self.roi_hash, time.time(), self.detector.reference,
                         self.reference_updated)

    def process(self, frame, client):
        scale = camera_scale(self.roi, frame)
        with self.lock:
            clock, observed = time.monotonic(), time.time()
            interrupted = self.last_frame is not None and clock - self.last_frame > live_state.STALE_AFTER
            if self.client not in (None, client) and not interrupted:
                raise ValueError("이미 수신 중인 노트북 탭을 사용하세요.")
            if interrupted:
                self.detector = StoredStream(cells_for(self.roi), self.detector.reference, PARAMS,
                                             [HOLD] * len(self.roi["slots"]))
            previous = self.detector.state.copy()
            states = self.detector.step(frame, clock, scale=scale)
            rows = self.detector.observations
            values, light = normalized(rows)
            self.refresh_reference(states, rows, values, light, observed)
            scores = values / self.detector.reference
            slots = {slot["slot_id"]: {"zone": slot["zone"], "state": NAMES[state], "score": float(score)}
                     for slot, state, score in zip(self.roi["slots"], states, scores)}
            # 기준 전용 영역(정자 앞 바닥 등)은 주차면이 아니므로 SQLite·관람객 화면·입출차 기록에 넣지 않는다.
            reference_only = {slot["slot_id"] for slot in self.roi["slots"] if is_reference_only(slot)}
            public = {slot: item for slot, item in slots.items() if slot not in reference_only}
            events = [(slot["slot_id"], NAMES[state]) for slot, state, before in zip(self.roi["slots"], states, previous)
                      if before in (FREE, OCCUPIED) and state != before and slot["slot_id"] not in reference_only]
            live_state.record(self.database, self.identity, self.roi_hash, observed, self.detector.reference,
                              self.reference_updated, public, events)
            self.last_frame, self.client = clock, client
            for slot in reference_only:
                slots[slot]["reference_only"] = True
            return {"slots": slots, "observed": observed}

    def refresh_reference(self, states, rows, values, light, observed):
        if observed - self.reference_updated < REFRESH_SECONDS:
            return
        ratio = 1 + PARAMS.e
        baseline = self.detector.reference
        if not all(states[i] == FREE and self.detector.pending[i] == 0 and rows[i]["motion"] <= .15
                   and 1 / ratio <= values[i] / baseline <= ratio for i in self.ref_indices):
            return
        updated = reference_value(rows, self.ref_indices, light)
        self.detector.anchor *= baseline / updated
        self.detector.pending.fill(0)
        self.detector.reference = updated
        self.reference_updated = observed
