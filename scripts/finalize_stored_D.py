"""최종 구성 (D)-설치자 입력 동결과 학교 sample_2 1회 적용, 처리 속도 측정.

  .\\.venv\\Scripts\\python.exe scripts\\finalize_stored_D.py --cache <캐시> --out <followup_stored_ref 폴더>

- 동결: checkpoints/table_D_installer.json에서 시점 5개 전체로 전역 변수를 고른다(같은 순위 규칙). 시점 제외 검증 설정도 함께 기록한다.
- 학교: 저장 기준 A03을 2250번 프레임(75.0초)에서 저장(설치 시 미리 찍어 둔 것으로 간주), 1950~2550번 프레임은 채점 제외.
  처음 상태는 평가 시작 프레임의 라벨(칸별 첫 라벨)을 설치자 입력으로 본다. 저장 기준 칸 A03은 다른 시점과 같이 채점에서 뺀다.
  참고로 D-auto(처음 상태를 시작 점수로 판정)도 같은 조건으로 1회 적용한다. 각 출력 파일이 이미 있으면 다시 계산하지 않는다(1회 원칙).
"""

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from experiment_v4.evaluate import TUNING_VIEWS, load_videos, selection_key, summarize  # noqa: E402
from experiment_v4.geometry import load_views  # noqa: E402
from experiment_v4.online import FREE, HOLD, OCCUPIED  # noqa: E402
from experiment_v4.pipeline import round_metrics, write_csv  # noqa: E402
from experiment_v4.stored import (StoredParams, StoredStream, initial_from_labels, run_states,  # noqa: E402
                                  stored_reference, stored_scores)

CANDIDATES = ROOT / "docs/project/stored_ref_candidates/candidates.json"
NOTE = "학교 영상에는 독립 평가 구간의 실제 입출차가 없어, 거짓 빈자리와 바닥 오탐만 검증했다."


def parse_key(key):
    _, initial, k, b, e, h = key.split("|")
    return StoredParams(float(k[1:]), float(b[1:]), float(e[1:]), float(h[1:]), "S", initial)


def freeze(out):
    path = out / "frozen_D.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    table = json.loads((out / "checkpoints/table_D_installer.json").read_text(encoding="utf-8"))
    best = min(table, key=lambda key: (selection_key([table[key][v]["metrics"] for v in TUNING_VIEWS]), key))
    lovo = {}
    for view in TUNING_VIEWS:
        train = [v for v in TUNING_VIEWS if v != view]
        chosen = min(table, key=lambda key: (selection_key([table[key][v]["metrics"] for v in train]), key))
        lovo[view] = {"config": chosen, "held_out_metrics": round_metrics(table[chosen][view]["metrics"])}
    auto = json.loads((out / "checkpoints/table_D_auto.json").read_text(encoding="utf-8"))
    best_auto = min(auto, key=lambda key: (selection_key([auto[key][v]["metrics"] for v in TUNING_VIEWS]), key))
    frozen = {"method": "D: 저장 기준 빈 칸(S, 화면 밝기 정규화, 갱신 없음) + 처음 상태 설치자 입력 + 사건으로만 상태 변경",
              "params": vars(parse_key(best)), "config_key": best,
              "train_views": list(TUNING_VIEWS),
              "train_metrics": {v: round_metrics(table[best][v]["metrics"]) for v in TUNING_VIEWS},
              "lovo": lovo,
              "reference_auto": {"params": vars(parse_key(best_auto)), "config_key": best_auto},
              "stored_reference_slots": json.loads(CANDIDATES.read_text(encoding="utf-8")),
              "scoring_note": "저장 기준 칸은 자기 자신과 비교되므로 채점에서 뺐다. 이 칸들이 확실히 빈 칸이라 남은 표본이 쉬워졌다.",
              "deployment_note": "실시간 배포에서는 10분마다 기준을 갱신하되, 갱신은 확실히 빈 칸에서만 한다."}
    path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    return frozen


