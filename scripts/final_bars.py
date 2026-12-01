"""포스터용 지표별 막대그래프(빈자리 양성): 재현율·정밀도·F1·거짓 빈자리율·보류율·입출차 검출률·처리 속도.

  python scripts/final_bars.py

- 값: 시점 제외 검증(LOVO). 각 시점은 그 시점을 빼고 고른 전역 변수로 판정하고, 5개 시점의 칸·상태 구간을 모두 합산한다(시점 평균 아님).
- 빈자리 양성: TP = 실제 빈 구간을 빈자리로 출력, FP = 실제 점유 구간을 빈자리로 출력, FN = 실제 빈 구간을 점유·보류로 출력.
  구간 출력은 구간 안 표본의 다수 상태(동률이면 보류 > 점유 > 빈자리).
  재현율 = TP/(TP+FN), 정밀도 = TP/(TP+FP), F1 = 2TP/(2TP+FP+FN), 거짓 빈자리율 = FP/실제 점유 구간 수,
  보류율 = 보류 표본/전체 표본, 입출차 검출률 = 10초 안에 새 상태를 낸 사건/전체 사건.
- 95% 구간: 시점별로 층을 나눈 구간(사건) 단위 부트스트랩 1000회의 2.5·97.5 백분위.
- 후보: D 방식 주 결과판(저장 기준 최소 분모 + 사건 기준점 하한 1.0)의 S(최종)·L·L+S 평균·L+E+S 다수결·P+S 평균·P+H 평균·
  제안서 P+L AND, 그리고 v4 통로 기준 S(같은 칸 집합).
- 출력: docs/project/final_selection/bars/<지표>.png(300dpi)·<지표>.csv, bars_summary.csv
"""

import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

import followup_all_combos as f  # noqa: E402
from experiment_v4 import online  # noqa: E402
from experiment_v4.evaluate import TUNING_VIEWS, load_videos  # noqa: E402
from experiment_v4.online import FEATURES, FREE, HOLD, OCCUPIED, DecisionParams, ReferenceParams  # noqa: E402
from experiment_v4.scoring import event_result, segment_outcome  # noqa: E402
from experiment_v4.stored import StoredParams, initial_from_labels, run_states  # noqa: E402
from followup_stored_ref import CANDIDATES, exclude_stored  # noqa: E402

RUN = ROOT / "results/runs/experiment-v4-2026-11-30/followup_stored_ref"
OUT = ROOT / "docs/project/final_selection/bars"
FINAL = "S"
CANDS = [("S", "S (최종)"), ("L", "L"), ("L+S:mean", "L+S 평균"), ("L+E+S:vote", "L+E+S 다수결"),
         ("P+S:mean", "P+S 평균"), ("P+H:mean", "P+H 평균"), ("P+L:and", "P+L AND (제안서)"), ("v4_S", "v4 S (통로 기준)")]
REPS = 1000


def lovo_configs(name):
    if name == "v4_S":
        rows = [r for r in csv.DictReader((RUN / "lovo.csv").open(encoding="utf-8")) if r["variant"] == "current_S"]
    else:
        rows = [r for r in csv.DictReader((RUN / "all_combos_floor_anchor" / "lovo.csv").open(encoding="utf-8"))
                if r["variant"] == name]
    return {r["held_out_view"]: r["config"] for r in rows}


def d_output(video, first, columns, combo, key):
    k, b, e, h = (float(part[1:]) for part in key.split("|"))
    params = StoredParams(k, b, e, h, "S", "installer", 1.0)
    scores = f.feature_scores(video, first, columns, True)
    initial = np.concatenate([initial_from_labels(video), np.full(len(video.probe_index), -1)])
    index = [FEATURES.index(x) for x in combo[1]]
    if combo[2] == "mean":
        return run_states(np.nanmean(scores[:, :, index], axis=2), video.times, params, initial)
    parts = [run_states(scores[:, :, i], video.times, params, initial) for i in index]
    return parts[0] if combo[2] == "single" else online.combine(parts, combo[2])


