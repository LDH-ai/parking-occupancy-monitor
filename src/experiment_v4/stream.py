"""처리 속도 측정용 프레임 단위 온라인 검출기(설계 v4 판정 규칙의 스트리밍 구현).

매 프레임: 원근 정규화 패치 → 특징 → 기준값(움직임·MAD·N초 중앙값·r%/분) → 정규화 점수 → 주 판정 + 비대칭 보강 → 결합 → 안정화.
"""

from collections import deque
import time

import cv2
import numpy as np

from . import online
from .features import frame_features
from .online import FEATURES, FREE, HOLD, LOG_BINS, LOG_RANGE, OCCUPIED, SCALAR_INDEX


class StreamDetector:
    def __init__(self, cells, combo, dparams, rparams, stabilization=0.0, scale=(1.0, 1.0), margin=0.05):
        self.cells = cells
        self.ref = np.array([i for i, c in enumerate(cells) if c.role == "reference"])
        self.eval = np.array([i for i, c in enumerate(cells) if c.role != "reference"])
        self.name, self.features, self.mode = combo
        self.d, self.r, self.stab = dparams, rparams, stabilization
        self.scale, self.margin = scale, margin
        self.previous_gray = None
        self.window = deque()
        self.last_move = np.full(len(self.ref), -np.inf)
        self.reference = None
        self.last_time = None
        keys = [("mean",) if self.mode == "mean" else (f,) for f in (self.features if self.mode != "mean" else ["mean"])]
        self.history = {k: np.zeros((len(self.eval), LOG_BINS)) for k in keys}
        self.candidate = np.full(len(self.eval), -1)
        self.since = np.zeros(len(self.eval))

    def _pooled(self, t, rows):
        scalars = np.array([[row[k] for k in ("P", "L", "E", "S", "mean", "std", "motion")] for row in rows])
        moved = scalars[self.ref, 6] > self.r.m
        self.last_move[moved] = t
        valid = (~moved) & (t - self.last_move > self.r.w)
        cells = self.ref[valid]
        if len(cells) >= 3:
            values = scalars[cells][:, :5]
            median = np.median(values, axis=0)
            mad = np.maximum(np.median(np.abs(values - median), axis=0) * 1.4826, 0.05 * np.abs(median) + 1e-9)
            cells = cells[~np.any(np.abs(values - median) > self.r.z * mad, axis=1)]
        if not len(cells):
            return scalars, None
        pooled = {k: scalars[cells, i].mean() for i, k in enumerate(("P", "L", "E", "S", "mean", "std"))}
        pooled["hsv"] = np.mean([rows[i]["hsv"] for i in cells], axis=0)
        pooled["lbp"] = np.mean([rows[i]["lbp"] for i in cells], axis=0)
        distances = []
        for j in cells:
            others = cells[cells != j]
            if not len(others):
                break
            model = {"hsv": np.mean([rows[i]["hsv"] for i in others], 0), "lbp": np.mean([rows[i]["lbp"] for i in others], 0),
                     "mean": scalars[others, 4].mean(), "std": scalars[others, 5].mean()}
            distances.append(online.statistic_distance(rows[j]["hsv"], rows[j]["lbp"], scalars[j, 4], scalars[j, 5], model))
        pooled["d"] = float(np.median(distances)) if distances else np.nan
        return scalars, pooled

    def _update_reference(self, t, pooled):
        if pooled is not None:
            self.window.append((t, pooled))
        while self.window and t - self.window[0][0] > self.r.N:
            self.window.popleft()
        if not self.window:
            return
        dt = 0.0 if self.last_time is None else t - self.last_time
        new = {}
        for key in ("P", "L", "E", "S", "mean", "std"):
            candidate = float(np.median([p[key] for _, p in self.window]))
            previous = None if self.reference is None else self.reference[key]
            new[key] = online._rate_limited(previous, candidate, dt, self.r.r)
        d_values = [p["d"] for _, p in self.window if np.isfinite(p["d"])]
        previous = None if self.reference is None else self.reference["d_ref"]
        new["d_ref"] = online._rate_limited(previous, float(np.median(d_values)), dt, self.r.r) if d_values else previous
        new["hsv"] = np.mean([p["hsv"] for _, p in self.window], 0)
        new["lbp"] = np.mean([p["lbp"] for _, p in self.window], 0)
        self.reference = new

    def _decide(self, key, score, t):
        state = online.primary(score, self.d.k, self.d.b)
        if not self.d.augment:
            return state
        valid = np.isfinite(score) & (score > 0)
        log_score = np.log(np.where(valid, score, 1.0))
        low, high = LOG_RANGE
        bins = np.clip(((log_score - low) / (high - low) * LOG_BINS).astype(int), 0, LOG_BINS - 1)
        hist = self.history[key]
        hist[np.arange(len(score))[valid], bins[valid]] += 1
        if t < self.d.T:
            return state
        total = hist.sum(1, keepdims=True)
        p = hist / np.maximum(total, 1)
        centers = low + (np.arange(LOG_BINS) + 0.5) * (high - low) / LOG_BINS
        omega, mu = np.cumsum(p, 1), np.cumsum(p * centers, 1)
        mu_t = mu[:, -1:]
        with np.errstate(all="ignore"):
            between = np.nan_to_num((mu_t * omega - mu) ** 2 / (omega * (1 - omega)))
        best = between.argmax(1)
        variance = (p * (centers - mu_t) ** 2).sum(1)
        with np.errstate(all="ignore"):
            eta = np.nan_to_num(between[np.arange(len(best)), best] / variance)
        mass = omega[np.arange(len(best)), best]
        threshold = centers[best] + (high - low) / LOG_BINS / 2
        active = (eta >= online.BIMODAL_ETA) & (mass >= online.BIMODAL_MASS) & (mass <= 1 - online.BIMODAL_MASS) \
            & (total[:, 0] >= 20) & valid
        above = log_score > threshold
        out = state.copy()
        out[active & (state == HOLD) & above] = OCCUPIED
        out[active & (state == HOLD) & ~above] = FREE
        out[active & (state == FREE) & above] = HOLD
        return out

    def step(self, frame, t, shift=np.zeros(2)):
        rows, grays = frame_features(frame, self.cells, shift, self.scale, self.margin, self.previous_gray)
        self.previous_gray = grays
        scalars, pooled = self._pooled(t, rows)
        self._update_reference(t, pooled)
        self.last_time = t
        if self.reference is None:
            return np.full(len(self.eval), HOLD)
        ref = self.reference
        scores = np.full((len(self.eval), 5), np.nan)
        for f, key in enumerate(("P", "L", "E", "S")):
            scores[:, f] = scalars[self.eval, f] / max(ref[key], online.REFERENCE_FLOOR[key])
        if "H" in self.features and ref["d_ref"] is not None:
            model = {"hsv": ref["hsv"], "lbp": ref["lbp"], "mean": ref["mean"], "std": ref["std"]}
            distance = np.array([online.statistic_distance(rows[i]["hsv"], rows[i]["lbp"], scalars[i, 4], scalars[i, 5], model)
                                 for i in self.eval])
            scores[:, 4] = distance / max(ref["d_ref"], online.H_FLOOR)
        index = [FEATURES.index(f) for f in self.features]
        if self.mode == "mean":
            state = self._decide(("mean",), np.nanmean(scores[:, index], 1), t)
        else:
            states = [self._decide((f,), scores[:, FEATURES.index(f)], t) for f in self.features]
            state = states[0] if self.mode == "single" else online.combine([s[None] for s in states], self.mode)[0]
        if self.stab:
            changed = state != self.candidate
            self.since[changed] = t
            self.candidate = state
            state = np.where((state != HOLD) & (t - self.since + 1e-9 >= self.stab), state, HOLD)
        return state


