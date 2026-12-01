"""정답 없이 계산되는 온라인 판정(설계 v4 2·4절).

1. 기준값: 기준 칸 R의 특징을 움직임 검사 → 칸 간 MAD 이상치 제거 → 최근 N초 중앙값 → 갱신 속도 상한(r%/분)으로 만든다.
   모든 R이 빠지면 직전 값을 유지하고 동결 시간을 센다.
2. 정규화 점수: P·L·E·S는 기준값 대비 비율, H는 기준 칸 모델과의 통계 거리 / 기준 칸끼리의 거리.
3. 주 판정: 점수 > 1+k 점유, < 1+k·b 빈자리, 사이는 보류.
4. 자기 기록 보강(비대칭): 처음부터의 누적 분포가 뚜렷한 양봉일 때만, 보류→확정, 빈자리→보류만 허용(점유→빈자리 금지).
5. 결합(AND·OR·다수결·점수 평균)과 시간 안정화.
모든 계산은 그 시점까지의 값만 쓴다.
"""

from dataclasses import dataclass

import numpy as np

SCALAR_INDEX = {"P": 0, "L": 1, "E": 2, "S": 3, "mean": 4, "std": 5, "motion": 6, "line_fraction": 7}
FEATURES = ("P", "L", "E", "S", "H")
H_FLOOR = 0.02
# 기준 칸 값이 0에 가까우면(매끈한 바닥의 P·E) 비율이 정의되지 않으므로 특징별 최소 분모를 둔다
REFERENCE_FLOOR = {"P": 0.01, "L": 0.2, "E": 0.005, "S": 0.5}
BIMODAL_ETA = 0.75
BIMODAL_MASS = 0.10
LOG_RANGE = (-2.5, 3.0)
LOG_BINS = 64


@dataclass(frozen=True)
class ReferenceParams:
    N: float = 15.0     # 시간 중앙값 창(초)
    r: float = 5.0      # 1분당 최대 변화(%)
    m: float = 0.15     # 움직임 비율 기준
    w: float = 2.0      # 움직임 뒤 제외 시간(초)
    z: float = 3.5      # MAD 이상치 기준


@dataclass(frozen=True)
class DecisionParams:
    k: float = 0.6
    b: float = 0.5
    T: float = 30.0     # 시작 구간(초): 이 동안은 주 판정만
    augment: bool = True
    c: float = 0.0      # 후속 실험(A): 점수가 c 미만이면 보강이 빈자리를 보류로 낮추지 않음(0이면 원래 규칙)


def bhattacharyya(a, b):
    """히스토그램 거리(0~1). 마지막 축이 빈."""
    bc = np.sum(np.sqrt(np.clip(a, 0, None) * np.clip(b, 0, None)), axis=-1)
    return np.sqrt(np.clip(1 - bc, 0, 1))


def statistic_distance(hsv, lbp, mean, std, ref):
    """칸 통계와 기준 모델의 거리: 색·밝기 분포, 질감, 밝기 평균, 밝기 표준편차의 평균."""
    return (bhattacharyya(hsv, ref["hsv"]) + bhattacharyya(lbp, ref["lbp"])
            + np.abs(mean - ref["mean"]) / 64.0 + np.abs(std - ref["std"]) / 32.0) / 4.0


def _rate_limited(previous, candidate, dt, r):
    if previous is None or not np.isfinite(previous):
        return candidate
    limit = abs(previous) * r / 100.0 * dt / 60.0
    return float(np.clip(candidate, previous - limit, previous + limit))


