"""시점별 주차면·기준 칸·측정 칸 좌표와 원근 정규화 변환."""

from dataclasses import dataclass
import csv
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "configs/roi_new/roi_manifest.json"
EVALUATION = ROOT / "data/evaluation/all_samples/evaluation.json"
PATCH = (96, 48)   # 정규화 패치 (폭, 높이)


@dataclass
class Cell:
    cell_id: str
    role: str          # slot | reference | probe
    vertices: np.ndarray   # (4, 2) float, 기준 해상도 좌표
    low_reliability: bool = False


@dataclass
class View:
    view_id: str
    size: tuple
    cells: list
    videos: dict             # video_id -> 영상 경로
    excluded: dict           # slot_id -> 이유 (채점 제외)
    keyframe_shift: tuple | None = None   # (frames, shifts) 학교 영상 평행이동

    def shift_at(self, frame_id):
        if self.keyframe_shift is None:
            return np.zeros(2)
        frames, shifts = self.keyframe_shift
        return np.array([np.interp(frame_id, frames, shifts[:, axis]) for axis in range(2)])


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def keyframe_shift(path, base_slots):
    shifts = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            vertices = np.array([[float(row[f"x{i}"]), float(row[f"y{i}"])] for i in range(1, 5)])
            shifts.setdefault(int(row["frame_id"]), []).append((vertices - base_slots[row["slot_id"]]).mean(0))
    frames = sorted(shifts)
    return np.array(frames), np.array([np.mean(shifts[f], axis=0) for f in frames])


def load_views(manifest_path=MANIFEST):
    manifest = _load(manifest_path)
    evaluation = _load(EVALUATION)
    base = Path(manifest_path).parent
    videos = {}
    for item in evaluation["videos"]:
        videos.setdefault(item["view_id"], {})[item["video_id"]] = (EVALUATION.parent / item["path"]).resolve()
    views = {}
    for view_id, spec in manifest["views"].items():
        roi = _load(base / spec["roi"])
        slots = {s["slot_id"]: np.array(s["vertices"], float) for s in roi["slots"]}
        low = set(spec.get("low_reliability_slots", []))
        cells = [Cell(slot_id, "slot", slots[slot_id], slot_id in low) for slot_id in spec["use_slots"]]
        reference = _load(base / spec["reference"])
        cells += [Cell(c["cell_id"], c["role"], np.array(c["vertices"], float)) for c in reference["cells"]]
        shift = None
        if "roi_keyframes" in spec:
            shift = keyframe_shift(base / spec["roi_keyframes"], slots)
        views[view_id] = View(view_id, tuple(roi["reference_size"]), cells, videos[view_id],
                              dict(spec.get("excluded_slots", {})), shift)
    return views


def order_quad(points):
    """꼭짓점 순서와 무관하게 좌상·우상·우하·좌하로 정렬(클릭 방향이 달라도 패치 방향을 맞춘다)."""
    points = np.asarray(points, float)
    center = points.mean(0)
    angles = np.arctan2(points[:, 1] - center[1], points[:, 0] - center[0])
    ordered = points[np.argsort(angles)]          # -pi..pi: 좌상부터 시계방향(영상 좌표)
    start = np.argmin(ordered.sum(1))
    return np.roll(ordered, -start, axis=0)


def homography(points, scale=(1.0, 1.0), margin=0.0, patch=PATCH):
    """사변형을 patch 크기 직사각형으로. margin은 각 변에서 안쪽으로 잘라낼 비율."""
    quad = order_quad(points) * np.asarray(scale)
    w, h = patch
    dst = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    matrix = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    if margin:
        crop = np.array([[1 / (1 - 2 * margin), 0, -margin * w / (1 - 2 * margin)],
                         [0, 1 / (1 - 2 * margin), -margin * h / (1 - 2 * margin)], [0, 0, 1]])
        matrix = crop @ matrix
    return matrix


def jitter(points, fraction, rng):
    """꼭짓점을 칸 크기의 fraction 범위에서 무작위로 흔든다(ROI 내성 시험)."""
    points = np.asarray(points, float)
    _, _, w, h = cv2.boundingRect(np.round(points).astype(np.int32))
    return points + rng.uniform(-fraction, fraction, size=points.shape) * np.array([w, h])