def v4_output(video, key):
    _, d, r = key.split("|")
    decision = eval(d, {"DecisionParams": DecisionParams})      # lovo.csv에 저장된 데이터클래스 표현
    reference = eval(r, {"ReferenceParams": ReferenceParams})
    return video.output(("S", ("S",), "single"), decision, reference)


def records(name, videos, candidates, combos):
    configs = lovo_configs(name)
    segs, events = [], []
    for view, vs in videos.items():
        first = sorted(vs, key=lambda v: v.video_id)[0]
        columns = [first.slot_index[first.column_of[s]] for s in candidates[view]["slots"]]
        for video in vs:
            out = v4_output(video, configs[view]) if name == "v4_S" else d_output(video, first, columns, combos[name],
                                                                                configs[view])
            for segment in video.segments:
                if segment.slot in video.low_slots:
                    continue
                outcome, counts = segment_outcome(out[:, video.column_of[segment.slot]], segment)
                segs.append((view, int(segment.truth), int(outcome), counts[HOLD], len(segment.frames)))
            for event in video.events:
                if event.slot in video.low_slots:
                    continue
                delay = event_result(out, video.times, event)
                events.append((view, delay is not None, delay))
    return segs, events, configs


def metrics(segs, events):
    s = np.array([(t, o, h, n) for _, t, o, h, n in segs], float)
    truth, outcome, held, n = s.T
    tp = np.sum((truth == FREE) & (outcome == FREE))
    fp = np.sum((truth == OCCUPIED) & (outcome == FREE))
    fn = np.sum((truth == FREE) & (outcome != FREE))
    occ = np.sum(truth == OCCUPIED)
    det = np.array([d for _, d, _ in events], float)
    nan = float("nan")
    return {"recall": tp / (tp + fn) if tp + fn else nan, "precision": tp / (tp + fp) if tp + fp else nan,
            "f1": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else nan, "false_vacant": fp / occ if occ else nan,
            "hold": held.sum() / n.sum(), "event_detection": det.mean() if len(det) else nan,
            "tp": int(tp), "fp": int(fp), "fn": int(fn), "occupied_segments": int(occ),
            "free_segments": int(np.sum(truth == FREE)), "events": len(det), "detected": int(det.sum())}


def bootstrap(segs, events, seed=0):
    rng = np.random.default_rng(seed)
    by_view = {}
    for s in segs:
        by_view.setdefault(s[0], [[], []])[0].append(s)
    for e in events:
        by_view.setdefault(e[0], [[], []])[1].append(e)
    samples = []
    for _ in range(REPS):
        bs, be = [], []
        for view, (vs, ve) in by_view.items():   # 시점별 층화
            bs += [vs[i] for i in rng.integers(0, len(vs), len(vs))] if vs else []
            be += [ve[i] for i in rng.integers(0, len(ve), len(ve))] if ve else []
        samples.append(metrics(bs, be))
    keys = ("recall", "precision", "f1", "false_vacant", "hold", "event_detection")
    return {k: (float(np.nanpercentile([m[k] for m in samples], 2.5)), float(np.nanpercentile([m[k] for m in samples], 97.5)))
            for k in keys}


