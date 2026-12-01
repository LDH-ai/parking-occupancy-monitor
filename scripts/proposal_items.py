"""제안서 항목(형태학 변형·열화 시험)의 D 방식 평가와 포스터용 tidy CSV·미리보기 그래프.

  python scripts/proposal_items.py morphology --root <followup_stored_ref>
  python scripts/proposal_items.py degradation --root <followup_stored_ref> --targets L S P+L:and ...
  python scripts/proposal_items.py tidy --root <followup_stored_ref>

- 모든 평가는 D 방식(저장 기준 빈 칸 + 설치자 입력 + 사건 판정), 최소 분모 적용 버전이 주 결과다.
- 형태학: 결합마다 followup_all_combos.py로 시점 제외 검증을 다시 한다(변형마다 전역 변수를 학습 폴드에서 다시 고름).
- 열화: 깨끗한 영상에서 시점 5개 전체로 고른 설정을 고정해 열화 영상에 적용한다(재보정 없음, 제안서 '표본화와 잡음').
"""

import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

from experiment_v4 import online  # noqa: E402
from experiment_v4.evaluate import TUNING_VIEWS, load_videos, selection_key  # noqa: E402
from experiment_v4.online import COMBINATIONS, FEATURES  # noqa: E402
from experiment_v4.scoring import Tally  # noqa: E402
from experiment_v4.stored import StoredParams, initial_from_labels, run_states  # noqa: E402

VIEW_LABEL = {"shared_carpark": "탑뷰(sample_1)", "olgarose_lot_1": "ParkingLot 1(sample_3)",
              "olgarose_lot_2": "ParkingLot 2(sample_4)", "ufpa_2020_0319": "UFPA 3/19",
              "ufpa_2020_0320": "UFPA 3/20", "school_sample_2": "학교", "ALL": "전체(시점별 최대)"}
MORPH_COMBOS = ["P", "P+L:and", "P+L:mean", "P+S:mean", "P+H:mean"]
PY = str(ROOT / ".venv/Scripts/python.exe")


def all_combos():
    import followup_all_combos as f
    return {c[0]: c for c in list(COMBINATIONS) + f.EXTRA}


def ci_from_items(items, reps=300, seed=0):
    if not items:
        return None, None
    rng = np.random.default_rng(seed)
    flags = np.array([bool(i[0]) for i in items], float)
    values = [flags[rng.integers(0, len(flags), len(flags))].mean() for _ in range(reps)]
    low, high = np.percentile(values, [2.5, 97.5])
    return float(low), float(high)


def checkpoint_name(name):
    return name.replace(":", "_").replace("+", "-")


# ---------- 형태학 ----------

def morphology(root, top_p_combos):
    combos = list(dict.fromkeys(MORPH_COMBOS + top_p_combos))
    for variant in ("none", "open", "close"):
        cache = root / "morphology" / "cache" / variant
        out = root / "morphology" / variant
        subprocess.run([PY, str(ROOT / "scripts/followup_all_combos.py"), "--cache", str(cache), "--out", str(out),
                        "--floor", "--combos", *combos], check=True)
    return combos


# ---------- 열화 ----------

def fixed_params(root, name, anchor=0.0):
    folder = root / ("all_combos_floor_anchor" if anchor else "all_combos_floor") / "checkpoints"
    table = json.loads((folder / f"{checkpoint_name(name)}.json").read_text(encoding="utf-8"))
    key = min(table, key=lambda k: (selection_key([table[k][v]["metrics"] for v in TUNING_VIEWS]), k))
    k, b, e, h = (float(part[1:]) for part in key.split("|"))
    return StoredParams(k, b, e, h, "S", "installer", anchor), key


def evaluate_cache(cache, combo, params, floor=True):
    import followup_all_combos as f
    from followup_stored_ref import CANDIDATES, exclude_stored
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    videos = load_videos(cache, TUNING_VIEWS)
    exclude_stored(videos, candidates)
    result = {}
    for view, vs in videos.items():
        first = sorted(vs, key=lambda v: v.video_id)[0]
        columns = [first.slot_index[first.column_of[s]] for s in candidates[view]["slots"]]
        tally = Tally()
        for video in vs:
            scores = f.feature_scores(video, first, columns, floor)
            initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
            index = [FEATURES.index(x) for x in combo[1]]
            if combo[2] == "mean":
                out = run_states(np.nanmean(scores[:, :, index], axis=2), video.times, params, initial)
            else:
                parts = [run_states(scores[:, :, i], video.times, params, initial) for i in index]
                out = parts[0] if combo[2] == "single" else online.combine(parts, combo[2])
            tally.add(video.tally(out))
        result[view] = tally
    return result


