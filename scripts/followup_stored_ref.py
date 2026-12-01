"""후속 실험 (D): 저장 기준 빈 칸 + 사건 기반 판정. (A)(B)(C)·현재 S와 같은 칸 집합·같은 검증으로 비교한다.

  .\\.venv\\Scripts\\python.exe scripts\\followup_stored_ref.py --cache <캐시> --out <결과 폴더>

- 저장 기준 칸(docs/project/stored_ref_candidates/candidates.json)은 모든 구성의 채점에서 뺀다
  ((D)에서는 자기 자신과 비교돼 처음 점수가 1이 되므로 공정하지 않다).
- UFPA는 그날 첫 클립(s0002) 첫 표본에서 저장한 기준을 그날 모든 클립에 갱신 없이 쓴다.
- 체크포인트: <out>/checkpoints/<구성>.json(시점별 지표·구간 표본). 다시 실행하면 있는 구성은 건너뛴다.
- 학교 sample_2는 계산하지 않는다(사용자 최종 결정 후 1회).
"""

import argparse
from dataclasses import asdict, replace
from itertools import product
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

from experiment_v4.evaluate import TUNING_VIEWS, decision_grid, load_videos, selection_key, summarize  # noqa: E402
from experiment_v4.online import HOLD, ReferenceParams  # noqa: E402
from experiment_v4.pipeline import ref_coordinate_grid, round_metrics, write_csv  # noqa: E402
from experiment_v4.scoring import Tally, bootstrap_max_fvr  # noqa: E402
from experiment_v4.stored import StoredParams, initial_from_labels, run_states, stored_reference, stored_scores  # noqa: E402

CANDIDATES = ROOT / "docs/project/stored_ref_candidates/candidates.json"
S = ("S", ("S",), "single")
E = ("E", ("E",), "single")
C_GRID = (1.25, 1.5, 1.75)
D_GRID = {"k": (0.5, 1.0, 2.0), "b": (0.25, 0.5), "e": (0.5, 1.0, 2.0), "h": (1.0, 2.0, 4.0)}


def tally_to_json(tally):
    return {"metrics": tally.metrics(), "occupied_items": [[bool(a), int(b), int(c)] for a, b, c in tally.occupied_items]}


def tally_from_json(data):
    tally = Tally()
    tally.occupied_items = [tuple(x) for x in data["occupied_items"]]
    return tally


class Checkpoint:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def get(self, name, compute):
        path = self.folder / f"{name}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        data = compute()
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data


def exclude_stored(videos, candidates):
    for view, vs in videos.items():
        stored = set(candidates[view]["slots"])
        for video in vs:
            video.low_slots = set(video.low_slots) | stored     # 'main' 집계에서 빠짐


def config_table(videos, configs, output_fn):
    """구성별 시점 지표와 표본(문자열 키)."""
    table = {}
    for key, config in configs.items():
        table[key] = {}
        for view, vs in videos.items():
            tally = Tally()
            for video in vs:
                tally.add(video.tally(output_fn(video, config)))
            table[key][view] = tally_to_json(tally)
    return table


def pick(table, train):
    return min(table, key=lambda key: (selection_key([table[key][v]["metrics"] for v in train]), key))


def stored_output_factory(videos, candidates):
    references = {}
    for view, vs in videos.items():
        first = sorted(vs, key=lambda v: v.video_id)[0]
        columns = [first.slot_index[first.column_of[s]] for s in candidates[view]["slots"]]
        references[view] = (columns, first)

    def output(video, config):
        params = config
        columns, first = references[video.view_id]
        reference = stored_reference(first.scalars, columns, params.feature)
        score = stored_scores(video.scalars, video.eval_index, reference, params.feature)
        initial = None
        if params.initial == "installer":
            initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
        return run_states(score, video.times, params, initial)
    return output


