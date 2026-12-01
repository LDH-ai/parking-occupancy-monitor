import numpy as np
import pytest

from experiment_v4.geometry import homography, order_quad
from experiment_v4.online import (FREE, HOLD, OCCUPIED, DecisionParams, ReferenceParams, augment, combine, decide,
                                  normalized_scores, primary, reference_track, stabilize, symmetric_adaptive)
from experiment_v4.scoring import build_truth, tally_video


def _stream(n=50, refs=3, value=1.0):
    times = np.arange(n) * 0.2
    scalars = np.zeros((n, refs + 1, 8), np.float32)
    scalars[:, :, :6] = value
    scalars[:, :, 4] = 100.0   # mean brightness
    scalars[:, :, 5] = 10.0
    hsv = np.full((n, refs + 1, 32), 1 / 32, np.float32)
    lbp = np.full((n, refs + 1, 10), 0.1, np.float32)
    return times, scalars, hsv, lbp


def test_reference_excludes_moving_and_outlier_cells_and_freezes():
    times, scalars, hsv, lbp = _stream(refs=4)
    scalars[:, 3, 0] = 10.0                     # R4 P가 이상치
    scalars[10:12, 0, 6] = 0.9                  # R1이 움직임
    track = reference_track(times, scalars, hsv, lbp, [0, 1, 2, 3], ReferenceParams(N=1.0, r=100, m=0.15, w=1.0, z=3.5))
    assert np.allclose(track["P"][5:], 1.0)     # 이상치 R4는 빠진다
    assert track["valid_count"][10] == 2        # 움직인 R1과 이상치 R4 제외
    assert track["valid_count"][14] == 2        # 움직임 뒤 w=1초 동안 계속 제외
    assert track["valid_count"][20] == 3
    scalars[30:, :4, 6] = 0.9                   # 모든 기준 칸이 움직임 → 동결
    frozen = reference_track(times, scalars, hsv, lbp, [0, 1, 2, 3], ReferenceParams(N=1.0, r=100, m=0.15, w=1.0))
    assert frozen["frozen"][35] and np.isclose(frozen["P"][35], frozen["P"][29])


def test_reference_rate_limit():
    times, scalars, hsv, lbp = _stream(n=40)
    scalars[20:, :3, 0] = 2.0                   # 기준 칸 P가 갑자기 두 배
    track = reference_track(times, scalars, hsv, lbp, [0, 1, 2], ReferenceParams(N=0.5, r=6.0, m=1.0, w=0.0))
    # 1분에 6% → 0.2초에 0.02%씩만 움직인다
    assert track["P"][39] < 1.0 + 0.07 * (19 * 0.2) / 60
    fast = reference_track(times, scalars, hsv, lbp, [0, 1, 2], ReferenceParams(N=0.5, r=1e6, m=1.0, w=0.0))
    assert np.isclose(fast["P"][39], 2.0)


def test_scores_and_primary_rule():
    times, scalars, hsv, lbp = _stream(n=5)
    scalars[:, 3, 0] = 2.0                       # 주차면(열 3)의 P가 기준의 두 배
    track = reference_track(times, scalars, hsv, lbp, [0, 1, 2], ReferenceParams(m=1.0))
    scores = normalized_scores(scalars, hsv, lbp, track, [3])
    assert np.allclose(scores[:, 0, 0], 2.0) and np.allclose(scores[:, 0, 1], 1.0)
    assert list(primary(np.array([1.2, 1.4, 1.9]), k=0.6, b=0.5)) == [FREE, HOLD, OCCUPIED]
    assert primary(np.array([np.nan]), 0.6, 0.5)[0] == HOLD


def test_augmentation_is_asymmetric():
    times = np.arange(200) * 0.5
    score = np.where(np.arange(200) % 2 == 0, 0.8, 3.0)[:, None]       # 뚜렷한 양봉 기록
    score[150:] = 1.25                                                 # 주 판정 보류 구간(빈자리 쪽)
    params = DecisionParams(k=0.6, b=0.5, T=10.0)
    state = decide(score, times, params)
    assert state[160, 0] == FREE                                       # 보류 → 기록으로 빈자리 확정
    primary_state = np.full((200, 1), OCCUPIED, np.int8)
    low = np.full((200, 1), 0.5)
    assert np.all(augment(primary_state, low, times, 10.0) == OCCUPIED)   # 점유를 빈자리로 바꾸지 않음
    free_state = np.full((200, 1), FREE, np.int8)
    high = np.where(np.arange(200) % 2 == 0, 0.8, 3.0)[:, None]
    out = augment(free_state, high, times, 10.0)
    assert np.all(out[100:][high[100:, 0] > 2] == HOLD)               # 빈자리 판정이 기록상 높으면 보류로 낮춤
    early = augment(np.full((200, 1), HOLD, np.int8), high, times, 1e9)
    assert np.all(early == HOLD)                                       # 시작 구간 T 동안은 주 판정만


def test_combinations_and_stabilizer():
    a = np.array([[FREE, OCCUPIED, HOLD, FREE]], np.int8)
    b = np.array([[FREE, FREE, OCCUPIED, HOLD]], np.int8)
    c = np.array([[OCCUPIED, FREE, OCCUPIED, HOLD]], np.int8)
    assert list(combine([a, b], "and")[0]) == [FREE, HOLD, HOLD, HOLD]
    assert list(combine([a, b], "or")[0]) == [FREE, HOLD, OCCUPIED, FREE]
    assert list(combine([a, b, c], "vote")[0]) == [FREE, FREE, OCCUPIED, HOLD]
    times = np.arange(6) * 0.2
    state = np.array([[FREE]] * 6, np.int8)
    state[3] = OCCUPIED
    out = stabilize(state, times, 0.4)[:, 0]
    assert list(out) == [HOLD, HOLD, FREE, HOLD, HOLD, HOLD]
    assert stabilize(state, times, 0.2)[5, 0] == FREE


