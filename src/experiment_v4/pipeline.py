"""튜닝·검증·순위 파이프라인(설계 v4 5·6·8절, 속도 조정 반영)."""

import csv
from dataclasses import asdict, replace
import json
from pathlib import Path
import time

import numpy as np

from .evaluate import (TUNING_VIEWS, choose, date_cross, decision_grid, grid_metrics, leave_one_view_out,
                       load_videos, params_dict, selection_key, summarize, view_tally, REF_GRID)
from .online import COMBINATIONS, DecisionParams, ReferenceParams
from .scoring import bootstrap_max_fvr

COMPLEXITY = {"single": 1, "and": 2, "or": 2, "mean": 2, "vote": 3}
FEATURE_COST = {"P": 1, "L": 1, "E": 1, "S": 1, "H": 3}   # H는 히스토그램·LBP로 가장 무겁다


def write_csv(path, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with Path(path).open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def round_metrics(metrics):
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in metrics.items()}


def ref_coordinate_grid():
    """기준값 변수는 기본값에서 한 번에 하나씩만 바꾼다(전체 243조합 대신 11조합)."""
    base = ReferenceParams()
    grid = [base]
    for name, values in REF_GRID.items():
        for value in values:
            candidate = replace(base, **{name: value})
            if candidate not in grid:
                grid.append(candidate)
    return grid


def held_out_rows(label, held, stab=0.0):
    rows = []
    for view, (key, metrics) in held.items():
        rows.append({"config": label, "held_out_view": view, **params_dict(key), **round_metrics(metrics)})
    return rows


def rank_entry(label, combo, held, tallies, stab):
    metrics = [m for _, m in held.values()]
    key = selection_key(metrics)
    shortfall, worst = summarize(metrics)
    view_tallies = [tallies[(k, view)] for view, (k, _) in held.items()]
    ci = bootstrap_max_fvr(view_tallies, reps=300)
    name, features, mode = combo
    return {"config": label, "combo": name, "stabilization_s": stab, "qualified": key[0] == 0,
            "tier": key[0], "shortfall": shortfall, "max_false_vacant": worst["fvr"], "max_false_occupied": worst["focc"],
            "max_floor_fp": worst["floor"], "max_hold": worst["hold"],
            "min_free_recall": min((m["free_recall"] for m in metrics if m["free_recall"] is not None), default=None),
            "max_fvr_ci_low": ci[0], "max_fvr_ci_mid": ci[1], "max_fvr_ci_high": ci[2],
            "complexity": COMPLEXITY[mode], "cost": sum(FEATURE_COST[f] for f in features), "_key": key}