def reference_track(times, scalars, hsv, lbp, ref_index, params=ReferenceParams()):
    """표본별 기준값. 반환: dict(P,L,E,S,mean,std: (n,), hsv: (n,32), lbp: (n,10), d_ref: (n,), frozen: (n,) bool,
    valid_count: (n,))."""
    n = len(times)
    ref_index = np.asarray(ref_index)
    motion = scalars[:, ref_index, SCALAR_INDEX["motion"]]
    moved = motion > params.m
    last_move = np.full(len(ref_index), -np.inf)
    keys = ("P", "L", "E", "S", "mean", "std")
    pooled = {key: np.full(n, np.nan) for key in keys + ("d",)}
    pooled_hsv = np.full((n, hsv.shape[2]), np.nan)
    pooled_lbp = np.full((n, lbp.shape[2]), np.nan)
    valid_count = np.zeros(n, int)
    for i in range(n):
        last_move[moved[i]] = times[i]
        valid = (~moved[i]) & (times[i] - last_move > params.w)
        if valid.sum() >= 3:
            # 칸 간 이상치: P·L·E·S·mean 중 하나라도 MAD 기준을 넘으면 그 칸을 뺀다
            values = scalars[i, ref_index[valid]][:, [0, 1, 2, 3, 4]]
            median = np.median(values, axis=0)
            mad = np.median(np.abs(values - median), axis=0) * 1.4826
            mad = np.maximum(mad, 0.05 * np.abs(median) + 1e-9)   # 칸 값이 거의 같을 때 MAD=0으로 모두 이상치가 되는 것 방지
            outlier = np.any(np.abs(values - median) > params.z * mad, axis=1)
            keep = np.flatnonzero(valid)[~outlier]
            valid = np.zeros_like(valid)
            valid[keep] = True
        count = int(valid.sum())
        valid_count[i] = count
        if not count:
            continue
        cells = ref_index[valid]
        for key in keys:
            pooled[key][i] = float(np.mean(scalars[i, cells, SCALAR_INDEX[key]]))
        pooled_hsv[i] = hsv[i, cells].astype(float).mean(0)
        pooled_lbp[i] = lbp[i, cells].astype(float).mean(0)
        if count >= 2:   # 기준 칸끼리의 거리(한 칸 vs 나머지 평균)
            distances = []
            for j in cells:
                others = cells[cells != j]
                model = {"hsv": hsv[i, others].astype(float).mean(0), "lbp": lbp[i, others].astype(float).mean(0),
                         "mean": scalars[i, others, 4].mean(), "std": scalars[i, others, 5].mean()}
                distances.append(statistic_distance(hsv[i, j].astype(float), lbp[i, j].astype(float),
                                                    scalars[i, j, 4], scalars[i, j, 5], model))
            pooled["d"][i] = float(np.median(distances))
    track = {key: np.full(n, np.nan) for key in keys + ("d_ref",)}
    track["hsv"] = np.full_like(pooled_hsv, np.nan)
    track["lbp"] = np.full_like(pooled_lbp, np.nan)
    frozen = np.zeros(n, bool)
    previous = {key: None for key in track}
    start = 0
    for i in range(n):
        while times[i] - times[start] > params.N:
            start += 1
        window = slice(start, i + 1)
        dt = times[i] - times[i - 1] if i else 0.0
        available = np.isfinite(pooled["P"][window])
        if not available.any():
            frozen[i] = True
            for key in track:
                track[key][i] = previous[key] if previous[key] is not None else np.nan
            continue
        for key in keys:
            candidate = float(np.nanmedian(pooled[key][window]))
            value = _rate_limited(previous[key], candidate, dt, params.r)
            track[key][i] = value
            previous[key] = value
        d_values = pooled["d"][window]
        if np.isfinite(d_values).any():
            value = _rate_limited(previous["d_ref"], float(np.nanmedian(d_values)), dt, params.r)
        else:
            value = previous["d_ref"] if previous["d_ref"] is not None else np.nan
        track["d_ref"][i] = value
        previous["d_ref"] = value
        track["hsv"][i] = np.nanmean(pooled_hsv[window], axis=0)
        track["lbp"][i] = np.nanmean(pooled_lbp[window], axis=0)
        previous["hsv"], previous["lbp"] = track["hsv"][i], track["lbp"][i]
    track["frozen"] = frozen
    track["valid_count"] = valid_count
    return track


def normalized_scores(scalars, hsv, lbp, track, cell_index):
    """칸별 정규화 점수 (n, cells, 5). 기준값이 아직 없으면 nan."""
    cell_index = np.asarray(cell_index)
    out = np.full((len(track["P"]), len(cell_index), len(FEATURES)), np.nan)
    for f, key in enumerate(("P", "L", "E", "S")):
        reference = np.maximum(track[key][:, None], REFERENCE_FLOOR[key])
        out[:, :, f] = scalars[:, cell_index, SCALAR_INDEX[key]] / reference
    model = {"hsv": track["hsv"][:, None, :], "lbp": track["lbp"][:, None, :],
             "mean": track["mean"][:, None], "std": track["std"][:, None]}
    distance = statistic_distance(hsv[:, cell_index].astype(float), lbp[:, cell_index].astype(float),
                                  scalars[:, cell_index, 4], scalars[:, cell_index, 5], model)
    out[:, :, 4] = distance / np.maximum(track["d_ref"][:, None], H_FLOOR)
    return out


FREE, OCCUPIED, HOLD = 0, 1, 2


def primary(score, k, b):
    state = np.full(score.shape, HOLD, np.int8)
    state[score > 1 + k] = OCCUPIED
    state[score < 1 + k * b] = FREE
    state[~np.isfinite(score)] = HOLD
    return state