def degradation(root, targets):
    combos = all_combos()
    rows = []
    checkpoint = root / "degradation" / "results.json"
    done = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {}
    conditions = [("clean", "none", ROOT / "results/runs/experiment-v4-2026-11-30/cache")] + [
        (name.split("_")[0] if not name.startswith("res") else "resolution", name, root / "degradation" / "cache" / name)
        for name in ("res75", "res50", "blur_s1.5", "blur_s3", "noise_s5", "noise_s10")]
    for spec in targets:   # "이름" 또는 "이름@anchor"(사건 기준점 하한 1.0 판)
        target, anchor = (spec.split("@")[0], 1.0) if spec.endswith("@anchor") else (spec, 0.0)
        params, key = fixed_params(root, target, anchor)
        for kind, level, cache in conditions:
            tag = f"{spec}|{level}"
            if tag not in done:   # 체크포인트
                tallies = evaluate_cache(cache, combos[target], params)
                done[tag] = {view: {"metrics": t.metrics(), "ci": ci_from_items(t.occupied_items)}
                             for view, t in tallies.items()}
                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                checkpoint.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
                print(tag, "done", flush=True)
            for view, entry in done[tag].items():
                rows.append(tidy_row(target, combos[target], view, entry["metrics"], entry["ci"], "degradation",
                                     kind, level, True, key, anchor=anchor))
    write(root / "degradation" / "degradation_tidy.csv", rows)
    return rows


# ---------- tidy ----------

FIELDS = ["config", "feature_set", "combine", "denominator_floor", "anchor_floor", "view", "view_label", "experiment", "condition",
          "level", "false_empty", "false_empty_ci_low", "false_empty_ci_high", "recall", "hold", "false_occupied",
          "floor_fp", "event_detect", "event_delay_s", "n_occupied_segments", "n_free_segments", "qualified", "rank",
          "params", "fps"]


def tidy_row(name, combo, view, m, ci, experiment, condition, level, floor, params, qualified=None, rank=None, fps=None,
             anchor=0.0):
    return {"config": name, "feature_set": "+".join(combo[1]), "combine": combo[2], "denominator_floor": floor,
            "anchor_floor": anchor,
            "view": view, "view_label": VIEW_LABEL.get(view, view), "experiment": experiment, "condition": condition,
            "level": level, "false_empty": m.get("false_vacant_rate"),
            "false_empty_ci_low": ci[0] if ci else None, "false_empty_ci_high": ci[1] if ci else None,
            "recall": m.get("free_recall"), "hold": m.get("hold_rate"), "false_occupied": m.get("false_occupied_rate"),
            "floor_fp": m.get("floor_false_positive"), "event_detect": m.get("event_detection"),
            "event_delay_s": m.get("median_delay_s"), "n_occupied_segments": m.get("occupied_segments"),
            "n_free_segments": m.get("free_segments"), "qualified": qualified, "rank": rank, "params": params, "fps": fps}


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (round(v, 5) if isinstance(v, float) else v) for k, v in row.items()})