def school_once(out, cache, frozen):
    path = out / "school_once.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))["school_sample_2"]
    video = load_videos(cache, ["school_sample_2"])["school_sample_2"][0]
    stored_slots = set(candidates["slots"])
    lo, hi = candidates["excluded_scoring_frames"]
    # 저장 프레임 앞뒤 구간과 저장 기준 칸을 채점에서 뺀다
    keep = ~((video.frame_ids >= lo) & (video.frame_ids <= hi))
    for segment in video.segments:
        segment.frames = [f for f in segment.frames if keep[f]]
        segment.times = [video.times[f] for f in segment.frames]
    video.segments = [s for s in video.segments if s.frames]
    fps = float(video.frame_ids[-1] / video.times[-1])
    video.events = [e for e in video.events if not (lo / fps - 1 <= e.time <= hi / fps + 1)]
    video.low_slots = set(video.low_slots) | stored_slots
    position = int(np.flatnonzero(video.frame_ids == candidates["frame_id"])[0])
    columns = [video.slot_index[video.column_of[s]] for s in candidates["slots"]]
    result = {"note": NOTE, "run_once": True,
              "stored_reference": {"slot": candidates["slots"], "frame_id": candidates["frame_id"],
                                   "excluded_scoring_frames": [lo, hi]}}
    for name, params in (("D_installer", StoredParams(**frozen["params"])),
                         ("D_auto", StoredParams(**frozen["reference_auto"]["params"]))):
        reference = stored_reference(video.scalars[position:position + 1], columns, params.feature)
        score = stored_scores(video.scalars, video.eval_index, reference, params.feature)
        initial = None
        if params.initial == "installer":
            initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
        output = run_states(score, video.times, params, initial)
        output[~keep] = HOLD   # 제외 구간(채점 안 함)
        metrics = video.tally(output).metrics()
        probes = output[keep][:, video.probe_columns]
        metrics["floor_false_positive"] = float(np.mean(probes == OCCUPIED)) if probes.size else None
        result[name] = {"params": vars(params), "metrics": round_metrics(metrics)}
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def speed(out, frozen):
    path = out / "speed_D.csv"
    if path.exists():
        return path.read_text(encoding="utf-8")
    params = StoredParams(**frozen["params"])
    views = load_views()
    rows = []
    for view_id, video_id in (("ufpa_2020_0320", "ufpa_0320_s0009"), ("school_sample_2", "school_sample_2")):
        view = views[view_id]
        size = view.size
        for label, resize in (("original", None), ("720p", (1280, 720))):
            scale = (1.0, 1.0) if resize is None else (resize[0] / size[0], resize[1] / size[1])
            capture = cv2.VideoCapture(str(view.videos[video_id]))
            fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
            start = 310 if view.keyframe_shift is not None else 0
            capture.set(cv2.CAP_PROP_POS_FRAMES, start)
            cells = view.cells
            initial = [OCCUPIED if c.role == "slot" else FREE for c in cells if c.role != "reference"]
            detector = StoredStream(cells, 0.1, params, initial)   # 기준값은 속도와 무관한 고정값
            loop, index = [], start
            while (index - start) / fps < 90:
                began = time.perf_counter()
                ok, frame = capture.read()
                if not ok:
                    break
                if resize is not None:
                    frame = cv2.resize(frame, resize, interpolation=cv2.INTER_AREA)
                detector.step(frame, index / fps, view.shift_at(index), scale)
                if index - start >= 30:
                    loop.append(time.perf_counter() - began)
                index += 1
            capture.release()
            elapsed = sum(loop)
            rows.append({"view": view_id, "video": video_id, "resolution": label, "frames": len(loop),
                         "fps": round(len(loop) / elapsed, 2), "loop_median_ms": round(float(np.median(loop)) * 1000, 2),
                         "loop_p95_ms": round(float(np.percentile(loop, 95)) * 1000, 2),
                         "slots": sum(c.role == "slot" for c in cells), "cells": len(cells),
                         "size": f"{(resize or size)[0]}x{(resize or size)[1]}"})
            print(rows[-1], flush=True)
    write_csv(path, rows)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    frozen = freeze(out)
    print("frozen", frozen["params"], frozen["train_metrics"], flush=True)
    print("school", json.dumps(school_once(out, args.cache, frozen), ensure_ascii=False), flush=True)
    speed(out, frozen)


if __name__ == "__main__":
    main()
