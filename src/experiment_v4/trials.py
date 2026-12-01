"""동결 구성의 추가 시험(설계 v4 7·9·10절): ROI 내성, 2시간 반복 흡수, 기준 칸 오염(실제 통행·합성), 그림자 빈 칸,
시작 구간, 학교 sample_2 1회, 처리 속도."""

from dataclasses import replace
import json
from pathlib import Path

import cv2
import numpy as np

from . import online
from .evaluate import TUNING_VIEWS, Video, choose, decision_grid, grid_metrics, load_videos, view_tally
from .geometry import load_views
from .online import COMBINATIONS, FEATURES, FREE, HOLD, OCCUPIED, DecisionParams, ReferenceParams
from .pipeline import round_metrics, write_csv
from .scoring import load_labels


def frozen_config(path):
    frozen = json.loads(Path(path).read_text(encoding="utf-8"))
    p = frozen["params"]
    combo = next(c for c in COMBINATIONS if c[0] == p["combo"])
    dparams = DecisionParams(p["decision_k"], p["decision_b"], p["decision_T"], p["decision_augment"])
    rparams = ReferenceParams(p["reference_N"], p["reference_r"], p["reference_m"], p["reference_w"], p["reference_z"])
    return combo, dparams, rparams, p["stabilization_s"], frozen


# ---------- ROI 내성 ----------

def roi_robustness(variants_dir, config, out):
    combo, dparams, rparams, stab, _ = config
    rows = []
    for folder in sorted(Path(variants_dir).iterdir()):
        if not (folder / "cache_meta.json").exists():
            continue
        videos = load_videos(folder, TUNING_VIEWS)
        for view, vs in videos.items():
            rows.append({"variant": folder.name, "view": view,
                         **round_metrics(view_tally(vs, combo, dparams, rparams, stab).metrics())})
    write_csv(out / "roi_robustness.csv", rows)
    summary = {}
    for row in rows:
        kind = row["variant"].rsplit("_s", 1)[0] if row["variant"].startswith("jitter") else row["variant"]
        summary.setdefault((kind, row["view"]), []).append(row)
    table = []
    for (kind, view), items in sorted(summary.items()):
        def stat(key):
            values = [r[key] for r in items if r[key] is not None]
            return (round(float(np.mean(values)), 4), round(float(np.max(values)), 4)) if values else (None, None)
        fvr, recall, hold = stat("false_vacant_rate"), stat("free_recall"), stat("hold_rate")
        table.append({"variant": kind, "view": view, "runs": len(items), "fvr_mean": fvr[0], "fvr_max": fvr[1],
                      "recall_mean": recall[0], "hold_mean": hold[0]})
    write_csv(out / "roi_robustness_summary.csv", table)
    return table


# ---------- 반복 재생 스트림 ----------

def stream_from(videos, seconds=7200.0):
    """같은 시점 영상(시간순)을 이어 붙여 seconds 길이로 반복. 정답은 표본별 (n, slots) 배열(-1=없음)."""
    parts = []
    offset = 0.0
    while offset < seconds:
        for video in videos:
            truth = np.full((len(video.times), len(video.slot_index)), -1, np.int8)
            for segment in video.segments:
                truth[segment.frames, video.column_of[segment.slot]] = segment.truth
            local = video.times - video.times[0]
            parts.append((video, local + offset, truth))
            offset += local[-1] + 0.2
            if offset >= seconds:
                break
    first = parts[0][0]
    return {"times": np.concatenate([p[1] for p in parts]),
            "scalars": np.concatenate([p[0].scalars for p in parts]),
            "hsv": np.concatenate([p[0].hsv for p in parts]), "lbp": np.concatenate([p[0].lbp for p in parts]),
            "truth": np.concatenate([p[2] for p in parts]), "video": first,
            "frames": [(p[0], len(p[1])) for p in parts]}


def stream_scores(stream, rparams):
    video = stream["video"]
    track = online.reference_track(stream["times"], stream["scalars"], stream["hsv"], stream["lbp"], video.ref_index, rparams)
    return online.normalized_scores(stream["scalars"], stream["hsv"], stream["lbp"], track, video.eval_index), track


def combo_output(scores, times, combo, dparams, stab):
    state = online.combination_state(scores, times, combo[1], combo[2], dparams)
    return online.stabilize(state, times, stab)