def combo_tidy(folder, floor, experiment, condition="clean", level="none", anchor=0.0):
    """followup_all_combos 결과 폴더 → 결합 × 시점(시점 제외 검증) + 전체 행."""
    combos = all_combos()
    ranking = list(csv.DictReader((folder / "ranking.csv").open(encoding="utf-8")))
    rank = {r["variant"]: i + 1 for i, r in enumerate(ranking)}
    summary = {r["variant"]: r for r in ranking}
    rows = []
    for r in csv.DictReader((folder / "lovo.csv").open(encoding="utf-8")):
        name = r["variant"]
        table = json.loads((folder / "checkpoints" / f"{checkpoint_name(name)}.json").read_text(encoding="utf-8"))
        items = table[r["config"]][r["held_out_view"]]["occupied_items"]
        metrics = {k: (float(v) if v not in ("", "None") else None) for k, v in r.items()
                   if k not in ("variant", "held_out_view", "config", "second")}
        rows.append(tidy_row(name, combos[name], r["held_out_view"], metrics, ci_from_items(items), experiment,
                             condition, level, floor, r["config"], summary[name]["qualified"] == "True", rank[name],
                             anchor=anchor))
    for name, s in summary.items():
        m = {"false_vacant_rate": float(s["max_false_vacant"]), "free_recall": float(s["min_free_recall"]),
             "hold_rate": float(s["max_hold"]), "false_occupied_rate": float(s["max_false_occupied"]),
             "floor_false_positive": float(s["max_floor_fp"])}
        rows.append(tidy_row(name, combos[name], "ALL", m, (float(s["fvr_ci_low"]), float(s["fvr_ci_high"])), experiment,
                             condition, level, floor, "LOVO", s["qualified"] == "True", rank[name], anchor=anchor))
    return rows


