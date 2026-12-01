"""영상별 특징 캐시: 0.2초 간격 표본과 정답 라벨 프레임에서 모든 칸(주차면·R·M)의 특징을 저장한다.

정답 라벨은 '어느 프레임을 계산할지'를 정하는 데만 쓴다(상태 값은 읽지 않음).
"""

import csv
import json
from pathlib import Path

import cv2
import numpy as np

from .features import frame_features
from .geometry import EVALUATION, jitter, load_views

SCALARS = ("P", "L", "E", "S", "mean", "std", "motion", "line_fraction")
STEP_S = 0.2
LABEL_FILES = [EVALUATION.parent / f"{phase}_gt.csv" for phase in ("calibration", "validation", "test")]
SCHOOL_START = 310   # 학교 키프레임 ROI 시작(10.333초)


def label_frames():
    frames = {}
    for path in LABEL_FILES:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                frames.setdefault(row["video_id"], set()).add(int(row["frame_id"]))
    return frames


def cache_video(view, video_id, path, out, margin=0.05, jitter_fraction=0.0, seed=0, resize=None):
    capture = cv2.VideoCapture(str(path))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps * STEP_S)))
    labelled = label_frames().get(video_id, set())
    cells = view.cells
    if jitter_fraction:
        rng = np.random.default_rng(seed)
        cells = [type(c)(c.cell_id, c.role, jitter(c.vertices, jitter_fraction, rng), c.low_reliability) for c in cells]
    start = SCHOOL_START if view.keyframe_shift is not None else 0
    last = int(view.keyframe_shift[0][-1]) if view.keyframe_shift is not None else None
    ids, scalars, hsv, lbp = [], [], [], []
    previous = None
    index = -1
    while True:
        if not capture.grab():
            break
        index += 1
        if index < start or (last is not None and index > last):
            continue
        if index % step and index not in labelled:
            continue
        ok, frame = capture.retrieve()
        if not ok:
            break
        scale = (1.0, 1.0)
        if resize is not None:
            scale = (resize[0] / frame.shape[1], resize[1] / frame.shape[0])
            frame = cv2.resize(frame, resize, interpolation=cv2.INTER_AREA)
        rows, grays = frame_features(frame, cells, view.shift_at(index), scale, margin, previous)
        previous = grays
        ids.append(index)
        scalars.append([[row[key] for key in SCALARS] for row in rows])
        hsv.append([row["hsv"] for row in rows])
        lbp.append([row["lbp"] for row in rows])
    capture.release()
    np.savez_compressed(out, frame_ids=np.array(ids), times=np.array(ids) / fps, fps=fps,
                        scalars=np.array(scalars, np.float32), hsv=np.array(hsv, np.float16),
                        lbp=np.array(lbp, np.float16),
                        cell_ids=np.array([c.cell_id for c in cells]), roles=np.array([c.role for c in cells]),
                        low=np.array([c.low_reliability for c in cells]))
    return video_id, len(ids)


def run(out_dir, workers=4, margin=0.05, jitter_fraction=0.0, seed=0, views_filter=None, resize=None):
    from concurrent.futures import ProcessPoolExecutor
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    views = load_views()
    jobs = []
    for view_id, view in views.items():
        if views_filter and view_id not in views_filter:
            continue
        for video_id, path in view.videos.items():
            target = out_dir / f"{video_id}.npz"
            if not target.exists():
                jobs.append((view, video_id, path, target))
    meta = {"step_s": STEP_S, "margin": margin, "jitter_fraction": jitter_fraction, "seed": seed,
            "scalars": list(SCALARS), "resize": resize,
            "views": {v: {"videos": list(view.videos), "excluded": view.excluded,
                          "cells": [{"cell_id": c.cell_id, "role": c.role, "low": c.low_reliability} for c in view.cells]}
                      for v, view in views.items()}}
    (out_dir / "cache_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(cache_video, view, video_id, path, target, margin, jitter_fraction, seed, resize)
                   for view, video_id, path, target in jobs]
        for future in futures:
            print(*future.result(), flush=True)
