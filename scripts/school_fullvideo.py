"""최종 동결 구성(frozen_final.json)을 학교 sample_2 영상 전체(라벨 136표본, 10.3~149.8초)에 1회 적용한다.

  python scripts/school_fullvideo.py

- D 방식은 칸별 정답 보정이 없으므로 보정·검증·테스트 구분 없이 영상 전체를 평가한다.
- 저장 기준: A03, 2250번 프레임(75초). 저장 프레임 앞뒤 10초(1950~2550번 프레임)는 채점에서 뺀다.
- 주 결과(요청): A03(저장 기준 칸)을 채점에서 뺀다. 학교의 라벨 입출차 4건은 모두 A03에서 일어나므로 사건이 0건이 된다.
- 참고 결과: A03을 포함해 채점한다(제외 구간만 뺌). 저장 기준을 같은 칸의 다른 시각 빈 바닥으로 잡은 것이므로
  다른 칸보다 쉬운 조건이다.
- 출력: results/.../followup_stored_ref/school_final_fullvideo.json (있으면 다시 계산하지 않음, 1회 원칙)
"""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import followup_all_combos as f  # noqa: E402
from experiment_v4.evaluate import load_videos  # noqa: E402
from experiment_v4.online import HOLD, OCCUPIED  # noqa: E402
from experiment_v4.pipeline import round_metrics  # noqa: E402
from experiment_v4.scoring import event_result, segment_outcome  # noqa: E402
from experiment_v4.stored import StoredParams, initial_from_labels, run_states  # noqa: E402
from followup_stored_ref import CANDIDATES  # noqa: E402

RUN = ROOT / "results/runs/experiment-v4-2026-11-30"
FROZEN = ROOT / "configs/frozen_final.json"
OUT = RUN / "followup_stored_ref" / "school_final_fullvideo.json"
STATE = {0: "free", 1: "occupied", 2: "hold"}


def main():
    if OUT.exists():
        print(OUT.read_text(encoding="utf-8"))
        return
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))["school_sample_2"]
    video = load_videos(RUN / "cache", ["school_sample_2"])["school_sample_2"][0]
    lo, hi = candidates["excluded_scoring_frames"]
    fps = float(video.frame_ids[-1] / video.times[-1])
    keep = ~((video.frame_ids >= lo) & (video.frame_ids <= hi))
    all_events = list(video.events)
    for segment in video.segments:
        segment.frames = [i for i in segment.frames if keep[i]]
        segment.times = [video.times[i] for i in segment.frames]
    video.segments = [s for s in video.segments if s.frames]
    in_window = [e for e in all_events if lo / fps - 1 <= e.time <= hi / fps + 1]
    video.events = [e for e in all_events if e not in in_window]
    position = int(np.flatnonzero(video.frame_ids == candidates["frame_id"])[0])
    columns = [video.slot_index[video.column_of[s]] for s in candidates["slots"]]
    params = StoredParams(**frozen["params"])
    scores = f.feature_scores(video, video, columns, True, at=position)
    initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
    output = run_states(scores[:, :, f.FEATURES.index("S")], video.times, params, initial)
    output[~keep] = HOLD

    def evaluate(exclude_stored):
        base_low = set(video.low_slots)
        if exclude_stored:
            video.low_slots = base_low | set(candidates["slots"])
        metrics = video.tally(output).metrics()
        video.low_slots = base_low
        probes = output[keep][:, video.probe_columns]
        metrics["floor_false_positive"] = float(np.mean(probes == OCCUPIED)) if probes.size else None
        return round_metrics(metrics)

    events = []
    for e in all_events:
        lost = []
        if e in in_window:
            lost.append("저장 프레임 앞뒤 10초 제외 구간")
        if e.slot in candidates["slots"]:
            lost.append("저장 기준 칸(A03)")
        delay = None if e in in_window else event_result(output, video.times, e)
        events.append({"slot": e.slot, "direction": e.direction, "time_s": round(float(e.time), 2),
                       "frame": int(round(e.time * fps)), "excluded_in_main_result": lost,
                       "scored_in_reference_result": e not in in_window,
                       "detected_within_10s": None if e in in_window else delay is not None,
                       "delay_s": None if delay is None else round(delay, 2)})
    a03 = []
    for segment in video.segments:
        if segment.slot in candidates["slots"]:
            outcome, counts = segment_outcome(output[:, video.column_of[segment.slot]], segment)
            a03.append({"truth": STATE[int(segment.truth)], "start_s": round(float(segment.times[0]), 1),
                        "end_s": round(float(segment.times[-1]), 1), "output_majority": STATE[int(outcome)],
                        "counts": {STATE[k]: v for k, v in counts.items()}})
    result = {
        "run_once": True, "combo": frozen["combo"]["name"], "params": frozen["params"],
        "scope": "영상 전체(라벨 표본 10.3~149.8초, 보정·검증·테스트 구분 없음)",
        "stored_reference": {"slot": candidates["slots"], "frame_id": candidates["frame_id"],
                             "excluded_scoring_frames": [lo, hi]},
        "label_events": events,
        "main_result_A03_excluded": evaluate(True),
        "reference_result_A03_included": evaluate(False),
        "A03_segments": a03,
        "note": ("학교의 라벨 입출차 4건(A03 출차 28.9초·71.3초, 입차 44.4초·84.7초)은 모두 저장 기준 칸 A03에서 일어났다. "
                 "그래서 A03을 빼는 주 결과에는 사건이 없다. 71.3·84.7초 사건은 저장 프레임(75초) 앞뒤 10초 제외 구간에도 걸린다. "
                 "107~120초의 후진·재진입은 차체 뒤쪽이 진입선 안에 남아 라벨 규칙상 계속 점유다. "
                 "참고 결과는 A03을 같은 칸의 다른 시각 빈 바닥과 비교하므로 다른 칸보다 쉬운 조건이다."),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