def ten_minute_fvr(output, truth, times, low_columns=()):
    rows = []
    slots = truth.shape[1]
    keep = np.ones(slots, bool)
    keep[list(low_columns)] = False
    for start in np.arange(0, times[-1] - 600 + 1e-9, 600.0):   # 꽉 찬 10분 구간만(마지막 자투리 제외)
        window = (times >= start) & (times < start + 600)
        occupied = (truth[window][:, keep] == OCCUPIED)
        fv = (output[window][:, :slots][:, keep] == FREE) & occupied
        rows.append({"minute": int(start // 60), "occupied_samples": int(occupied.sum()),
                     "false_vacant_rate": float(fv.sum() / occupied.sum()) if occupied.sum() else None})
    first = None
    occupied_all = truth[:, keep] == OCCUPIED
    hits = np.flatnonzero(np.any((output[:, :slots][:, keep] == FREE) & occupied_all, axis=1))
    if len(hits):
        first = float(times[hits[0]])
    return rows, first


def mog2_output(stream, view, sample_rate_scale=0.25):
    """대조군 MOG2: 표본 프레임을 1/4 크기 흑백으로 다시 읽어 같은 순서로 재생."""
    frames_cache = {}
    for video, _ in stream["frames"]:
        if video.video_id in frames_cache:
            continue
        capture = cv2.VideoCapture(str(view.videos[video.video_id]))
        wanted = set(int(f) for f in video.frame_ids)
        images = {}
        index = -1
        while capture.grab():
            index += 1
            if index in wanted:
                ok, frame = capture.retrieve()
                images[index] = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), None, fx=sample_rate_scale,
                                           fy=sample_rate_scale, interpolation=cv2.INTER_AREA)
        capture.release()
        frames_cache[video.video_id] = [images[int(f)] for f in video.frame_ids]
    slots = [c for c in view.cells if c.role == "slot"]
    subtractor = cv2.createBackgroundSubtractorMOG2(history=500, varThreshold=16, detectShadows=False)
    outputs = []
    for video, count in stream["frames"]:
        images = frames_cache[video.video_id][:count]
        for i, image in enumerate(images):
            shift = view.shift_at(int(video.frame_ids[i]))
            fg = subtractor.apply(image)
            states = []
            for cell in slots:
                mask = np.zeros_like(fg)
                cv2.fillPoly(mask, [np.round((cell.vertices + shift) * sample_rate_scale).astype(np.int32)], 255)
                fraction = np.count_nonzero(fg[mask > 0]) / max(1, np.count_nonzero(mask))
                states.append(OCCUPIED if fraction > 0.25 else FREE)
            outputs.append(states)
    return np.array(outputs, np.int8)


def absorption(config, cache_dir, out, views=("ufpa_2020_0319", "school_sample_2")):
    combo, dparams, rparams, stab, _ = config
    geometry = load_views()
    rows, summary = [], []
    for view_id in views:
        videos = load_videos(cache_dir, [view_id])[view_id]
        videos.sort(key=lambda v: v.video_id)
        stream = stream_from(videos)
        times = stream["times"]
        scores, track = stream_scores(stream, rparams)
        low = [k for k, i in enumerate(videos[0].slot_index) if videos[0].low[i]]
        outputs = {"frozen": combo_output(scores, times, combo, dparams, stab),
                   "self_history_off": combo_output(scores, times, combo, replace(dparams, augment=False), stab)}
        index = [FEATURES.index(f) for f in combo[1]]
        score = np.nanmean(scores[:, :, index], axis=2)
        outputs["symmetric_adaptive"] = online.symmetric_adaptive(score, times, dparams.k, dparams.b)
        outputs["mog2"] = mog2_output(stream, geometry[view_id])
        drift = {key: float(np.nansum(np.abs(np.diff(track[key]))) / max(abs(np.nanmedian(track[key])), 1e-9))
                 for key in ("P", "L", "E", "S", "d_ref")}
        for name, output in outputs.items():
            bins, first = ten_minute_fvr(output, stream["truth"], times, low)
            for row in bins:
                rows.append({"view": view_id, "method": name, **row})
            valid = [b for b in bins if b["false_vacant_rate"] is not None]
            delta = (valid[-1]["false_vacant_rate"] - valid[0]["false_vacant_rate"]) if len(valid) >= 2 else None
            summary.append({"view": view_id, "method": name, "first_10min_fvr": valid[0]["false_vacant_rate"] if valid else None,
                            "last_10min_fvr": valid[-1]["false_vacant_rate"] if valid else None,
                            "delta_pp": None if delta is None else round(100 * delta, 3),
                            "passes_1pp": None if delta is None else delta <= 0.01,
                            "first_false_vacant_s": first, "stream_seconds": round(float(times[-1]), 1),
                            "reference_drift_relative": json.dumps({k: round(v, 4) for k, v in drift.items()})
                            if name == "frozen" else ""})
    write_csv(out / "absorption_10min.csv", rows)
    write_csv(out / "absorption_summary.csv", summary)
    return summary


