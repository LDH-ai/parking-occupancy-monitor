"""캐시에서 온라인 판정을 재현하고 시점 제외·날짜 교차 검증으로 결합 순위를 낸다."""

from dataclasses import asdict, replace
from itertools import product
import json
from pathlib import Path

import numpy as np

from . import online
from .online import COMBINATIONS, FEATURES, DecisionParams, ReferenceParams
from .scoring import Tally, bootstrap_max_fvr, build_truth, load_labels, tally_video

TUNING_VIEWS = ("shared_carpark", "olgarose_lot_1", "olgarose_lot_2", "ufpa_2020_0319", "ufpa_2020_0320")
# k·b 범위: 캐시의 점수 분포(빈자리 약 1~3배, 점유 약 3~30배)를 보고 정했다. 처음 범위(0.3~1.0)로는 모든 결합이 빈자리를 놓쳤다.
K_GRID, B_GRID, T_GRID = (1.0, 2.0, 4.0), (0.25, 0.5, 0.75), (10.0, 30.0, 60.0)
REF_GRID = {"N": (5.0, 15.0, 30.0), "r": (1.0, 5.0, 20.0), "m": (0.05, 0.15, 0.3), "w": (1.0, 2.0, 5.0),
            "z": (2.5, 3.5, 5.0)}


class Video:
    def __init__(self, path, view_id, labels):
        data = np.load(path, allow_pickle=False)
        self.video_id = Path(path).stem
        self.view_id = view_id
        self.times = data["times"]
        self.frame_ids = data["frame_ids"]
        self.scalars = data["scalars"]
        self.hsv = data["hsv"]
        self.lbp = data["lbp"]
        self.cell_ids = [str(c) for c in data["cell_ids"]]
        self.roles = [str(r) for r in data["roles"]]
        self.low = data["low"].astype(bool)
        self.ref_index = [i for i, r in enumerate(self.roles) if r == "reference"]
        self.slot_index = [i for i, r in enumerate(self.roles) if r == "slot"]
        self.probe_index = [i for i, r in enumerate(self.roles) if r == "probe"]
        self.eval_index = self.slot_index + self.probe_index          # 판정 대상 열
        self.column_of = {self.cell_ids[i]: k for k, i in enumerate(self.slot_index)}
        self.probe_columns = list(range(len(self.slot_index), len(self.eval_index)))
        self.low_slots = {self.cell_ids[i] for i in self.slot_index if self.low[i]}
        self.segments, self.events = build_truth(self.video_id, labels, self.frame_ids, self.times, self.column_of)
        self._scores = {}
        self._summaries = {}

    def scores(self, ref_params):
        if ref_params not in self._scores:
            track = online.reference_track(self.times, self.scalars, self.hsv, self.lbp, self.ref_index, ref_params)
            self._scores[ref_params] = (online.normalized_scores(self.scalars, self.hsv, self.lbp, track,
                                                                 self.eval_index), track)
        return self._scores[ref_params]

    def summary(self, ref_params, key, score):
        cache_key = (ref_params, key)
        if cache_key not in self._summaries:
            self._summaries[cache_key] = online.history(score)
        return self._summaries[cache_key]

    def output(self, combo, dparams, ref_params, stabilization=0.0):
        name, features, mode = combo
        scores, _ = self.scores(ref_params)
        index = [FEATURES.index(f) for f in features]
        if mode == "mean":
            score = np.nanmean(scores[:, :, index], axis=2)
            state = online.decide(score, self.times, dparams, self.summary(ref_params, ("mean", features), score))
        else:
            states = []
            for i in index:
                score = scores[:, :, i]
                states.append(online.decide(score, self.times, dparams,
                                            self.summary(ref_params, ("single", i), score)))
            state = states[0] if mode == "single" else online.combine(states, mode)
        return online.stabilize(state, self.times, stabilization)

    def tally(self, output, group="main"):
        if group == "main":
            keep = lambda slot: slot not in self.low_slots      # noqa: E731
        elif group == "low":
            keep = lambda slot: slot in self.low_slots          # noqa: E731
        else:
            keep = None
        probes = self.probe_columns if group != "low" else []
        return tally_video(output, self.times, self.segments, self.events, probes, self.column_of, keep)


