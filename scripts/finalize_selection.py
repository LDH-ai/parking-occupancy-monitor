"""최종 알고리즘 선정(결과를 보기 전 고정한 규칙), 동결, 학교 1회 적용, 포스터용 근거 그래프.

  python scripts/finalize_selection.py select    # 규칙 적용(동률 후보의 열화 시험을 먼저 계산)
  python scripts/finalize_selection.py freeze    # frozen_final.json + 학교 sample_2 1회(이미 있으면 건너뜀)
  python scripts/finalize_selection.py figures   # docs/project/final_selection/ 에 PNG(300dpi)·tidy CSV

선정 규칙(2026-12-01, 결과를 보기 전 고정):
  1) 주 결과판(저장 기준 최소 분모 + 사건 기준점 하한 1.0)에서 시점 제외 검증 자격 통과
  2) 시점별 최대 거짓 빈자리율 최소
  3) 동률(신뢰구간 겹침 포함)이면 열화 6조건 전체의 최악 거짓 빈자리율 최소 → 열화 조건 최악 재현율 최대
  4) 그다음 측정 칸(통로·바닥) 오탐 최소
  5) 그다음 단순성(특징 수)·처리 속도
  칸별 정답 임계는 쓰지 않는다.
"""

import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

RUN = ROOT / "results/runs/experiment-v4-2026-11-30"
REF = RUN / "followup_stored_ref"
MAIN = REF / "all_combos_floor_anchor"
FIG = ROOT / "docs/project/final_selection"
BASE_TARGETS = ["L", "S", "L+S:mean", "L+E+S:vote", "P+L:and"]
DEGRADED = ["res75", "res50", "blur_s1.5", "blur_s3", "noise_s5", "noise_s10"]
LEVEL_LABEL = {"none": "깨끗함", "res75": "해상도 75%", "res50": "해상도 50%", "blur_s1.5": "흐림 σ1.5",
               "blur_s3": "흐림 σ3", "noise_s5": "잡음 σ5", "noise_s10": "잡음 σ10"}
VERSIONS = [("all_combos", "분모 없음"), ("all_combos_floor", "최소 분모"), ("all_combos_floor_anchor", "최소 분모 + 기준점 하한")]


def ranking(folder):
    return list(csv.DictReader((folder / "ranking.csv").open(encoding="utf-8")))


def as_float(x):
    return None if x in ("", "None", None) else float(x)


def complexity(name):
    features = name.split(":")[0].split("+")
    return len(features)


def tie_set(rows):
    qualified = [r for r in rows if r["qualified"] == "True"]
    best = min(qualified, key=lambda r: float(r["max_false_vacant"]))
    high = float(best["fvr_ci_high"])
    return [r for r in qualified if float(r["fvr_ci_low"]) <= high], best


def select():
    import proposal_items as p
    rows = ranking(MAIN)
    tied, best = tie_set(rows)
    targets = BASE_TARGETS + [f"{r['variant']}@anchor" for r in tied]
    if "P+L:and@anchor" not in targets:
        targets.append("P+L:and@anchor")
    p.degradation(REF, list(dict.fromkeys(targets)))
    done = json.loads((REF / "degradation" / "results.json").read_text(encoding="utf-8"))
    table = []
    for r in tied:
        name = r["variant"]
        fvr, recall = [], []
        for level in DEGRADED:
            for view, entry in done[f"{name}@anchor|{level}"].items():
                m = entry["metrics"]
                if m["false_vacant_rate"] is not None:
                    fvr.append(m["false_vacant_rate"])
                if m["free_recall"] is not None:
                    recall.append(m["free_recall"])
        table.append({"config": name, "max_false_empty": float(r["max_false_vacant"]),
                      "ci_low": float(r["fvr_ci_low"]), "ci_high": float(r["fvr_ci_high"]),
                      "min_recall": float(r["min_free_recall"]), "max_hold": float(r["max_hold"]),
                      "degraded_worst_false_empty": max(fvr), "degraded_worst_recall": min(recall),
                      "max_floor_fp": float(r["max_floor_fp"]), "n_features": complexity(name)})
    # 규칙 2의 동률 집합(신뢰구간 겹침) 안에서는 규칙 3·4·5 순서로 정한다
    table.sort(key=lambda t: (t["degraded_worst_false_empty"], -t["degraded_worst_recall"], t["max_floor_fp"],
                              t["n_features"], t["config"]))
    for i, t in enumerate(table, 1):
        t["selection_rank"] = i
    FIG.mkdir(parents=True, exist_ok=True)
    write(FIG / "selection_table.csv", table)
    (FIG / "selection.json").write_text(json.dumps(
        {"rule": __doc__.split("선정 규칙")[1].strip(), "main_version": "all_combos_floor_anchor",
         "best_max_false_empty": float(best["max_false_vacant"]), "tie_ci_high": float(best["fvr_ci_high"]),
         "tied": [t["config"] for t in table], "winner": table[0]["config"], "table": table},
        ensure_ascii=False, indent=2), encoding="utf-8")
    for t in table:
        print(t)
    print("winner:", table[0]["config"])


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0])
    for row in rows:
        fields += [k for k in row if k not in fields]
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (round(v, 5) if isinstance(v, float) else v) for k, v in row.items()})