def otsu_cumulative(log_scores, valid):
    """누적 히스토그램의 Otsu 경계와 양봉 지표. 입력 (n, cells), 출력 (threshold, eta, mass_low) 각 (n, cells)."""
    low, high = LOG_RANGE
    bins = np.clip(((log_scores - low) / (high - low) * LOG_BINS).astype(int), 0, LOG_BINS - 1)
    onehot = np.zeros(log_scores.shape + (LOG_BINS,), np.float32)
    np.put_along_axis(onehot, bins[..., None], valid[..., None].astype(np.float32), axis=-1)
    hist = np.cumsum(onehot, axis=0)                       # (n, cells, bins): 처음부터의 누적
    total = hist.sum(-1, keepdims=True)
    p = hist / np.maximum(total, 1)
    centers = low + (np.arange(LOG_BINS) + 0.5) * (high - low) / LOG_BINS
    omega = np.cumsum(p, -1)
    mu = np.cumsum(p * centers, -1)
    mu_t = mu[..., -1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mu_t * omega - mu) ** 2 / (omega * (1 - omega))
    between = np.nan_to_num(between, nan=0.0, posinf=0.0)
    best = between.argmax(-1)
    variance = (p * (centers - mu_t) ** 2).sum(-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        eta = np.take_along_axis(between, best[..., None], -1)[..., 0] / variance
    mass_low = np.take_along_axis(omega, best[..., None], -1)[..., 0]
    threshold = centers[best] + (high - low) / LOG_BINS / 2
    eta = np.nan_to_num(eta, nan=0.0)
    return threshold, eta, mass_low, total[..., 0]


def history(score):
    """자기 기록 보강에 쓰는 누적 분포 요약(점수가 같으면 다시 계산하지 않도록 분리)."""
    valid = np.isfinite(score) & (score > 0)
    log_scores = np.log(np.where(valid, score, 1.0))
    return (valid, log_scores) + otsu_cumulative(log_scores, valid)


def augment(state, score, times, T, summary=None, c=0.0):
    """자기 기록 보강. 보류→확정, 빈자리→보류만. 점유는 바꾸지 않는다."""
    valid, log_scores, threshold, eta, mass_low, total = summary if summary is not None else history(score)
    bimodal = (eta >= BIMODAL_ETA) & (mass_low >= BIMODAL_MASS) & (mass_low <= 1 - BIMODAL_MASS) & (total >= 20)
    active = bimodal & (times[:, None] >= T) & valid
    out = state.copy()
    above = log_scores > threshold
    hold = state == HOLD
    out[active & hold & above] = OCCUPIED
    out[active & hold & ~above] = FREE
    downgrade = active & (state == FREE) & above
    if c:
        downgrade &= ~(score < c)
    out[downgrade] = HOLD
    return out


def decide(score, times, params, summary=None):
    state = primary(score, params.k, params.b)
    if params.augment:
        state = augment(state, score, times, params.T, summary, params.c)
    return state


def combine(states, mode):
    """states: list of (n, cells) 상태 배열. AND·OR·다수결."""
    stack = np.stack(states)
    if mode == "and":
        same = np.all(stack == stack[0], axis=0)
        return np.where(same & (stack[0] != HOLD), stack[0], HOLD).astype(np.int8)
    if mode == "or":
        free = np.any(stack == FREE, axis=0)
        occupied = np.any(stack == OCCUPIED, axis=0)
        out = np.full(stack.shape[1:], HOLD, np.int8)
        out[free & ~occupied] = FREE
        out[occupied & ~free] = OCCUPIED
        return out
    if mode == "vote":
        free = (stack == FREE).sum(0)
        occupied = (stack == OCCUPIED).sum(0)
        need = len(states) // 2 + 1
        out = np.full(stack.shape[1:], HOLD, np.int8)
        out[free >= need] = FREE
        out[occupied >= need] = OCCUPIED
        return out
    raise ValueError(mode)


def stabilize(state, times, duration):
    """같은 확정 후보가 duration초 이어져야 확정. 후보가 바뀌면 보류부터 다시."""
    if not duration:
        return state
    out = np.full(state.shape, HOLD, np.int8)
    start = np.zeros(state.shape[1])
    previous = np.full(state.shape[1], -1)
    for i in range(state.shape[0]):
        changed = state[i] != previous
        start[changed] = times[i]
        previous = state[i]
        ready = (state[i] != HOLD) & (times[i] - start + 1e-9 >= duration)
        out[i] = np.where(ready, state[i], HOLD)
    return out


def symmetric_adaptive(score, times, k, b, window=120.0):
    """대조군: 칸 자신의 최근 window초 중앙값으로 나눈 점수로 양방향 판정(제한 없는 대칭 적응)."""
    adaptive = np.full(score.shape, np.nan)
    start = 0
    for i in range(len(times)):
        while times[i] - times[start] > window:
            start += 1
        with np.errstate(all="ignore"):
            baseline = np.nanmedian(score[start:i + 1], axis=0)
            adaptive[i] = score[i] / baseline
    return primary(adaptive, k, b)


COMBINATIONS = (
    [(name, (name,), "single") for name in FEATURES]
    + [(f"P+{x}:{mode}", ("P", x), mode) for x in ("L", "E", "S", "H") for mode in ("and", "or", "mean")]
    + [(f"P+{a}+{b}:vote", ("P", a, b), "vote") for a, b in (("L", "E"), ("L", "H"), ("E", "H"), ("S", "H"))]
)


def combination_state(scores, times, features, mode, params):
    """scores: (n, cells, 5). 결합 출력 (n, cells)."""
    index = [FEATURES.index(f) for f in features]
    if mode == "single":
        return decide(scores[:, :, index[0]], times, params)
    if mode == "mean":
        return decide(np.nanmean(scores[:, :, index], axis=2), times, params)
    return combine([decide(scores[:, :, i], times, params) for i in index], mode)