# ---------- 기준 칸 오염 ----------

NO_PROTECTION = dict(m=1e9, w=0.0, z=1e9)


def real_traffic(config, cache_dir, out):
    _, _, rparams, _, _ = config
    rows = []
    for view, videos in load_videos(cache_dir, TUNING_VIEWS).items():
        for protect in (True, False):
            params = rparams if protect else replace(rparams, **NO_PROTECTION)
            excluded, total, cvs = 0, 0, []
            for video in videos:
                motion = video.scalars[:, video.ref_index, 6]
                excluded += int((motion > rparams.m).sum())
                total += motion.size
                track = online.reference_track(video.times, video.scalars, video.hsv, video.lbp, video.ref_index, params)
                for key in ("P", "L", "E", "S"):
                    values = track[key][np.isfinite(track[key])]
                    if len(values) > 5 and abs(values.mean()) > 1e-9:
                        cvs.append(float(values.std() / abs(values.mean())))
            rows.append({"view": view, "protection": protect, "motion_flag_ratio": round(excluded / total, 4),
                         "reference_cv_mean": round(float(np.mean(cvs)), 4) if cvs else None})
    write_csv(out / "contamination_real_traffic.csv", rows)
    return rows


def synthetic_contamination(config, cache_dir, out, view_id="ufpa_2020_0320", video_id="ufpa_0320_s0009"):
    combo, dparams, rparams, stab, _ = config
    video = next(v for v in load_videos(cache_dir, [view_id])[view_id] if v.video_id == video_id)
    car_slot = next(s.slot for s in video.segments if s.truth == OCCUPIED and len(s.frames) > 50)
    car = video.slot_index[list(video.column_of).index(car_slot)] if False else \
        [i for i in video.slot_index if video.cell_ids[i] == car_slot][0]
    refs = video.ref_index
    scenarios = [("pass_car_2s", [refs[0]], 30.0, 2.0, 1.0),
                 ("pass_person_2s", [refs[0]], 30.0, 2.0, 0.2),
                 ("stop_car_30s_1cell", [refs[0]], 30.0, 30.0, 1.0),
                 ("stop_car_60s_1cell", [refs[0]], 30.0, 60.0, 1.0),
                 ("stop_car_60s_2cells", [refs[0], refs[1]], 30.0, 60.0, 1.0)]
    times = video.times
    rows = []
    for protect in (True, False):
        params = rparams if protect else replace(rparams, **NO_PROTECTION)
        clean_scores, clean_track = video.scores(params)
        clean_out = combo_output(clean_scores, times, combo, dparams, stab)
        for name, cells, start, duration, weight in scenarios:
            scalars, hsv, lbp = video.scalars.copy(), video.hsv.copy(), video.lbp.copy()
            window = (times >= start) & (times < start + duration)
            edges = window & ((times < start + 0.5) | (times >= start + duration - 0.5))
            for cell in cells:
                for array in (scalars, hsv, lbp):
                    array[window, cell] = (1 - weight) * array[window, cell] + weight * array[window, car]
                scalars[window if duration <= 3 else edges, cell, 6] = 0.9   # 지나가면 계속, 멈추면 들어오고 나갈 때만 움직임
            track = online.reference_track(times, scalars, hsv, lbp, refs, params)
            scores = online.normalized_scores(scalars, hsv, lbp, track, video.eval_index)
            output = combo_output(scores, times, combo, dparams, stab)
            span = (times >= start) & (times < start + duration + 10)
            shift = max(float(np.nanmax(np.abs(track[k][span] - clean_track[k][span]) /
                                         np.maximum(np.abs(clean_track[k][span]), 1e-9))) for k in ("P", "L", "E", "S", "d_ref"))
            truth = np.full((len(times), len(video.slot_index)), -1, np.int8)
            for segment in video.segments:
                truth[segment.frames, video.column_of[segment.slot]] = segment.truth
            occ = (truth == OCCUPIED) & span[:, None]
            free = (truth == FREE) & span[:, None]
            slots = len(video.slot_index)

            def rate(out_states, target, mask):
                return float(((out_states[:, :slots] == target) & mask).sum() / mask.sum()) if mask.sum() else None
            fv_clean, fv = rate(clean_out, FREE, occ), rate(output, FREE, occ)
            fo_clean, fo = rate(clean_out, OCCUPIED, free), rate(output, OCCUPIED, free)
            rows.append({"protection": protect, "scenario": name, "reference_cells": len(cells),
                         "max_reference_shift_rel": round(shift, 4),
                         "false_vacant_change_pp": None if fv is None else round(100 * (fv - fv_clean), 3),
                         "false_occupied_change_pp": None if fo is None else round(100 * (fo - fo_clean), 3),
                         "frozen_seconds": round(float(track["frozen"][span].sum() * 0.2), 2),
                         "passes": (None if fv is None else (abs(fv - fv_clean) <= 0.01 and
                                                            (fo is None or abs(fo - fo_clean) <= 0.01)))})
    write_csv(out / "contamination_synthetic.csv", rows)
    return rows


