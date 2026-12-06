from time import time

from dashboard.paper import render_paper, render_sidebar, render_video_overlay


def test_empty_dashboard_displays_unverified_placeholders():
    overview = render_paper(None, "overview")
    sidebar = render_sidebar(None, "overview")

    assert '<div class="headline"><span class="waiting" style="">-</span></div>' in overview
    assert 'class="free-count"' not in overview
    assert '<li>' not in overview
    assert 'role="listitem"' not in overview
    assert '<p class="empty">-</p>' in overview
    assert '<p class="empty">-</p>' in render_paper(None, "events")
    assert '<dt>카메라</dt><dd>-</dd>' in sidebar
    assert '<dt>분석</dt><dd>-</dd>' in sidebar
    assert '<dt>마지막 갱신</dt><dd>-</dd>' in sidebar
    assert '<span class="resolution">ROI -</span>' in render_paper(None, "video")
    assert "ROI -" in render_paper(None, "video", video_configured=True)


def test_dashboard_displays_counts_only_from_current_confirmed_states():
    now = time()
    snapshot = {
        "observed": now,
        "events": [],
        "slots": {
            "A01": {"zone": "A", "state": "free", "score": .91},
            "A02": {"zone": "A", "state": "unknown", "score": 1.7},
        },
    }

    overview = render_paper(None, "overview", status=snapshot)
    assert 'aria-label="1"' in overview and 'class="digit" style="--to:1"' in overview
    assert 'aria-label="A02 -"' in overview
    assert "오늘 기록된 상태 변화가 없습니다." in overview
    unavailable = {**snapshot, "slots": {"A02": snapshot["slots"]["A02"]}}
    assert '<div class="headline"><span class="waiting" style="">-</span></div>' in render_paper(None, "overview", status=unavailable)
    stale = {**snapshot, "observed": now - 30}
    assert '<div class="headline"><span class="waiting" style="">-</span></div>' in render_paper(None, "overview", status=stale)
    assert '점수 -' in render_paper(None, "zones", status=stale)
    assert '<p class="empty">-</p>' in render_paper(None, "events", status=stale)


def test_video_overlay_uses_saved_roi_coordinates_and_escapes_labels():
    roi = {"reference_size": [1280, 720], "slots": [
        {"slot_id": "A<1", "vertices": [[120, 200], [410, 200], [470, 420], [80, 420]]},
    ]}
    html = render_video_overlay("https://vdo.ninja/?view=demo&noaudio=", roi)

    assert 'viewBox="0 0 1280 720"' in html
    assert 'points="120,200 410,200 470,420 80,420"' in html
    assert '<text x="270" y="310">A&lt;1</text>' in html
    assert 'data-source="https://vdo.ninja/?view=demo&amp;noaudio="' in html
    assert '<body data-roi="waiting">' in html


def live_snapshot(states, events=()):
    now = time()
    return {"roi_hash": "x", "alive": now, "observed": now, "reference_updated": now,
            "slots": {slot: {"zone": "A", "state": state, "score": 1.0} for slot, state in states.items()},
            "events": [{"observed": now - i, "slot": slot, "state": state} for i, (slot, state) in enumerate(events)]}


def test_vacancy_rolls_only_the_digits_that_change():
    motion = {}
    first = render_paper(None, "overview", status=live_snapshot({"A01": "free", "A02": "occupied"}), motion=motion)
    assert 'class="digit rise"' in first and 'class="occupied grow"' in first   # 첫 화면: 떠오르고 막대가 자람
    assert 'paper theme-dark enter' in first
    same = render_paper(None, "overview", status=live_snapshot({"A01": "free", "A02": "occupied"}), motion=motion)
    assert "digit roll" not in same and "digit rise" not in same and " grow" not in same and " enter" not in same
    more = render_paper(None, "overview", status=live_snapshot({"A01": "free", "A02": "free"}), motion=motion)
    assert 'class="digit roll" style="--to:2;--from:1"' in more
    assert "--from:50.0000%;--to:0.0000%" in more and 'slot free from-occupied' in more
    fewer = render_paper(None, "overview", status=live_snapshot({"A01": "occupied", "A02": "free"}), motion=motion)
    assert 'class="digit roll" style="--to:1;--from:2"' in fewer and 'slot occupied from-free' in fewer


def test_digit_count_change_opens_and_closes_columns():
    from dashboard.paper import rotator
    grow = rotator(9, 10)
    assert 'class="digit enter" style="--to:1;--from:0"' in grow and 'class="digit roll" style="--to:0;--from:9"' in grow
    shrink = rotator(10, 9)
    assert 'class="digit leave" style="--to:1;--from:1"' in shrink and 'class="digit roll" style="--to:9;--from:0"' in shrink


def test_ring_fills_from_previous_share():
    motion = {}
    first = render_sidebar(None, "overview", status=live_snapshot({"A01": "occupied", "A02": "free"}), motion=motion)
    assert 'class="ring fill"' in first and "--occupied-from:0.0000%" in first
    same = render_sidebar(None, "overview", status=live_snapshot({"A01": "occupied", "A02": "free"}), motion=motion)
    assert 'class="ring"' in same
    changed = render_sidebar(None, "overview", status=live_snapshot({"A01": "occupied", "A02": "occupied"}), motion=motion)
    assert "--occupied-from:50.0000%" in changed


def test_only_new_journal_rows_slide_in():
    motion = {}
    status = live_snapshot({"A01": "free", "A02": "free"}, [("A01", "free")])
    first = render_paper(None, "overview", status=status, motion=motion)
    assert '<li class="intro"' in first                                     # 첫 화면: 차례로 나타남
    repeat = render_paper(None, "overview", status=status, motion=motion)
    assert 'class="new"' not in repeat and 'class="intro"' not in repeat    # 같은 기록은 그대로
    status["events"].insert(0, {"observed": time() + 1, "slot": "A02", "state": "free"})
    added = render_paper(None, "overview", status=status, motion=motion)
    assert added.count('class="new"') == 1 and "<li class=\"new\"><div class=\"row\"><time>" in added


def test_live_dot_follows_video_connection():
    assert "live-dot" in render_sidebar(None, "overview", video_live=True)
    assert "live-dot" not in render_sidebar(None, "overview", video_live=False)
    assert "휴대폰에서 수신 중" in render_sidebar(None, "overview", video_live=True, source="휴대폰")
    waiting = render_paper(None, "video", server_video=False)
    assert "휴대폰 카메라 송출이 시작되면" in waiting and "연결 대기" in waiting