METRICS = [
    ("recall", "빈자리 재현율", "높을수록 좋음", "실제 빈 구간 중 빈자리로 안내한 비율 = TP/(TP+FN)"),
    ("precision", "빈자리 정밀도", "높을수록 좋음", "빈자리로 안내한 구간 중 실제 빈자리 비율 = TP/(TP+FP)"),
    ("f1", "빈자리 F1", "높을수록 좋음", "F1 = 2TP/(2TP+FP+FN)"),
    ("false_vacant", "거짓 빈자리율", "낮을수록 좋음 ↓", "실제 점유 구간 중 빈자리로 안내한 비율 = FP/점유 구간 수"),
    ("hold", "보류율", "낮을수록 좋음 ↓", "판정 보류로 출력한 표본 비율(표본 단위)"),
    ("event_detection", "입출차 검출률", "높을수록 좋음", "입출차 사건 후 10초 안에 새 상태를 낸 비율"),
]
COMMON = ("빈자리=양성. 구간 출력은 구간 안 표본의 다수 상태. 값은 시점 제외 검증(5개 시점) 구간 전체 합산, "
          "오차막대는 시점별 층화 부트스트랩 95% 구간. D 방식 후보는 최소 분모 + 사건 기준점 하한 1.0.")


def setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    matplotlib.rcParams.update({"font.family": "Malgun Gothic", "axes.unicode_minus": False, "font.size": 14,
                                "axes.spines.top": False, "axes.spines.right": False})
    return plt


def bar(plt, rows, key, title, better, definition, path, percent=True):
    labels = [r["label"] for r in rows]
    values = np.array([r[key] for r in rows], float)
    low = np.array([r[f"{key}_ci_low"] for r in rows], float)
    high = np.array([r[f"{key}_ci_high"] for r in rows], float)
    scale = 100 if percent else 1
    colors = ["#b23a3a" if r["config"] == FINAL else ("#8a9490" if r["config"] == "v4_S" else "#c3c9c6") for r in rows]
    fig, ax = plt.subplots(figsize=(11, 6.2))
    x = np.arange(len(rows))
    err = np.vstack([np.clip(values - low, 0, None), np.clip(high - values, 0, None)]) * scale
    bars = ax.bar(x, values * scale, color=colors, yerr=err, capsize=5, ecolor="#333", width=0.68)
    top = np.nanmax(np.concatenate([values, high])) * scale
    ylim = max(top * 1.15, 5 if percent else 0.1)
    for i, (bar_, v) in enumerate(zip(bars, values)):
        text = "N/A" if np.isnan(v) else (f"{v * scale:.1f}%" if percent else f"{v:.2f}")
        y = 0 if np.isnan(v) else v * scale
        ax.text(bar_.get_x() + bar_.get_width() / 2, y + ylim * 0.012, text, ha="center", va="bottom", fontsize=14,
                fontweight="bold" if rows[i]["config"] == FINAL else None,
                color="#b23a3a" if rows[i]["config"] == FINAL else "#222",
                bbox=dict(boxstyle="round,pad=0.15", fc="white", ec="none", alpha=0.85), zorder=6)
    if rows[-1]["config"] == "v4_S":
        bars[-1].set_hatch("//")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=12.5, rotation=20, ha="right")
    ax.set_ylim(0, ylim)
    ax.set_ylabel(f"{title} ({'%' if percent else '값'})")
    ax.set_title(f"{title} · {better}", fontsize=18, fontweight="bold", pad=14)
    fig.text(0.01, 0.01, f"정의: {definition}\n{COMMON}", fontsize=10.5, color="#444", va="bottom", wrap=True)
    fig.tight_layout(rect=(0, 0.1, 1, 1))
    fig.savefig(path, dpi=300)
    plt.close(fig)


def write(path, rows):
    fields = list(rows[0])
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: (round(v, 5) if isinstance(v, float) else v) for k, v in row.items()})


