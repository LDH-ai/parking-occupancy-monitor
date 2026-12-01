"""판정 방식 (D): 저장 기준 빈 칸 + 사건 기반 상태 변화.

- 저장 기준: 시점의 평가 시작 화면에서 확실히 빈 실제 주차면(후보)의 특징을 화면 밝기로 정규화해 한 번 저장하고, 평가 중에는 갱신하지 않는다.
  화면 밝기는 캐시에 있는 모든 칸(주차면·R·M)의 밝기 평균으로 대신한다.
- 점수 = (칸 특징 / 그 시각 화면 밝기) / (저장 기준 특징 / 저장 시 화면 밝기). 빈 칸이면 약 1.
- 처음 상태: auto = 시작 점수로 한 번 정한다(>1+k 점유, <1+k·b 빈자리, 사이 보류).
  installer = 각 칸의 첫 라벨(설치자 입력)로 정한다. 불명이면 auto.
- 이후 상태 변화는 사건으로만: 점수가 현재 상태의 기준점(anchor)보다 (1+e)배 이상 오르거나 1/(1+e) 이하로 내려간 채 h초 유지.
  오르면 점유. 내려가면 점수가 점유 경계(1+k) 미만일 때만 빈자리(거짓 빈자리 최우선).
- 보류로 시작한 칸: 절대 기준(빈자리 <1+k·b, 점유 >1+k)이 처음 나오면 그 상태로 확정. 그 전까지 보류.
  누적 기록이 두 덩어리(양봉)로 확인되면 Otsu 경계로 보류를 확정(빈자리→보류 하향은 하지 않음).
- 실시간 배포 메모: 실제 운영에서는 10분마다 기준을 갱신하되, 갱신은 확실히 빈 칸(빈자리로 확정된 저장 기준 칸)에서만 한다.
  이번 평가에서는 갱신하지 않는다.
"""

from dataclasses import dataclass

import numpy as np

from . import online
from .online import FREE, HOLD, OCCUPIED, SCALAR_INDEX


@dataclass(frozen=True)
class StoredParams:
    k: float = 1.0
    b: float = 0.5
    e: float = 1.0      # 사건 크기: (1+e)배 변화
    h: float = 2.0      # 사건 유지 시간(초)
    feature: str = "S"
    initial: str = "auto"   # auto | installer
    anchor_floor: float = 0.0   # 사건 기준점 하한(점수 단위). 0이면 기존 동작. 1.0 = 저장 기준 수준


def brightness(scalars):
    """화면 밝기 대용: 모든 칸 밝기의 평균 (n,)."""
    return scalars[:, :, SCALAR_INDEX["mean"]].mean(axis=1)


def stored_reference(scalars, columns, feature="S"):
    """첫 표본에서 저장 기준 칸들의 (특징 / 화면 밝기) 평균."""
    light = brightness(scalars[:1])[0]
    values = scalars[0, columns, SCALAR_INDEX[feature]]
    return float(np.mean(values) / max(light, 1e-6))


def stored_scores(scalars, eval_index, reference, feature="S"):
    light = brightness(scalars)[:, None]
    values = scalars[:, eval_index, SCALAR_INDEX[feature]]
    return (values / np.maximum(light, 1e-6)) / max(reference, 1e-9)