# ---------- 동결·학교 1회 ----------

def freeze():
    import proposal_items as p
    import followup_all_combos as f
    from experiment_v4 import online
    from experiment_v4.evaluate import TUNING_VIEWS, load_videos
    from experiment_v4.online import FEATURES, HOLD, OCCUPIED
    from experiment_v4.pipeline import round_metrics
    from experiment_v4.stored import initial_from_labels, run_states
    from followup_stored_ref import CANDIDATES
    selection = json.loads((FIG / "selection.json").read_text(encoding="utf-8"))
    name = selection["winner"]
    combo = p.all_combos()[name]
    params, key = p.fixed_params(REF, name, 1.0)
    current = json.loads((REF / "frozen_D.json").read_text(encoding="utf-8"))
    same = name == "S" and vars(params) == dict(current["params"], anchor_floor=0.0)
    lovo = [r for r in csv.DictReader((MAIN / "lovo.csv").open(encoding="utf-8")) if r["variant"] == name]
    frozen = {"method": "D: 저장 기준 빈 칸(화면 밝기 정규화, 최소 분모, 갱신 없음) + 처음 상태 설치자 입력 + 사건으로만 상태 변경"
                        "(사건 기준점 하한 1.0)",
              "combo": {"name": name, "features": list(combo[1]), "combine": combo[2]},
              "params": vars(params), "config_key": key, "denominator_floor": dict(online.REFERENCE_FLOOR),
              "anchor_floor": 1.0, "h_scale": f.H_SCALE, "train_views": list(TUNING_VIEWS),
              "lovo": {r["held_out_view"]: {"config": r["config"], "false_vacant_rate": as_float(r["false_vacant_rate"]),
                                            "free_recall": as_float(r["free_recall"]), "hold_rate": as_float(r["hold_rate"]),
                                            "floor_false_positive": as_float(r["floor_false_positive"])} for r in lovo},
              "selection": {k: selection[k] for k in ("rule", "tied", "winner")},
              "same_as_frozen_D": same,
              "stored_reference_slots": json.loads(CANDIDATES.read_text(encoding="utf-8"))}
    path = REF / "frozen_final.json"
    if not path.exists():
        path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    frozen = json.loads(path.read_text(encoding="utf-8"))
    school_path = REF / "school_final_once.json"
    if school_path.exists():   # 학교 1회 원칙
        print(school_path.read_text(encoding="utf-8"))
        return
    if frozen["same_as_frozen_D"]:
        print("현재 동결과 같아 학교 재적용 없음")
        return
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))["school_sample_2"]
    video = load_videos(RUN / "cache", ["school_sample_2"])["school_sample_2"][0]
    lo, hi = candidates["excluded_scoring_frames"]
    keep = ~((video.frame_ids >= lo) & (video.frame_ids <= hi))
    for segment in video.segments:
        segment.frames = [i for i in segment.frames if keep[i]]
        segment.times = [video.times[i] for i in segment.frames]
    video.segments = [s for s in video.segments if s.frames]
    fps = float(video.frame_ids[-1] / video.times[-1])
    video.events = [e for e in video.events if not (lo / fps - 1 <= e.time <= hi / fps + 1)]
    video.low_slots = set(video.low_slots) | set(candidates["slots"])
    position = int(np.flatnonzero(video.frame_ids == candidates["frame_id"])[0])
    columns = [video.slot_index[video.column_of[s]] for s in candidates["slots"]]
    from experiment_v4.stored import StoredParams
    params = StoredParams(**frozen["params"])
    scores = f.feature_scores(video, video, columns, True, at=position)
    initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
    index = [FEATURES.index(x) for x in combo[1]]
    if combo[2] == "mean":
        output = run_states(np.nanmean(scores[:, :, index], axis=2), video.times, params, initial)
    else:
        parts = [run_states(scores[:, :, i], video.times, params, initial) for i in index]
        output = parts[0] if combo[2] == "single" else online.combine(parts, combo[2])
    output[~keep] = HOLD
    metrics = video.tally(output).metrics()
    probes = output[keep][:, video.probe_columns]
    metrics["floor_false_positive"] = float(np.mean(probes == OCCUPIED)) if probes.size else None
    result = {"note": "학교 영상에는 독립 평가 구간의 실제 입출차가 없어, 거짓 빈자리와 바닥 오탐만 검증했다.",
              "run_once": True, "combo": name, "params": frozen["params"],
              "stored_reference": {"slot": candidates["slots"], "frame_id": candidates["frame_id"],
                                   "excluded_scoring_frames": [lo, hi]},
              "metrics": round_metrics(metrics)}
    school_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