def evaluate_variant(name, videos, first_table, second_table=None, combine=None):
    """LOVO·날짜 교차·부트스트랩. second가 있으면 단계형(first 보류 → second)."""
    held_metrics, held_tallies, rows, cross = [], [], [], []
    for view in TUNING_VIEWS:
        train = [v for v in TUNING_VIEWS if v != view]
        first = pick(first_table, train)
        second = pick(second_table, train) if second_table else None
        tally = combine(view, first, second) if combine else tally_from_json(first_table[first][view])
        metrics = tally.metrics() if combine else first_table[first][view]["metrics"]
        held_metrics.append(metrics)
        held_tallies.append(tally)
        rows.append({"variant": name, "held_out_view": view, "config": first, "second": second or "", **round_metrics(metrics)})
    for train, test in (("ufpa_2020_0319", "ufpa_2020_0320"), ("ufpa_2020_0320", "ufpa_2020_0319")):
        first = pick(first_table, [train])
        second = pick(second_table, [train]) if second_table else None
        metrics = combine(test, first, second).metrics() if combine else first_table[first][test]["metrics"]
        cross.append({"variant": name, "direction": f"{train}->{test}", "config": first, "second": second or "",
                      **round_metrics(metrics)})
    key = selection_key(held_metrics)
    shortfall, worst = summarize(held_metrics)
    ci = bootstrap_max_fvr(held_tallies, reps=300)
    recalls = [m["free_recall"] for m in held_metrics if m["free_recall"] is not None]
    summary = {"variant": name, "qualified": key[0] == 0, "tier": key[0], "shortfall": shortfall,
               "max_false_vacant": round(worst["fvr"], 4), "fvr_ci_low": round(ci[0], 4), "fvr_ci_high": round(ci[2], 4),
               "min_free_recall": round(min(recalls), 4), "mean_free_recall": round(float(np.mean(recalls)), 4),
               "max_hold": round(worst["hold"], 4), "max_false_occupied": round(worst["focc"], 4),
               "max_floor_fp": round(worst["floor"], 4), "_key": key}
    return summary, rows, cross


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    checkpoint = Checkpoint(out / "checkpoints")
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    videos = load_videos(args.cache, TUNING_VIEWS)
    exclude_stored(videos, candidates)
    by_id = {v.video_id: v for vs in videos.values() for v in vs}

    # S·A·E 표(같은 칸 집합)
    refs = ref_coordinate_grid()
    s_configs = {f"S|{d}|{r}": (d, r) for r in refs for d in decision_grid()}
    a_configs = {f"A|{replace(d, c=c)}|{r}": (replace(d, c=c), r) for r in refs for d in decision_grid() for c in C_GRID}
    e_configs = {f"E|{d}": (d, ReferenceParams()) for d in decision_grid()}
    tables = {}
    for name, combo, configs in (("S", S, s_configs), ("A", S, a_configs), ("E", E, e_configs)):
        tables[name] = checkpoint.get(f"table_{name}", lambda combo=combo, configs=configs: config_table(
            videos, configs, lambda video, config: video.output(combo, config[0], config[1])))
        print("table", name, "ready", flush=True)
    all_configs = {"S": (S, s_configs), "A": (S, a_configs), "E": (E, e_configs)}

    def cascade_factory(first_name):
        def combine(view, first_key, second_key):
            first_combo, first_configs = all_configs[first_name]
            tally = Tally()
            for video in videos[view]:
                a = video.output(first_combo, *first_configs[first_key])
                b = video.output(E, *e_configs[second_key])
                tally.add(video.tally(np.where(a == HOLD, b, a).astype(np.int8)))
            return tally
        return combine

    # (D) 표
    stored_output = stored_output_factory(videos, candidates)
    d_tables = {}
    for initial in ("auto", "installer"):
        configs = {f"D|{initial}|k{k}|b{b}|e{e}|h{h}": StoredParams(k, b, e, h, "S", initial)
                   for k, b, e, h in product(*D_GRID.values())}
        d_tables[initial] = checkpoint.get(f"table_D_{initial}", lambda configs=configs: config_table(
            videos, configs, stored_output))
        print("table D", initial, "ready", flush=True)

    results, rows, cross = [], [], []
    plan = [("current_S", tables["S"], None, None), ("A_floor_c", tables["A"], None, None),
            ("B_S_then_E", tables["S"], tables["E"], cascade_factory("S")),
            ("C_A_then_E", tables["A"], tables["E"], cascade_factory("A")),
            ("D_stored_auto", d_tables["auto"], None, None),
            ("D_stored_installer", d_tables["installer"], None, None)]
    for name, first, second, combine in plan:
        summary, r, c = evaluate_variant(name, videos, first, second, combine)
        results.append(summary)
        rows += r
        cross += c
        print(name, {k: v for k, v in summary.items() if k != "_key"}, flush=True)
    results.sort(key=lambda r: r["_key"])
    write_csv(out / "ranking.csv", [{k: v for k, v in r.items() if k != "_key"} for r in results])
    write_csv(out / "lovo.csv", rows)
    write_csv(out / "date_cross.csv", cross)


if __name__ == "__main__":
    main()