def run_states(score, times, params, initial=None):
    """칸별 상태 (n, cells). initial: (cells,) 설치자 입력 상태(-1이면 auto)."""
    n, cells = score.shape
    out = np.full((n, cells), HOLD, np.int8)
    absolute = online.primary(score, params.k, params.b)
    summary = online.history(score)
    valid, log_scores, threshold, eta, mass_low, total = summary
    bimodal = (eta >= online.BIMODAL_ETA) & (mass_low >= online.BIMODAL_MASS) & (mass_low <= 1 - online.BIMODAL_MASS) \
        & (total >= 20)
    factor = 1.0 + params.e
    for c in range(cells):
        state = HOLD
        if initial is not None and initial[c] in (FREE, OCCUPIED):
            state = initial[c]
        elif np.isfinite(score[0, c]):
            state = absolute[0, c]
        anchor = score[0, c] if state != HOLD else np.nan
        pending_dir, pending_start = 0, None
        for i in range(n):
            s = score[i, c]
            if not np.isfinite(s):
                out[i, c] = state
                continue
            if state == HOLD:
                if absolute[i, c] != HOLD:
                    state, anchor = absolute[i, c], s
                elif bimodal[i, c] and valid[i, c]:
                    state = OCCUPIED if log_scores[i, c] > threshold[i, c] else FREE
                    anchor = s
                out[i, c] = state
                continue
            base = max(anchor, params.anchor_floor)   # 기준점이 0이면 '0×(1+e) 이상'이 항상 참이 되는 것을 막는다
            direction = 1 if s >= base * factor else (-1 if s <= base / factor else 0)
            if direction == 0:
                pending_dir, pending_start = 0, None
            elif direction != pending_dir:
                pending_dir, pending_start = direction, times[i]
            if pending_dir and times[i] - pending_start + 1e-9 >= params.h:
                if pending_dir > 0:
                    state, anchor = OCCUPIED, s
                elif s < 1 + params.k:
                    state, anchor = FREE, s
                pending_dir, pending_start = 0, None
            out[i, c] = state
    return out


def initial_from_labels(video):
    """설치자 입력: 각 칸의 첫 라벨 상태(-1=없음/불명)."""
    first = np.full(len(video.slot_index), -1)
    earliest = np.full(len(video.slot_index), np.inf)
    for segment in video.segments:
        column = video.column_of[segment.slot]
        t = video.times[segment.frames[0]]
        if t < earliest[column]:
            earliest[column], first[column] = t, segment.truth
    return first


class StoredStream:
    """처리 속도 측정용 프레임 단위 (D) 검출기: 패치 특징 → 저장 기준 대비 점수 → 사건 판정."""

    def __init__(self, cells, reference, params, initial):
        self.cells, self.reference, self.p = cells, reference, params
        self.eval = [i for i, c in enumerate(cells) if c.role != "reference"]
        self.state = np.array(initial, dtype=np.int8)
        self.anchor = np.full(len(self.eval), np.nan)
        self.pending = np.zeros(len(self.eval), int)
        self.since = np.zeros(len(self.eval))
        self.previous = None

    def step(self, frame, t, shift=np.zeros(2), scale=(1.0, 1.0)):
        from .features import frame_features
        rows, grays = frame_features(frame, self.cells, shift, scale, 0.05, self.previous)
        self.previous = grays
        self.observations = rows
        light = np.mean([row["mean"] for row in rows])
        score = np.array([rows[i][self.p.feature] for i in self.eval]) / max(light, 1e-6) / max(self.reference, 1e-9)
        absolute = online.primary(score, self.p.k, self.p.b)
        factor = 1.0 + self.p.e
        for c, s in enumerate(score):
            if self.state[c] == HOLD:
                if absolute[c] != HOLD:
                    self.state[c], self.anchor[c] = absolute[c], s
                continue
            if not np.isfinite(self.anchor[c]):
                self.anchor[c] = s
            base = max(self.anchor[c], self.p.anchor_floor)
            direction = 1 if s >= base * factor else (-1 if s <= base / factor else 0)
            if direction == 0:
                self.pending[c] = 0
            elif direction != self.pending[c]:
                self.pending[c], self.since[c] = direction, t
            if self.pending[c] and t - self.since[c] + 1e-9 >= self.p.h:
                if self.pending[c] > 0:
                    self.state[c], self.anchor[c] = OCCUPIED, s
                elif s < 1 + self.p.k:
                    self.state[c], self.anchor[c] = FREE, s
                self.pending[c] = 0
        return self.state