# ---------- 그래프 ----------

def setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 10,
                                "axes.spines.top": False, "axes.spines.right": False})
    return plt


GREEN, GREY, BLUE, ORANGE, RED = "#2f7d4f", "#b0b6b3", "#2b5d9b", "#d9822b", "#b23a3a"


def figures():
    import proposal_items as p
    plt = setup()
    FIG.mkdir(parents=True, exist_ok=True)
    selection = json.loads((FIG / "selection.json").read_text(encoding="utf-8"))
    winner = selection["winner"]

    # 1) 45개 결합 산점도: 최소 재현율 vs 최대 거짓 빈자리(주 결과판)
    rows = []
    for r in ranking(MAIN):
        rows.append({"config": r["variant"], "version": "최소 분모 + 기준점 하한", "qualified": r["qualified"] == "True",
                     "max_false_empty": float(r["max_false_vacant"]), "ci_low": float(r["fvr_ci_low"]),
                     "ci_high": float(r["fvr_ci_high"]), "min_recall": float(r["min_free_recall"]),
                     "max_hold": float(r["max_hold"]), "max_floor_fp": float(r["max_floor_fp"])})
    write(FIG / "fig1_scatter.csv", rows)
    fig, ax = plt.subplots(figsize=(7.2, 5))
    ax.axvspan(0.8, 1.04, color=GREEN, alpha=0.07)
    ax.axvline(0.8, color=GREEN, ls="--", lw=1)
    ax.text(0.81, 0.97, "자격: 재현율 ≥ 0.80\n(보류 ≤ 10%)", transform=ax.get_xaxis_transform(), va="top", color=GREEN, fontsize=9)
    rng = np.random.default_rng(0)
    for r in rows:
        x = r["min_recall"] + rng.uniform(-0.012, 0.012)
        color = GREEN if r["qualified"] else GREY
        ax.scatter(x, 100 * r["max_false_empty"], s=70 if r["config"] == winner else 28, color=RED if r["config"] == winner else color,
                   edgecolor="white", lw=0.6, zorder=3)
    # 겹치는 점은 묶어서 한 번만 적는다
    groups = {}
    for r in rows:
        groups.setdefault((round(r["min_recall"], 1), round(100 * r["max_false_empty"], 1), r["qualified"]), []).append(r["config"])
    for (x, y, q), names in groups.items():
        if not q and "P+L:and" not in names:
            continue
        text = names[0] if len(names) == 1 else f"{len(names)}개 결합"
        ax.annotate(text, (x, y), xytext=(-6, 6), textcoords="offset points", ha="right", fontsize=8, color="#333")
    best = next(r for r in rows if r["config"] == winner)
    ax.annotate(f"최종 {winner}\n거짓 빈자리 {100 * best['max_false_empty']:.1f}%, 재현율 {best['min_recall']:.2f}",
                (best["min_recall"], 100 * best["max_false_empty"]), xytext=(-150, 40), textcoords="offset points",
                fontsize=9, color=RED, arrowprops=dict(arrowstyle="->", color=RED, lw=1))
    ax.set_xlim(-0.04, 1.04)
    ax.set_xlabel("시점별 최소 빈자리 재현율")
    ax.set_ylabel("시점별 최대 거짓 빈자리율 (%)")
    ax.set_title(f"D 방식 45개 결합(시점 제외 검증) · 빨강 = 최종 선정 {winner}")
    fig.tight_layout()
    fig.savefig(FIG / "fig1_scatter.png", dpi=300)
    plt.close(fig)

    # 2) 상위 결합 시점별 막대
    tidy = p.combo_tidy(MAIN, True, "all_combos", anchor=1.0)
    top = [r["variant"] for r in ranking(MAIN)[:5]]
    top = [winner] + [n for n in top if n != winner][:4]   # 최종 선정을 맨 앞(빨강)에
    views = ["shared_carpark", "olgarose_lot_1", "olgarose_lot_2", "ufpa_2020_0319", "ufpa_2020_0320"]
    sub = [r for r in tidy if r["config"] in top and r["view"] in views]
    write(FIG / "fig2_top_by_view.csv", sub)
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    width = 0.8 / len(top)
    colors = [RED, BLUE, ORANGE, GREEN, "#7a5195"]
    for i, name in enumerate(top):
        for ax, key, scale in ((axes[0], "false_empty", 100), (axes[1], "recall", 1)):
            values = [next((scale * (r[key] or 0) for r in sub if r["config"] == name and r["view"] == v), np.nan) for v in views]
            ax.bar(np.arange(len(views)) + i * width, values, width, label=name, color=colors[i % len(colors)])
    for ax, title in ((axes[0], "거짓 빈자리율 (%)"), (axes[1], "빈자리 재현율")):
        ax.set_xticks(np.arange(len(views)) + width * (len(top) - 1) / 2)
        ax.set_xticklabels([p.VIEW_LABEL[v].replace("(", "\n(") for v in views], fontsize=8)
        ax.set_title(title)
    axes[1].axhline(0.8, color=GREEN, ls="--", lw=1)
    axes[0].legend(fontsize=8)
    fig.suptitle("상위 결합의 시점별 결과(그 시점을 빼고 고른 설정 적용)")
    fig.tight_layout()
    fig.savefig(FIG / "fig2_top_by_view.png", dpi=300)
    plt.close(fig)

    # 3) 열화 조건별 선 그래프(주 결과판, 설정 고정)
    done = json.loads((REF / "degradation" / "results.json").read_text(encoding="utf-8"))
    targets = selection["tied"] + (["P+L:and"] if "P+L:and" not in selection["tied"] else [])
    shown = [n for n in selection["tied"][:4]] + [n for n in ("L", "P+L:and") if n not in selection["tied"][:4]]
    levels = ["none"] + DEGRADED
    deg = []
    for name in targets:
        for level in levels:
            entry = done.get(f"{name}@anchor|{level}")
            if not entry:
                continue
            for view, e in entry.items():
                m = e["metrics"]
                deg.append({"config": name, "level": level, "level_label": LEVEL_LABEL[level], "view": view,
                            "view_label": p.VIEW_LABEL[view], "false_empty": m["false_vacant_rate"],
                            "false_empty_ci_low": e["ci"][0] if e["ci"] else None,
                            "false_empty_ci_high": e["ci"][1] if e["ci"] else None,
                            "recall": m["free_recall"], "hold": m["hold_rate"], "floor_fp": m["floor_false_positive"],
                            "anchor_floor": 1.0, "denominator_floor": True})
    write(FIG / "fig3_degradation.csv", deg)
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    for i, name in enumerate(shown):   # 그래프는 선정 상위 4개 + L + 제안서 P+L AND만(CSV에는 동률 후보 전부)
        worst_f = [max([d["false_empty"] for d in deg if d["config"] == name and d["level"] == lv and d["false_empty"] is not None],
                       default=np.nan) for lv in levels]
        worst_r = [min([d["recall"] for d in deg if d["config"] == name and d["level"] == lv and d["recall"] is not None],
                       default=np.nan) for lv in levels]
        style = dict(lw=2.8, color=RED, zorder=5) if name == winner else dict(lw=1.3, color=[BLUE, ORANGE, GREEN, GREY, "#7a5195", "#555"][i % 6])
        axes[0].plot(range(len(levels)), 100 * np.array(worst_f), marker="o", label=name, **style)
        axes[1].plot(range(len(levels)), worst_r, marker="o", label=name, **style)
    for ax, title in ((axes[0], "시점별 최대 거짓 빈자리율 (%)"), (axes[1], "시점별 최소 빈자리 재현율")):
        ax.set_xticks(range(len(levels)))
        ax.set_xticklabels([LEVEL_LABEL[lv] for lv in levels], rotation=30, fontsize=8)
        ax.set_title(title)
    axes[1].axhline(0.8, color=GREEN, ls="--", lw=1)
    axes[0].legend(fontsize=7.5, ncol=2)
    fig.suptitle("열화 시험: 깨끗한 영상에서 고른 설정을 고정하고 한 요인씩 적용")
    fig.tight_layout()
    fig.savefig(FIG / "fig3_degradation.png", dpi=300)
    plt.close(fig)

    # 4) 형태학 변형 막대(주 결과판)
    morph = []
    base = {r["variant"]: r for r in ranking(MAIN)}
    variants = [("dilate", base)] + [(v, {r["variant"]: r for r in ranking(REF / "morphology" / f"{v}_anchor")})
                                     for v in ("none", "open", "close")]
    names = [n for n in variants[1][1]]
    for v, table in variants:
        for n in names:
            r = table[n]
            morph.append({"config": n, "morphology": v, "qualified": r["qualified"] == "True",
                          "max_false_empty": float(r["max_false_vacant"]), "ci_low": float(r["fvr_ci_low"]),
                          "ci_high": float(r["fvr_ci_high"]), "min_recall": float(r["min_free_recall"]),
                          "max_hold": float(r["max_hold"]), "max_floor_fp": float(r["max_floor_fp"])})
    write(FIG / "fig4_morphology.csv", morph)
    show = sorted(names, key=lambda n: min(m["max_false_empty"] for m in morph if m["config"] == n))[:8]
    fig, ax = plt.subplots(figsize=(10, 4.2))
    width = 0.2
    for i, (v, _) in enumerate(variants):
        values = [next(100 * m["max_false_empty"] for m in morph if m["config"] == n and m["morphology"] == v) for n in show]
        quals = [next(m["qualified"] for m in morph if m["config"] == n and m["morphology"] == v) for n in show]
        bars = ax.bar(np.arange(len(show)) + i * width, values, width, label=v, color=[BLUE, GREY, ORANGE, GREEN][i])
        for bar, q in zip(bars, quals):
            if q:
                ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), "★", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(np.arange(len(show)) + 1.5 * width)
    ax.set_xticklabels(show, fontsize=8)
    ax.set_ylabel("시점별 최대 거짓 빈자리율 (%)")
    ax.set_title("픽셀 비율(P) 형태학 변형: dilate(기준)·none·open·close · ★ = 자격 통과")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "fig4_morphology.png", dpi=300)
    plt.close(fig)

    # 5) v4(통로 기준 온라인 갱신) → D(저장 기준) → 최종 비교, 같은 칸 집합
    lovo_old = list(csv.DictReader((REF / "lovo.csv").open(encoding="utf-8")))
    lovo_main = [r for r in csv.DictReader((MAIN / "lovo.csv").open(encoding="utf-8")) if r["variant"] == winner]
    compare = []
    for label, source in (("v4 동결(S, 통로 기준)", [r for r in lovo_old if r["variant"] == "current_S"]),
                          ("D 동결(S, 저장 기준)", [r for r in lovo_old if r["variant"] == "D_stored_installer"]),
                          (f"최종({winner})", lovo_main)):
        for r in source:
            compare.append({"method": label, "view": r["held_out_view"], "view_label": p.VIEW_LABEL[r["held_out_view"]],
                            "false_empty": as_float(r["false_vacant_rate"]), "recall": as_float(r["free_recall"]),
                            "hold": as_float(r["hold_rate"]), "floor_fp": as_float(r["floor_false_positive"]),
                            "false_occupied": as_float(r["false_occupied_rate"])})
    write(FIG / "fig5_v4_to_D.csv", compare)
    metrics = [("false_empty", "최대 거짓 빈자리", max), ("recall", "최소 빈자리 재현율", min), ("hold", "최대 보류율", max),
               ("floor_fp", "최대 바닥 오탐", max)]
    methods = list(dict.fromkeys(c["method"] for c in compare))
    fig, ax = plt.subplots(figsize=(9, 4))
    width = 0.8 / len(methods)
    for i, method in enumerate(methods):
        values = [agg([c[key] for c in compare if c["method"] == method and c[key] is not None]) for key, _, agg in metrics]
        bars = ax.bar(np.arange(len(metrics)) + i * width, values, width, label=method, color=[GREY, BLUE, RED][i])
        for bar, v in zip(bars, values):
            ax.text(bar.get_x() + bar.get_width() / 2, v, f"{v:.2f}", ha="center", va="bottom", fontsize=7.5)
    ax.set_xticks(np.arange(len(metrics)) + width * (len(methods) - 1) / 2)
    ax.set_xticklabels([m[1] for m in metrics])
    ax.set_ylim(0, 1.12)
    ax.set_ylabel("비율 (0~1)")
    ax.set_title("v4(통로 기준 온라인 갱신) → D(저장 기준 빈 칸) 개선 · 같은 칸 집합, 시점 제외 검증")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(FIG / "fig5_v4_to_D.png", dpi=300)
    plt.close(fig)

    # 6) 처리 속도 막대
    speed = []
    for r in csv.DictReader((REF / "speed_D.csv").open(encoding="utf-8")):
        speed.append({"label": f"{p.VIEW_LABEL[r['view']]} {r['size']} · 이전 측정", "view": r["view"], "size": r["size"],
                      "slots": int(r["slots"]), "fps": float(r["fps"]), "source": "speed_D.csv"})
    resolution = REF / "degradation" / "speed_resolution.csv"
    if resolution.exists():
        for r in csv.DictReader(resolution.open(encoding="utf-8-sig")):
            speed.append({"label": f"UFPA 3/20 {r['size']} ({LEVEL_LABEL[r['level']].replace('깨끗함', '원본')})",
                          "view": "ufpa_2020_0320", "size": r["size"], "slots": 22, "fps": float(r["fps"]),
                          "source": "speed_resolution.csv"})
    write(FIG / "fig6_speed.csv", speed)
    fig, ax = plt.subplots(figsize=(8, 0.45 * len(speed) + 1.4))
    ax.barh([s["label"] for s in speed][::-1], [s["fps"] for s in speed][::-1], color=BLUE)
    ax.axvline(15, color=RED, ls="--", lw=1)
    ax.text(15.3, -0.75, "목표 15 FPS", color=RED, fontsize=8)
    for i, s in enumerate(speed[::-1]):
        ax.text(s["fps"] + 0.3, i, f"{s['fps']:.1f}", va="center", fontsize=8)
    ax.set_xlabel("처리 속도 (FPS, 모든 칸 특징 계산 + 판정, 단일 스레드)")
    ax.set_title("처리 속도(이전 측정: 동결 D 2026-12-01, 해상도별: 최종 동결, 같은 PC)")
    fig.tight_layout()
    fig.savefig(FIG / "fig6_speed.png", dpi=300)
    plt.close(fig)
    print("figures done")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("select", "freeze", "figures"))
    args = parser.parse_args()
    {"select": select, "freeze": freeze, "figures": figures}[args.stage]()


if __name__ == "__main__":
    main()