def load_videos(cache_dir, views=None):
    meta = json.loads((Path(cache_dir) / "cache_meta.json").read_text(encoding="utf-8"))
    labels = load_labels()
    videos = {}
    for view_id, info in meta["views"].items():
        if views and view_id not in views:
            continue
        videos[view_id] = [Video(Path(cache_dir) / f"{video_id}.npz", view_id, labels) for video_id in info["videos"]]
    return videos


def view_tally(videos, combo, dparams, ref_params, stabilization=0.0, group="main"):
    total = Tally()
    for video in videos:
        total.add(video.tally(video.output(combo, dparams, ref_params, stabilization), group))
    return total


def summarize(metrics_list):
    """시점별 지표 → 자격 부족분과 시점별 최악값."""
    shortfall = 0.0
    worst = {"fvr": 0.0, "focc": 0.0, "floor": 0.0, "hold": 0.0}
    for m in metrics_list:
        if m["free_recall"] is not None:
            shortfall += max(0.0, 0.80 - m["free_recall"])
        if m["hold_rate"] is not None:
            shortfall += max(0.0, m["hold_rate"] - 0.10)
        for key, name in (("fvr", "false_vacant_rate"), ("focc", "false_occupied_rate"),
                          ("floor", "floor_false_positive"), ("hold", "hold_rate")):
            if m[name] is not None:
                worst[key] = max(worst[key], m[name])
    return round(shortfall, 6), worst


def selection_key(metrics_list):
    """순위 키(작을수록 좋음). 설계 6절: 자격(재현율≥0.80, 보류율≤10%) → 최대 거짓 빈자리율 → 거짓 점유·바닥 오탐·보류.
    자격을 갖춘 구성이 없을 때(절충): 거짓 빈자리율 최우선 원칙에 따라 최대 거짓 빈자리율 5% 이하인 구성 중 자격 부족분이 작은 쪽,
    그것도 없으면 최대 거짓 빈자리율이 작은 쪽."""
    shortfall, worst = summarize(metrics_list)
    tail = (worst["focc"], worst["floor"], worst["hold"])
    if shortfall == 0:
        return (0, worst["fvr"], 0.0) + tail
    if worst["fvr"] <= 0.05:
        return (1, shortfall, worst["fvr"]) + tail
    return (2, worst["fvr"], shortfall) + tail


def decision_grid():
    return [DecisionParams(k, b, T) for k, b, T in product(K_GRID, B_GRID, T_GRID)]


def reference_grid():
    keys = list(REF_GRID)
    return [ReferenceParams(**dict(zip(keys, values))) for values in product(*REF_GRID.values())]


def grid_metrics(videos, combos, dgrid, rgrid, stabilization=0.0, progress=None):
    """{(combo, dparams, rparams, stab): {view: metrics}} 와 tally."""
    table = {}
    tallies = {}
    for c_index, combo in enumerate(combos):
        for rparams in rgrid:
            for dparams in dgrid:
                key = (combo[0], dparams, rparams, stabilization)
                table[key] = {}
                for view_id, view_videos in videos.items():
                    tally = view_tally(view_videos, combo, dparams, rparams, stabilization)
                    tallies[(key, view_id)] = tally
                    table[key][view_id] = tally.metrics()
        if progress:
            progress(c_index + 1, len(combos))
    return table, tallies


def choose(table, combo_name, train_views, stabilization=0.0):
    candidates = [key for key in table if key[0] == combo_name and key[3] == stabilization]
    return min(candidates, key=lambda key: (selection_key([table[key][v] for v in train_views]), str(key)))


def leave_one_view_out(table, combo_name, views=TUNING_VIEWS, stabilization=0.0):
    """시점마다 나머지 시점으로 고른 설정을 그 시점에 적용한 결과."""
    held = {}
    for view in views:
        key = choose(table, combo_name, [v for v in views if v != view], stabilization)
        held[view] = (key, table[key][view])
    return held


def date_cross(table, combo_name, stabilization=0.0):
    out = {}
    for train, test in (("ufpa_2020_0319", "ufpa_2020_0320"), ("ufpa_2020_0320", "ufpa_2020_0319")):
        key = choose(table, combo_name, [train], stabilization)
        out[f"{train}->{test}"] = (key, table[key][test])
    return out


def params_dict(key):
    combo, dparams, rparams, stab = key
    return {"combo": combo, **{f"decision_{k}": v for k, v in asdict(dparams).items()},
            **{f"reference_{k}": v for k, v in asdict(rparams).items()}, "stabilization_s": stab}