# ---------- 그림자 빈 칸·시작 구간 ----------

def shadow_report(cache_dir, out):
    videos = load_videos(cache_dir, TUNING_VIEWS)
    base = [ReferenceParams()]
    table, _ = grid_metrics(videos, COMBINATIONS, decision_grid(), base)
    rows = []
    for combo in COMBINATIONS:
        key = choose(table, combo[0], list(TUNING_VIEWS))
        shadow_total, shadow_fo, ordinary_total, ordinary_fo = 0, 0, 0, 0
        for vs in videos.values():
            for video in vs:
                scores, track = video.scores(key[2])
                output = video.output(combo, key[1], key[2], key[3])
                for segment in video.segments:
                    if segment.truth != FREE or segment.slot in video.low_slots:
                        continue
                    column = video.column_of[segment.slot]
                    cell = video.slot_index[column]
                    brightness = video.scalars[segment.frames, cell, 4]
                    dark = brightness <= 0.8 * track["mean"][segment.frames]
                    occupied = output[segment.frames, column] == OCCUPIED
                    shadow_total += int(dark.sum())
                    shadow_fo += int((dark & occupied).sum())
                    ordinary_total += int((~dark).sum())
                    ordinary_fo += int((~dark & occupied).sum())
        rows.append({"combo": combo[0], "shadow_free_samples": shadow_total,
                     "shadow_false_occupied": round(shadow_fo / shadow_total, 4) if shadow_total else None,
                     "other_free_samples": ordinary_total,
                     "other_false_occupied": round(ordinary_fo / ordinary_total, 4) if ordinary_total else None})
    write_csv(out / "shadow_free_cells.csv", rows)
    return rows


def start_period(config, cache_dir, out):
    combo, dparams, rparams, stab, _ = config
    rows = []
    for view, videos in load_videos(cache_dir, TUNING_VIEWS).items():
        counts = {"start": [0, 0, 0, 0], "after": [0, 0, 0, 0]}   # occ, fv, labelled, held
        for video in videos:
            output = video.output(combo, dparams, rparams, stab)
            for segment in video.segments:
                if segment.slot in video.low_slots:
                    continue
                column = video.column_of[segment.slot]
                for frame in segment.frames:
                    part = "start" if video.times[frame] - video.times[0] < dparams.T else "after"
                    state = output[frame, column]
                    counts[part][2] += 1
                    counts[part][3] += state == HOLD
                    if segment.truth == OCCUPIED:
                        counts[part][0] += 1
                        counts[part][1] += state == FREE
        for part, (occ, fv, labelled, held) in counts.items():
            rows.append({"view": view, "period": part, "labelled_samples": labelled,
                         "false_vacant_rate_frame": round(fv / occ, 4) if occ else None,
                         "hold_rate": round(held / labelled, 4) if labelled else None})
    write_csv(out / "start_period.csv", rows)
    return rows


# ---------- 학교 1회·속도 ----------

def school_once(config, cache_dir, out):
    combo, dparams, rparams, stab, frozen = config
    videos = load_videos(cache_dir, ["school_sample_2"])["school_sample_2"]
    tally = view_tally(videos, combo, dparams, rparams, stab)
    metrics = round_metrics(tally.metrics())
    result = {"config": frozen["params"], "metrics": metrics,
              "note": "학교 영상에는 독립 평가 구간의 실제 입출차가 없어, 거짓 빈자리와 바닥 오탐만 검증했다. 빈자리 재현율과 입출차 지연은 해석하지 않는다.",
              "run_once": True}
    (out / "school_once.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def speed(config, out):
    from .stream import measure_speed
    combo, dparams, rparams, stab, _ = config
    views = load_views()
    targets = [("ufpa_2020_0320", "ufpa_0320_s0009"), ("school_sample_2", "school_sample_2")]
    rows = []
    for view_id, video_id in targets:
        view = views[view_id]
        for label, resize in (("original", None), ("720p", (1280, 720))):
            result = measure_speed(view, view.videos[video_id], combo, dparams, rparams, stab, resize, max_seconds=90)
            rows.append({"view": view_id, "video": video_id, "resolution": label, **{k: (round(v, 3) if isinstance(v, float) else v)
                                                                                    for k, v in result.items()}})
    write_csv(out / "speed.csv", rows)
    return rows