def measure_speed(view, video_path, combo, dparams, rparams, stabilization, resize=None, warmup=30, max_seconds=None):
    capture = cv2.VideoCapture(str(video_path))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    size = view.size
    scale = (1.0, 1.0) if resize is None else (resize[0] / size[0], resize[1] / size[1])
    detector = StreamDetector(view.cells, combo, dparams, rparams, stabilization, scale)
    start_frame = 310 if view.keyframe_shift is not None else 0
    capture.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    loop, algorithm = [], []
    index = start_frame
    while True:
        began = time.perf_counter()
        ok, frame = capture.read()
        if not ok:
            break
        work = time.perf_counter()
        if resize is not None:
            frame = cv2.resize(frame, resize, interpolation=cv2.INTER_AREA)
        shift = view.shift_at(index)   # 기준 해상도 좌표의 이동량(homography에서 배율 적용)
        detector.step(frame, index / fps, shift)
        end = time.perf_counter()
        if index - start_frame >= warmup:
            loop.append(end - began)
            algorithm.append(end - work)
        index += 1
        if max_seconds and (index - start_frame) / fps >= max_seconds:
            break
    capture.release()
    elapsed = sum(loop)
    return {"frames": len(loop), "video_seconds": len(loop) / fps, "fps": len(loop) / elapsed if elapsed else None,
            "loop_median_ms": float(np.median(loop) * 1000), "loop_p95_ms": float(np.percentile(loop, 95) * 1000),
            "algorithm_median_ms": float(np.median(algorithm) * 1000),
            "algorithm_p95_ms": float(np.percentile(algorithm, 95) * 1000),
            "cells": len(view.cells), "slots": sum(c.role == "slot" for c in view.cells),
            "size": list(resize or size)}
