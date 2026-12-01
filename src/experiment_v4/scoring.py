"""칸·상태 구간 단위 채점, 입출차 사건, 바닥 오탐, 부트스트랩.

정답은 채점에만 쓴다. 구간 = 같은 칸에서 정답 상태가 같은 연속 라벨(라벨 간격이 GAP_S를 넘거나 불명이 끼면 끊는다).
구간 결과 = 그 구간 라벨 프레임 출력의 최다 상태(동률이면 보류 > 점유 > 빈자리 순으로 보수적으로).
"""

import csv
from dataclasses import dataclass, field

import numpy as np

from .online import FREE, HOLD, OCCUPIED
from .geometry import EVALUATION

GAP_S = 5.0
EVENT_WINDOW_S = 10.0
STATE_CODE = {"free": FREE, "occupied": OCCUPIED}


def load_labels():
    labels = {}
    for phase in ("calibration", "validation", "test"):
        with (EVALUATION.parent / f"{phase}_gt.csv").open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                labels.setdefault(row["video_id"], {})[(int(row["frame_id"]), row["slot_id"])] = row["label"]
    return labels


@dataclass
class Segment:
    video_id: str
    slot: str
    truth: int
    frames: list = field(default_factory=list)   # 표본 인덱스
    times: list = field(default_factory=list)


@dataclass
class Event:
    video_id: str
    slot: str
    direction: str       # entry | exit
    time: float          # 새 상태가 처음 라벨된 시각
    previous_time: float  # 직전 상태의 마지막 라벨 시각
    slot_column: int


def build_truth(video_id, labels, frame_ids, times, slot_columns):
    """라벨을 표본 인덱스로 옮겨 구간과 사건을 만든다. slot_columns: slot_id -> 출력 배열 열."""
    position = {int(f): i for i, f in enumerate(frame_ids)}
    per_slot = {}
    for (frame_id, slot), truth in labels.get(video_id, {}).items():
        if slot in slot_columns and frame_id in position:
            per_slot.setdefault(slot, []).append((times[position[frame_id]], position[frame_id], truth))
    segments, events = [], []
    for slot, rows in per_slot.items():
        rows.sort()
        current = None
        last_known = None
        for t, index, truth in rows:
            if truth == "unknown":
                current = None
                continue
            code = STATE_CODE[truth]
            if current is None or current.truth != code or t - current.times[-1] > GAP_S:
                if last_known is not None and last_known[1] != code and t - last_known[0] <= GAP_S:
                    events.append(Event(video_id, slot, "entry" if code == OCCUPIED else "exit", t, last_known[0],
                                        slot_columns[slot]))
                current = Segment(video_id, slot, code)
                segments.append(current)
            current.frames.append(index)
            current.times.append(t)
            last_known = (t, code)
    return segments, events


def segment_outcome(output_column, segment):
    values = output_column[segment.frames]
    counts = {state: int(np.sum(values == state)) for state in (FREE, OCCUPIED, HOLD)}
    best = max((HOLD, OCCUPIED, FREE), key=lambda s: counts[s])   # 동률이면 보류>점유>빈자리
    return best, counts


def event_result(output, times, event):
    column = output[:, event.slot_column]
    target = OCCUPIED if event.direction == "entry" else FREE
    window = (times > event.previous_time) & (times <= event.time + EVENT_WINDOW_S)
    hits = np.flatnonzero(window & (column == target))
    if not len(hits):
        return None
    return float(times[hits[0]] - event.time)


@dataclass
class Tally:
    occupied_segments: int = 0
    false_vacant: int = 0
    free_segments: int = 0
    free_hits: int = 0
    false_occupied: int = 0
    held_frames: int = 0
    total_frames: int = 0
    probe_samples: int = 0
    probe_occupied: int = 0
    events: int = 0
    detected: int = 0
    delays: list = field(default_factory=list)
    occupied_items: list = field(default_factory=list)   # 부트스트랩용 (false_vacant 여부, held, n)
    free_items: list = field(default_factory=list)       # (hit, false_occupied, held, n)

    def add(self, other):
        for key in ("occupied_segments", "false_vacant", "free_segments", "free_hits", "false_occupied",
                    "held_frames", "total_frames", "probe_samples", "probe_occupied", "events", "detected"):
            setattr(self, key, getattr(self, key) + getattr(other, key))
        self.delays += other.delays
        self.occupied_items += other.occupied_items
        self.free_items += other.free_items

    def metrics(self):
        def ratio(a, b):
            return a / b if b else None
        return {"occupied_segments": self.occupied_segments, "free_segments": self.free_segments,
                "false_vacant_rate": ratio(self.false_vacant, self.occupied_segments),
                "false_occupied_rate": ratio(self.false_occupied, self.free_segments),
                "free_recall": ratio(self.free_hits, self.free_segments),
                "hold_rate": ratio(self.held_frames, self.total_frames),
                "floor_false_positive": ratio(self.probe_occupied, self.probe_samples),
                "events": self.events, "event_detection": ratio(self.detected, self.events),
                "median_delay_s": float(np.median(self.delays)) if self.delays else None}


def tally_video(output, times, segments, events, probe_columns, column_of, slot_filter=None):
    """output: (n, cells) 상태. column_of: slot -> 열."""
    tally = Tally()
    for segment in segments:
        if slot_filter is not None and not slot_filter(segment.slot):
            continue
        column = output[:, column_of[segment.slot]]
        outcome, counts = segment_outcome(column, segment)
        n = len(segment.frames)
        held = counts[HOLD]
        tally.held_frames += held
        tally.total_frames += n
        if segment.truth == OCCUPIED:
            tally.occupied_segments += 1
            tally.false_vacant += outcome == FREE
            tally.occupied_items.append((outcome == FREE, held, n))
        else:
            tally.free_segments += 1
            tally.free_hits += outcome == FREE
            tally.false_occupied += outcome == OCCUPIED
            tally.free_items.append((outcome == FREE, outcome == OCCUPIED, held, n))
    for event in events:
        if slot_filter is not None and not slot_filter(event.slot):
            continue
        tally.events += 1
        delay = event_result(output, times, event)
        if delay is not None:
            tally.detected += 1
            tally.delays.append(delay)
    if len(probe_columns):
        probes = output[:, probe_columns]
        tally.probe_samples += probes.size
        tally.probe_occupied += int(np.sum(probes == OCCUPIED))
    return tally


def bootstrap_max_fvr(view_tallies, reps=300, seed=0):
    """시점별 구간을 다시 뽑아 '시점별 최대 거짓 빈자리율'의 분포를 만든다."""
    rng = np.random.default_rng(seed)
    values = []
    for _ in range(reps):
        worst = 0.0
        for tally in view_tallies:
            items = tally.occupied_items
            if not items:
                continue
            pick = rng.integers(0, len(items), len(items))
            rate = float(np.mean([items[i][0] for i in pick]))
            worst = max(worst, rate)
        values.append(worst)
    return np.percentile(values, [2.5, 50, 97.5]).tolist()
