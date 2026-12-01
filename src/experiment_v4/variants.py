"""ROI 내성 시험용 다중 변형 캐시: 영상을 한 번 디코딩하며 여러 ROI 변형(경계 여백·꼭짓점 흔들기)의 특징을 함께 저장한다."""

from pathlib import Path

import cv2
import numpy as np

from .cache import SCALARS, SCHOOL_START, STEP_S, label_frames
from .features import frame_features
from .geometry import jitter, load_views


def variant_cells(cells, fraction, seed):
    if not fraction:
        return cells
    rng = np.random.default_rng(seed)
    return [type(c)(c.cell_id, c.role, jitter(c.vertices, fraction, rng), c.low_reliability) for c in cells]


def cache_variants(view, video_id, path, out_dir, variants):
    """variants: [(name, margin, jitter_fraction, seed)]. 출력: out_dir/<name>/<video_id>.npz"""
    capture = cv2.VideoCapture(str(path))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps * STEP_S)))
    labelled = label_frames().get(video_id, set())
    start = SCHOOL_START if view.keyframe_shift is not None else 0
    geometry = {name: (variant_cells(view.cells, fraction, seed), margin) for name, margin, fraction, seed in variants}
    store = {name: {"ids": [], "scalars": [], "hsv": [], "lbp": [], "previous": None} for name in geometry}
    index = -1
    while capture.grab():
        index += 1
        if index < start or (index % step and index not in labelled):
            continue
        ok, frame = capture.retrieve()
        if not ok:
            break
        shift = view.shift_at(index)
        for name, (cells, margin) in geometry.items():
            rows, grays = frame_features(frame, cells, shift, (1.0, 1.0), margin, store[name]["previous"])
            entry = store[name]
            entry["previous"] = grays
            entry["ids"].append(index)
            entry["scalars"].append([[row[key] for key in SCALARS] for row in rows])
            entry["hsv"].append([row["hsv"] for row in rows])
            entry["lbp"].append([row["lbp"] for row in rows])
    capture.release()
    for name, entry in store.items():
        folder = Path(out_dir) / name
        folder.mkdir(parents=True, exist_ok=True)
        cells = geometry[name][0]
        np.savez_compressed(folder / f"{video_id}.npz", frame_ids=np.array(entry["ids"]),
                            times=np.array(entry["ids"]) / fps, fps=fps,
                            scalars=np.array(entry["scalars"], np.float32), hsv=np.array(entry["hsv"], np.float16),
                            lbp=np.array(entry["lbp"], np.float16), cell_ids=np.array([c.cell_id for c in cells]),
                            roles=np.array([c.role for c in cells]), low=np.array([c.low_reliability for c in cells]))
    return video_id


def default_variants(jitter_runs=10):
    variants = [("margin_0", 0.0, 0.0, 0), ("margin_10", 0.10, 0.0, 0)]
    for fraction in (0.05, 0.10):
        for seed in range(jitter_runs):
            variants.append((f"jitter_{int(fraction * 100):02d}_s{seed}", 0.05, fraction, 100 + seed))
    return variants


def run(out_dir, views_filter, workers=6, jitter_runs=10):
    import json
    from concurrent.futures import ProcessPoolExecutor
    views = load_views()
    variants = default_variants(jitter_runs)
    jobs = [(view, video_id, path) for view_id, view in views.items() if view_id in views_filter
            for video_id, path in view.videos.items()]
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    for name, margin, fraction, seed in variants:
        folder = Path(out_dir) / name
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"step_s": STEP_S, "margin": margin, "jitter_fraction": fraction, "seed": seed,
                "views": {v: {"videos": list(views[v].videos), "excluded": views[v].excluded,
                              "cells": [{"cell_id": c.cell_id, "role": c.role, "low": c.low_reliability}
                                        for c in views[v].cells]} for v in views_filter}}
        (folder / "cache_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(cache_variants, *zip(*[(v, vid, p, out_dir, variants) for v, vid, p in jobs])):
            print(result, flush=True)
