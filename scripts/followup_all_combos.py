"""(D) 저장 기준 방식을 v4의 21개 결합 전부에 적용해 비교한다(기존 캐시 재사용, 학교 제외).

  .\\.venv\\Scripts\\python.exe scripts\\followup_all_combos.py --cache <캐시> --out <followup_stored_ref/all_combos>

- 저장 기준: 각 시점의 저장 기준 칸(candidates.json) 첫 표본 통계를 특징별로 같은 방식으로 저장한다.
  - P·L·E·S: 특징 / 화면 밝기(모든 칸 밝기 평균)
  - H: 기준 칸의 HSV·LBP 히스토그램과 밝기 평균·표준편차(화면 밝기로 나눔)를 저장하고 그 모델과의 통계 거리를 잰다.
    점수는 1 + 거리/0.05로 바꿔 빈 칸이 약 1이 되게 했다(0.05는 모든 시점 공통 상수).
- 처음 상태: 설치자 입력(칸별 첫 라벨). 이후에는 사건으로만 바꾼다(src/experiment_v4/stored.py run_states).
- 결합: 단일은 특징 하나의 상태, AND·OR·다수결은 특징별 상태를 결합, 평균은 점수 평균에 사건 판정을 적용한다.
- 전역 변수 k·b·e·h만 학습 폴드에서 고른다(LOVO + UFPA 날짜 교차 + 부트스트랩 300). 저장 기준 칸은 채점에서 뺀다.
- 체크포인트: <out>/checkpoints/<결합>.json. 다시 실행하면 끝난 결합은 건너뛴다.
"""

import argparse
from itertools import product
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

from experiment_v4 import online  # noqa: E402
from experiment_v4.evaluate import TUNING_VIEWS, load_videos  # noqa: E402
from experiment_v4.online import COMBINATIONS, FEATURES, SCALAR_INDEX  # noqa: E402
from experiment_v4.pipeline import write_csv  # noqa: E402
from experiment_v4.scoring import Tally  # noqa: E402
from experiment_v4.stored import StoredParams, brightness, initial_from_labels, run_states  # noqa: E402
from followup_stored_ref import CANDIDATES, Checkpoint, D_GRID, evaluate_variant, exclude_stored, tally_to_json  # noqa: E402

H_SCALE = 0.05
# 사용자 요청: v4의 21개(P 위주)에 더해 5개 특징의 모든 2특징 쌍(AND·OR·평균)과 모든 3특징 다수결까지 본다.
from itertools import combinations as _combinations  # noqa: E402
_ORDER = ("P", "L", "E", "S", "H")
EXTRA = [(f"{a}+{b}:{mode}", (a, b), mode) for a, b in _combinations(_ORDER, 2) for mode in ("and", "or", "mean")] +         [(f"{a}+{b}+{c}:vote", (a, b, c), "vote") for a, b, c in _combinations(_ORDER, 3)]
EXTRA = [combo for combo in EXTRA if combo[0] not in {c[0] for c in COMBINATIONS}]