def run(cache_dir, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    videos = load_videos(cache_dir, TUNING_VIEWS)
    log = []

    def note(message):
        line = f"[{time.perf_counter() - started:7.0f}s] {message}"
        print(line, flush=True)
        log.append(line)

    # A단계: 모든 결합 x 판정 변수 27조합, 기준값 변수는 기본값
    dgrid = decision_grid()
    base_ref = [ReferenceParams()]
    table, tallies = grid_metrics(videos, COMBINATIONS, dgrid, base_ref,
                                  progress=lambda i, n: note(f"A단계 결합 {i}/{n}"))
    rows, ranking = [], []
    for combo in COMBINATIONS:
        held = leave_one_view_out(table, combo[0])
        rows += held_out_rows(combo[0], held)
        ranking.append(rank_entry(combo[0], combo, held, tallies, 0.0))
    write_csv(out / "stageA_lovo.csv", rows)
    ranking.sort(key=lambda r: (r["_key"], r["complexity"], r["cost"]))
    write_csv(out / "stageA_ranking.csv", [{k: v for k, v in r.items() if k != "_key"} for r in ranking])
    top = [next(c for c in COMBINATIONS if c[0] == r["combo"]) for r in ranking[:3]]
    note(f"A단계 상위 3: {[c[0] for c in top]}")

    # B단계: 상위 3 결합의 기준값 변수(좌표 탐색 11조합) x 판정 변수
    rgrid = ref_coordinate_grid()
    table_b, tallies_b = grid_metrics(videos, top, dgrid, rgrid, progress=lambda i, n: note(f"B단계 {i}/{n}"))
    # C단계: 상위 3 결합 + 시간 안정화 0.5·1.0초(기준값 변수는 B단계 전체 범위)
    for stab in (0.5, 1.0):
        extra, extra_tallies = grid_metrics(videos, top, dgrid, rgrid, stabilization=stab,
                                            progress=lambda i, n: note(f"C단계 안정화 {stab}s {i}/{n}"))
        table_b.update(extra)
        tallies_b.update(extra_tallies)
    final_rows, final_ranking, cross_rows = [], [], []
    for combo in top:
        for stab in (0.0, 0.5, 1.0):
            label = combo[0] + (f"+stab{stab}" if stab else "")
            held = leave_one_view_out(table_b, combo[0], stabilization=stab)
            final_rows += held_out_rows(label, held, stab)
            final_ranking.append(rank_entry(label, combo, held, tallies_b, stab))
            for direction, (key, metrics) in date_cross(table_b, combo[0], stab).items():
                cross_rows.append({"config": label, "direction": direction, **params_dict(key), **round_metrics(metrics)})
    final_ranking.sort(key=lambda r: (r["_key"], r["complexity"], r["stabilization_s"], r["cost"]))
    best = final_ranking[0]
    # 1위와 부트스트랩 95% 구간이 겹치는 구성은 동급 → 가장 단순·빠른 구성
    tied = [r for r in final_ranking if r["tier"] == best["tier"]
            and r["max_fvr_ci_low"] <= best["max_fvr_ci_high"] and r["shortfall"] <= best["shortfall"] + 1e-9]
    chosen = min(tied, key=lambda r: (r["complexity"], r["stabilization_s"], r["cost"], r["_key"]))
    write_csv(out / "final_lovo.csv", final_rows)
    write_csv(out / "date_cross.csv", cross_rows)
    write_csv(out / "final_ranking.csv", [{k: v for k, v in r.items() if k != "_key"} for r in final_ranking])
    combo = next(c for c in COMBINATIONS if c[0] == chosen["combo"])
    frozen_key = choose(table_b, combo[0], list(TUNING_VIEWS), chosen["stabilization_s"])
    frozen = {"chosen": {k: v for k, v in chosen.items() if k != "_key"}, "params": params_dict(frozen_key),
              "train_views": list(TUNING_VIEWS),
              "train_metrics": {v: round_metrics(table_b[frozen_key][v]) for v in TUNING_VIEWS},
              "rule": "LOVO 검증 지표로 자격(빈자리 재현율≥0.80, 보류율≤10%) → 시점별 최대 거짓 빈자리율 → 거짓 점유율·바닥 오탐·보류율. "
                      "자격 구성이 없으면 최대 거짓 빈자리율 5% 이하 구성 중 자격 부족분 최소, 그것도 없으면 최대 거짓 빈자리율 최소(절충). "
                      "1위와 부트스트랩(300회) 95% 구간이 겹치면 단순한 구성(단일<결합<다수결, 안정화 없음 우선, 계산 비용)."}
    (out / "frozen.json").write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    # 대조군: 자기 기록 보강 끔, 제한 없는 대칭 적응
    baseline_rows = []
    key = frozen_key
    off = (key[0], replace(key[1], augment=False), key[2], key[3])
    for view in TUNING_VIEWS:
        tally = view_tally(videos[view], combo, off[1], off[2], off[3])
        baseline_rows.append({"baseline": "self_history_off", "view": view, **round_metrics(tally.metrics())})
    write_csv(out / "baselines.csv", baseline_rows)
    (out / "tuning_log.txt").write_text("\n".join(log) + "\n", encoding="utf-8")
    note(f"선택: {chosen['config']} / 동결 {frozen['params']}")
    return frozen
