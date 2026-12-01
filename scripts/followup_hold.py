"""후속 실험: S의 보류를 줄이는 세 변형을 정식 검증으로 비교한다(기존 결과·동결 파일은 수정하지 않음).

  python scripts/followup_hold.py --cache <캐시> --out <결과 폴더>

  현재: S (자기 기록 보강 원래 규칙)
  (A) 보강 조건 좁히기: 점수가 c 미만이면 보강이 빈자리→보류로 낮추지 않음. c∈{1.25, 1.5, 1.75}, 학습 폴드에서 고름
  (B) 단계형 S→E: S가 보류한 프레임만 E로 판정. S·E 설정은 각자의 기준으로 학습 폴드에서 고름
  (C) A+B
검증: 시점 제외(LOVO) + UFPA 날짜 교차, 같은 순위 규칙, 부트스트랩 300회.
"""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from experiment_v4.evaluate import TUNING_VIEWS, decision_grid, load_videos, params_dict, selection_key, summarize  # noqa: E402
from experiment_v4.online import HOLD, ReferenceParams  # noqa: E402
from experiment_v4.pipeline import ref_coordinate_grid, round_metrics, write_csv  # noqa: E402
from experiment_v4.scoring import Tally, bootstrap_max_fvr  # noqa: E402

S = ("S", ("S",), "single")
E = ("E", ("E",), "single")
C_GRID = (1.25, 1.5, 1.75)


def build(videos, combo, configs):
    """configs: [(dparams, rparams)] → outputs[(config, video_id)], metrics[config][view]"""
    outputs, metrics = {}, {}
    for config in configs:
        metrics[config] = {}
        for view, vs in videos.items():
            tally = Tally()
            for video in vs:
                out = video.output(combo, config[0], config[1])
                outputs[(config, video.video_id)] = out
                tally.add(video.tally(out))
            metrics[config][view] = tally.metrics()
    return outputs, metrics


def pick(metrics, train):
    return min(metrics, key=lambda config: (selection_key([metrics[config][v] for v in train]), str(config)))


def cascade_tally(videos, view, first, second, outputs_first, outputs_second):
    tally = Tally()
    for video in videos[view]:
        a = outputs_first[(first, video.video_id)]
        b = outputs_second[(second, video.video_id)]
        out = np.where(a == HOLD, b, a).astype(np.int8)
        tally.add(video.tally(out))
    return tally


def single_tally(videos, view, config, outputs):
    tally = Tally()
    for video in videos[view]:
        tally.add(video.tally(outputs[(config, video.video_id)]))
    return tally


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    videos = load_videos(args.cache, TUNING_VIEWS)
    refs = ref_coordinate_grid()
    s_configs = [(d, r) for r in refs for d in decision_grid()]
    a_configs = [(replace(d, c=c), r) for r in refs for d in decision_grid() for c in C_GRID]
    e_configs = [(d, ReferenceParams()) for d in decision_grid()]
    print("S", len(s_configs), "A", len(a_configs), "E", len(e_configs), flush=True)
    s_out, s_metrics = build(videos, S, s_configs)
    a_out, a_metrics = build(videos, S, a_configs)
    e_out, e_metrics = build(videos, E, e_configs)
    print("outputs ready", flush=True)

    variants = {"current_S": ("single", s_metrics, s_out, None),
                "A_floor_c": ("single", a_metrics, a_out, None),
                "B_S_then_E": ("cascade", s_metrics, s_out, (e_metrics, e_out)),
                "C_A_then_E": ("cascade", a_metrics, a_out, (e_metrics, e_out))}
    lovo_rows, ranking, cross_rows = [], [], []
    for name, (kind, metrics, outputs, second) in variants.items():
        held_tallies, held_metrics = [], []
        for view in TUNING_VIEWS:
            train = [v for v in TUNING_VIEWS if v != view]
            first = pick(metrics, train)
            if kind == "single":
                tally = single_tally(videos, view, first, outputs)
                second_params = None
            else:
                second_params = pick(second[0], train)
                tally = cascade_tally(videos, view, first, second_params, outputs, second[1])
            m = tally.metrics()
            held_tallies.append(tally)
            held_metrics.append(m)
            row = {"variant": name, "held_out_view": view,
                   **{f"S_{k}": v for k, v in params_dict(("S",) + first + (0.0,)).items() if k != "combo"},
                   **round_metrics(m)}
            if second_params is not None:
                row.update({f"E_{k}": v for k, v in params_dict(("E",) + second_params + (0.0,)).items()
                            if k.startswith("decision_") and k != "decision_augment"})
            lovo_rows.append(row)
        key = selection_key(held_metrics)
        shortfall, worst = summarize(held_metrics)
        ci = bootstrap_max_fvr(held_tallies, reps=300)
        recalls = [m["free_recall"] for m in held_metrics if m["free_recall"] is not None]
        ranking.append({"variant": name, "qualified": key[0] == 0, "tier": key[0], "shortfall": shortfall,
                        "max_false_vacant": round(worst["fvr"], 4), "fvr_ci_low": round(ci[0], 4), "fvr_ci_high": round(ci[2], 4),
                        "min_free_recall": round(min(recalls), 4), "mean_free_recall": round(float(np.mean(recalls)), 4),
                        "max_hold": round(worst["hold"], 4), "max_false_occupied": round(worst["focc"], 4),
                        "max_floor_fp": round(worst["floor"], 4), "_key": key})
        for train, test in (("ufpa_2020_0319", "ufpa_2020_0320"), ("ufpa_2020_0320", "ufpa_2020_0319")):
            first = pick(metrics, [train])
            if kind == "single":
                tally = single_tally(videos, test, first, outputs)
            else:
                tally = cascade_tally(videos, test, first, pick(second[0], [train]), outputs, second[1])
            cross_rows.append({"variant": name, "direction": f"{train}->{test}", **round_metrics(tally.metrics())})
        print(name, ranking[-1], flush=True)
    ranking.sort(key=lambda r: r["_key"])
    write_csv(out / "lovo.csv", lovo_rows)
    write_csv(out / "date_cross.csv", cross_rows)
    write_csv(out / "ranking.csv", [{k: v for k, v in r.items() if k != "_key"} for r in ranking])
    (out / "README.md").write_text(
        "# S 보류 개선 후속 비교\n\n"
        "기존 동결(`../tuning/frozen.json`)과 결과는 바꾸지 않았다. 학교 sample_2에는 적용하지 않았다.\n\n"
        "- current_S: 현재 규칙(같은 탐색 범위로 다시 고름)\n"
        "- A_floor_c: 점수가 c 미만이면 보강이 빈자리를 보류로 낮추지 않음, c∈{1.25,1.5,1.75}\n"
        "- B_S_then_E: S가 보류한 프레임만 E로 판정. S와 E 설정은 각자 기준으로 학습 폴드에서 고름\n"
        "- C_A_then_E: A + B\n\n"
        "탐색 범위: 판정 변수 27조합 x 기준값 좌표 탐색 11조합(S·A), E는 판정 변수 27조합(기준값 기본). 순위 규칙과 부트스트랩(300회)은 본 실험과 같다.\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