def feature_scores(video, first, columns, floor=False, at=0):
    """(n, eval cells, 5) 저장 기준 대비 점수. floor=True면 저장 기준 특징에 v4와 같은 최소 분모
    (online.REFERENCE_FLOOR: P 0.01, L 0.2, E 0.005, S 0.5)를 적용한다(정답으로 고른 값이 아님)."""
    light0 = brightness(first.scalars[at:at + 1])[0]   # at: 저장 기준을 잡는 표본 위치(기본 첫 표본)
    light = brightness(video.scalars)[:, None]
    out = np.full((len(video.times), len(video.eval_index), 5), np.nan)
    for f, key in enumerate(("P", "L", "E", "S")):
        index = SCALAR_INDEX[key]
        raw = float(np.mean(first.scalars[at, columns, index]))
        if floor:
            raw = max(raw, online.REFERENCE_FLOOR[key])
        reference = raw / max(light0, 1e-6)
        out[:, :, f] = (video.scalars[:, video.eval_index, index] / np.maximum(light, 1e-6)) / max(reference, 1e-9)
    model = {"hsv": first.hsv[at, columns].astype(float).mean(0), "lbp": first.lbp[at, columns].astype(float).mean(0),
             "mean": float(first.scalars[at, columns, 4].mean()) / max(light0, 1e-6) * 128,
             "std": float(first.scalars[at, columns, 5].mean()) / max(light0, 1e-6) * 128}
    distance = online.statistic_distance(video.hsv[:, video.eval_index].astype(float),
                                         video.lbp[:, video.eval_index].astype(float),
                                         video.scalars[:, video.eval_index, 4] / np.maximum(light, 1e-6) * 128,
                                         video.scalars[:, video.eval_index, 5] / np.maximum(light, 1e-6) * 128, model)
    out[:, :, 4] = 1.0 + distance / H_SCALE
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--combos", nargs="*", help="이 결합만 계산(기본: 전부)")
    parser.add_argument("--floor", action="store_true", help="저장 기준에 v4 최소 분모 적용")
    parser.add_argument("--anchor-floor", type=float, default=0.0, help="사건 기준점 하한(점수 단위, 1.0=저장 기준 수준)")
    args = parser.parse_args()
    out = Path(args.out)
    checkpoint = Checkpoint(out / "checkpoints")
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    videos = load_videos(args.cache, TUNING_VIEWS)
    exclude_stored(videos, candidates)
    scores, initials = {}, {}
    for view, vs in videos.items():
        first = sorted(vs, key=lambda v: v.video_id)[0]
        columns = [first.slot_index[first.column_of[s]] for s in candidates[view]["slots"]]
        for video in vs:
            scores[video.video_id] = feature_scores(video, first, columns, args.floor)
            initials[video.video_id] = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
    grid = {f"k{k}|b{b}|e{e}|h{h}": StoredParams(k, b, e, h, "S", "installer", args.anchor_floor) for k, b, e, h in product(*D_GRID.values())}
    state_cache = {}

    def states(video, key, score):
        cache_key = (video.video_id, key)
        if cache_key not in state_cache:
            state_cache[cache_key] = run_states(score, video.times, grid[key[1]], initials[video.video_id])
        return state_cache[cache_key]

    def output(video, combo, params_key):
        name, features, mode = combo
        s = scores[video.video_id]
        index = [FEATURES.index(f) for f in features]
        if mode == "mean":
            return states(video, (("mean",) + tuple(features), params_key), np.nanmean(s[:, :, index], axis=2))
        parts = [states(video, ((f,), params_key), s[:, :, FEATURES.index(f)]) for f in features]
        return parts[0] if mode == "single" else online.combine(parts, mode)

    results, rows, cross = [], [], []
    for combo in list(COMBINATIONS) + EXTRA:
        if args.combos and combo[0] not in args.combos:
            continue

        def compute(combo=combo):
            table = {}
            for key in grid:
                table[key] = {}
                for view, vs in videos.items():
                    tally = Tally()
                    for video in vs:
                        tally.add(video.tally(output(video, combo, key)))
                    table[key][view] = tally_to_json(tally)
            return table
        table = checkpoint.get(combo[0].replace(":", "_").replace("+", "-"), compute)
        summary, r, c = evaluate_variant(combo[0], videos, table)
        results.append(summary)
        rows += r
        cross += c
        print(combo[0], {k: v for k, v in summary.items() if k != "_key"}, flush=True)
    results.sort(key=lambda r: r["_key"])
    write_csv(out / "ranking.csv", [{k: v for k, v in r.items() if k != "_key"} for r in results])
    write_csv(out / "lovo.csv", rows)
    write_csv(out / "date_cross.csv", cross)


if __name__ == "__main__":
    main()