def plot_bars(rows, path, title, top=15):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams["font.family"] = "Malgun Gothic"
    matplotlib.rcParams["axes.unicode_minus"] = False
    overall = sorted([r for r in rows if r["view"] == "ALL"], key=lambda r: r["rank"])[:top]
    names = [r["config"] for r in overall][::-1]
    values = [100 * r["false_empty"] for r in overall][::-1]
    lows = [100 * (r["false_empty"] - r["false_empty_ci_low"]) for r in overall][::-1]
    highs = [100 * (r["false_empty_ci_high"] - r["false_empty"]) for r in overall][::-1]
    colors = ["#2f7d4f" if r["qualified"] else "#b0b6b3" for r in overall][::-1]
    fig, ax = plt.subplots(figsize=(8, 0.38 * len(names) + 1.4))
    ax.barh(names, values, xerr=[lows, highs], color=colors, capsize=3)
    ax.set_xlabel("시점별 최대 거짓 빈자리율 (%) · 막대 끝: 부트스트랩 95% 구간")
    ax.set_title(title + "\n초록=자격 통과(재현율≥0.80, 보류≤10%), 회색=미달")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def plot_conditions(rows, path, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams["font.family"] = "Malgun Gothic"
    matplotlib.rcParams["axes.unicode_minus"] = False
    order = ["none", "res75", "res50", "blur_s1.5", "blur_s3", "noise_s5", "noise_s10", "dilate", "open", "close"]
    configs = sorted({r["config"] for r in rows})
    levels = [lv for lv in order if any(r["level"] == lv for r in rows)]
    fig, ax = plt.subplots(figsize=(9, 4.2))
    width = 0.8 / max(1, len(configs))
    for i, config in enumerate(configs):
        worst = []
        for level in levels:
            values = [r["false_empty"] for r in rows if r["config"] == config and r["level"] == level
                      and r["view"] != "ALL" and r["false_empty"] is not None]
            worst.append(100 * max(values) if values else np.nan)
        ax.bar(np.arange(len(levels)) + i * width, worst, width, label=config)
    ax.set_xticks(np.arange(len(levels)) + width * (len(configs) - 1) / 2)
    ax.set_xticklabels(levels)
    ax.set_ylabel("시점별 최대 거짓 빈자리율 (%)")
    ax.set_title(title)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def speed_by_resolution(root, seconds=90):
    """UFPA 3/20 s0009(22칸)에서 해상도 100·75·50% 처리 속도. 다른 계산이 없을 때 단독 실행한다."""
    import time
    import cv2
    from experiment_v4.geometry import load_views
    from experiment_v4.stored import StoredStream
    from experiment_v4.online import FREE, OCCUPIED
    path = root / "degradation" / "speed_resolution.csv"
    if path.exists():
        return list(csv.DictReader(path.open(encoding="utf-8-sig")))
    frozen = json.loads((root / "frozen_final.json").read_text(encoding="utf-8"))   # 최종 동결(S, 기준점 하한 1.0)
    params = StoredParams(**frozen["params"])
    view = load_views()["ufpa_2020_0320"]
    rows = []
    for level, scale in (("none", 1.0), ("res75", 0.75), ("res50", 0.5)):
        capture = cv2.VideoCapture(str(view.videos["ufpa_0320_s0009"]))
        fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
        initial = [OCCUPIED if c.role == "slot" else FREE for c in view.cells if c.role != "reference"]
        detector = StoredStream(view.cells, 0.1, params, initial)
        loop, index = [], 0
        while index / fps < seconds:
            began = time.perf_counter()
            ok, frame = capture.read()
            if not ok:
                break
            if scale != 1.0:
                frame = cv2.resize(frame, (int(round(frame.shape[1] * scale)), int(round(frame.shape[0] * scale))),
                                   interpolation=cv2.INTER_AREA)
            detector.step(frame, index / fps, view.shift_at(index), (scale, scale))
            if index >= 30:
                loop.append(time.perf_counter() - began)
            index += 1
        capture.release()
        rows.append({"level": level, "size": f"{frame.shape[1]}x{frame.shape[0]}", "frames": len(loop),
                     "fps": round(len(loop) / sum(loop), 2), "loop_median_ms": round(float(np.median(loop)) * 1000, 2)})
        print(rows[-1], flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("morphology", "degradation", "tidy", "speed"))
    parser.add_argument("--root", required=True)
    parser.add_argument("--targets", nargs="*", default=[])
    parser.add_argument("--extra-p", nargs="*", default=[])
    args = parser.parse_args()
    root = Path(args.root)
    if args.stage == "morphology":
        print(morphology(root, args.extra_p))
    elif args.stage == "speed":
        speed_by_resolution(root)
    elif args.stage == "degradation":
        rows = degradation(root, args.targets)
        speed_path = root / "degradation" / "speed_resolution.csv"
        if speed_path.exists():   # 해상도 행에 처리 속도를 붙인다(S 단독 동결 D로 측정, 결합과 무관한 근사)
            fps = {r["level"]: float(r["fps"]) for r in csv.DictReader(speed_path.open(encoding="utf-8-sig"))}
            for row in rows:
                row["fps"] = fps.get(row["level"]) if row["condition"] in ("clean", "resolution") else None
            write(root / "degradation" / "degradation_tidy.csv", rows)
        plot_conditions(rows, root / "degradation" / "degradation_preview.png",
                        "열화 시험(깨끗한 영상에서 고른 설정 고정) - D 방식")
    else:
        rows = combo_tidy(root / "all_combos_floor", True, "all_combos") + combo_tidy(root / "all_combos", False, "all_combos")
        anchored = root / "all_combos_floor_anchor"
        if (anchored / "ranking.csv").exists():
            rows += combo_tidy(anchored, True, "all_combos", anchor=1.0)
        write(root / "all_combos_tidy.csv", rows)
        plot_bars([r for r in rows if r["denominator_floor"] and not r["anchor_floor"]], root / "all_combos_floor_preview.png",
                  "D 방식 결합 비교(최소 분모 적용, 상위 15)")
        plot_bars([r for r in rows if not r["denominator_floor"]], root / "all_combos_nofloor_preview.png",
                  "D 방식 결합 비교(최소 분모 없음, 상위 15)")
        if (anchored / "ranking.csv").exists():
            plot_bars([r for r in rows if r["anchor_floor"]], root / "all_combos_floor_anchor_preview.png",
                      "D 방식 결합 비교(최소 분모 + 사건 기준점 하한 1.0, 상위 15)")
        morph_rows = []
        for variant in ("none", "open", "close"):
            folder = root / "morphology" / variant
            if (folder / "ranking.csv").exists():
                morph_rows += combo_tidy(folder, True, "morphology", "morphology", variant)
        dilate = [dict(r, experiment="morphology", condition="morphology", level="dilate")
                  for r in combo_tidy(root / "all_combos_floor", True, "all_combos")
                  if r["config"] in {m["config"] for m in morph_rows}]
        if morph_rows:
            write(root / "morphology" / "morphology_tidy.csv", dilate + morph_rows)
            plot_conditions(dilate + morph_rows, root / "morphology" / "morphology_preview.png",
                            "픽셀 비율 형태학 변형(D 방식, 변형마다 시점 제외 검증)")


if __name__ == "__main__":
    main()