def test_symmetric_adaptive_absorbs_long_parking():
    times = np.arange(600) * 1.0
    score = np.full((600, 1), 3.0)          # 차가 계속 서 있음
    state = symmetric_adaptive(score, times, k=0.6, b=0.5, window=120)
    assert state[5, 0] == FREE              # 자기 기록에 맞춰 적응하면 점유를 빈자리로 흡수


def test_segments_events_and_tally():
    frame_ids = np.arange(0, 100, 10)
    times = frame_ids / 10.0
    labels = {"v": {(int(f), "A1"): ("occupied" if f < 50 else "free") for f in frame_ids}}
    labels["v"][(90, "A1")] = "unknown"
    segments, events = build_truth("v", labels, frame_ids, times, {"A1": 0})
    assert [(s.truth, len(s.frames)) for s in segments] == [(OCCUPIED, 5), (FREE, 4)]
    assert len(events) == 1 and events[0].direction == "exit" and events[0].time == 5.0
    output = np.full((10, 2), OCCUPIED, np.int8)
    output[6:, 0] = FREE          # 출차 1초 뒤 빈자리
    output[:, 1] = FREE           # 측정 칸: 바닥
    tally = tally_video(output, times, segments, events, [1], {"A1": 0})
    metrics = tally.metrics()
    assert metrics["false_vacant_rate"] == 0 and metrics["free_recall"] == 1.0
    assert metrics["event_detection"] == 1.0 and metrics["median_delay_s"] == pytest.approx(1.0)
    assert metrics["floor_false_positive"] == 0.0
    output[:3, 0] = FREE          # 점유 구간 5프레임 중 3프레임이 빈자리 → 구간은 거짓 빈자리
    assert tally_video(output, times, segments, events, [1], {"A1": 0}).metrics()["false_vacant_rate"] == 1.0


def test_quad_order_and_homography_patch():
    quad = np.array([[10, 40], [60, 42], [62, 12], [12, 10]], float)   # 좌하부터 반시계로 찍은 칸
    ordered = order_quad(quad)
    assert ordered[0].tolist() == [12, 10] and ordered[2].tolist() == [60, 42]
    matrix = homography(quad)
    corner = matrix @ np.array([12, 10, 1.0])
    assert np.allclose(corner[:2] / corner[2], [0, 0], atol=1e-6)


def test_augmentation_floor_c_keeps_low_scores_free():
    times = np.arange(200) * 0.5
    history_score = np.where(np.arange(200) % 2 == 0, 0.8, 3.0)[:, None]
    free_state = np.full((200, 1), FREE, np.int8)
    score = history_score.copy()
    score[150:] = 1.3                               # 주 판정은 빈자리, 기록 경계보다 높을 수 있는 점수
    base = augment(free_state, score, times, 10.0)
    floor = augment(free_state, score, times, 10.0, c=1.5)
    assert np.all(floor[150:] == FREE)              # c 미만이면 빈자리를 보류로 낮추지 않음
    assert np.array_equal(augment(free_state, score, times, 10.0, c=0.0), base)


def test_stored_reference_events_and_free_guard():
    from experiment_v4.stored import StoredParams, run_states, stored_reference, stored_scores
    times = np.arange(60) * 0.5
    scalars = np.zeros((60, 2, 8), np.float32)
    scalars[:, :, 4] = 100.0                      # 화면 밝기
    scalars[:, :, 3] = 10.0                       # S: 빈 바닥
    reference = stored_reference(scalars, [1])
    scalars[20:40, 0, 3] = 40.0                   # 0번 칸에 차가 들어왔다 나감
    scalars[:, :, 4] *= 2.0                       # 화면이 밝아져도 비율은 유지
    scalars[:, :, 3] *= 2.0
    score = stored_scores(scalars, [0], reference)
    assert np.isclose(score[0, 0], 1.0) and np.isclose(score[25, 0], 4.0)
    params = StoredParams(k=1.0, b=0.5, e=1.0, h=2.0)
    state = run_states(score, times, params)[:, 0]
    assert state[0] == FREE and state[23] == FREE                    # 2초 유지 전에는 안 바뀜
    assert state[24] == OCCUPIED and state[39] == OCCUPIED           # 사건(4배, 2초 유지) 뒤 점유
    assert state[45] == FREE                                         # 내려가고 점유 경계 미만이면 빈자리
    high = score.copy()
    high[40:, 0] = 1.9                                               # 내려갔지만 점유 경계(2) 근처
    high[:20, 0] = 1.9
    state = run_states(high * np.array([[1.0]]), times, StoredParams(k=0.8, b=0.5, e=0.5, h=2.0))[:, 0]
    assert state[-1] == OCCUPIED                                     # 1.9 ≥ 1+k(1.8)이면 빈자리로 내리지 않음
    installer = run_states(score, times, params, initial=np.array([OCCUPIED]))[:, 0]
    assert installer[0] == OCCUPIED                                  # 설치자 입력이 처음 상태를 정함