def main():
    import proposal_items as p
    OUT.mkdir(parents=True, exist_ok=True)
    candidates = json.loads(CANDIDATES.read_text(encoding="utf-8"))
    videos = load_videos(ROOT / "results/runs/experiment-v4-2026-11-30/cache", TUNING_VIEWS)
    exclude_stored(videos, candidates)
    combos = p.all_combos()
    rows = []
    for name, label in CANDS:
        segs, events, configs = records(name, videos, candidates, combos)
        m = metrics(segs, events)
        ci = bootstrap(segs, events)
        row = {"config": name, "label": label,
               "version": "v4 통로 기준(온라인 갱신)" if name == "v4_S" else "D 저장 기준(최소 분모 + 기준점 하한 1.0)",
               "aggregation": "LOVO 5시점 구간 합산", **{k: m[k] for k in ("tp", "fp", "fn", "occupied_segments",
                                                                         "free_segments", "events", "detected")}}
        for key, *_ in METRICS:
            row[key], row[f"{key}_ci_low"], row[f"{key}_ci_high"] = m[key], ci[key][0], ci[key][1]
        row["lovo_configs"] = json.dumps(configs, ensure_ascii=False)
        rows.append(row)
        print(name, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in row.items() if k != "lovo_configs"}, flush=True)
    write(OUT / "bars_summary.csv", rows)
    plt = setup()
    for key, title, better, definition in METRICS:
        sub = [{k: r[k] for k in ("config", "label", "version", "aggregation", key, f"{key}_ci_low", f"{key}_ci_high",
                                  "tp", "fp", "fn", "occupied_segments", "free_segments", "events", "detected")} for r in rows]
        write(OUT / f"{key}.csv", sub)
        bar(plt, rows, key, title, better, definition, OUT / f"{key}.png")
    # 처리 속도(최종 S, 해상도별)
    speed = []
    for r in csv.DictReader((RUN / "degradation" / "speed_resolution.csv").open(encoding="utf-8-sig")):
        speed.append({"label": {"none": "원본", "res75": "75%", "res50": "50%"}[r["level"]] + f"\n{r['size']}",
                      "size": r["size"], "fps": float(r["fps"]), "loop_median_ms": float(r["loop_median_ms"]),
                      "frames": int(r["frames"]), "source": "speed_resolution.csv(최종 동결 S, UFPA 3/20 22칸)"})
    for r in csv.DictReader((RUN / "speed_D.csv").open(encoding="utf-8")):
        if r["view"] == "ufpa_2020_0320" and r["resolution"] == "720p":
            speed.append({"label": f"720p\n{r['size']}", "size": r["size"], "fps": float(r["fps"]),
                          "loop_median_ms": float(r["loop_median_ms"]), "frames": int(r["frames"]),
                          "source": "speed_D.csv(이전 측정, 같은 PC)"})
    write(OUT / "speed.csv", [{k: v.replace("\n", " ") if isinstance(v, str) else v for k, v in s.items()} for s in speed])
    fig, ax = plt.subplots(figsize=(9, 5.6))
    bars = ax.bar(range(len(speed)), [s["fps"] for s in speed], color="#b23a3a", width=0.6)
    for b_, s in zip(bars, speed):
        ax.text(b_.get_x() + b_.get_width() / 2, s["fps"] + 0.4, f"{s['fps']:.1f}", ha="center", fontsize=15, fontweight="bold")
    ax.axhline(15, color="#333", ls="--", lw=1.2)
    ax.text(len(speed) - 0.5, 15.4, "목표 15 FPS", ha="right", fontsize=12)
    ax.set_xticks(range(len(speed)))
    ax.set_xticklabels([s["label"] for s in speed], fontsize=12.5)
    ax.set_ylabel("FPS")
    ax.set_ylim(0, max(s["fps"] for s in speed) * 1.2)
    ax.set_title("처리 속도 · 높을수록 좋음 (UFPA 22칸, CPU 단일 스레드)", fontsize=17, fontweight="bold", pad=14)
    fig.text(0.01, 0.01, "정의: 30프레임 워밍업 뒤 90초 구간의 처리 프레임 수 / 실제 처리 시간(읽기·특징·판정 포함). "
                         "결합을 바꿔도 특징 계산 시간이 대부분이라 거의 같다.", fontsize=10.5, color="#444")
    fig.tight_layout(rect=(0, 0.1, 1, 1))
    fig.savefig(OUT / "speed.png", dpi=300)
    plt.close(fig)
    print("done")


if __name__ == "__main__":
    main()
