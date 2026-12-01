from time import time

from dashboard.paper import render_paper, render_sidebar


def test_empty_dashboard_displays_unverified_placeholders():
    overview = render_paper(None, "overview")
    sidebar = render_sidebar(None, "overview")

    assert '<div class="headline">-</div>' in overview
    assert 'class="free-count"' not in overview
    assert '<li>' not in overview
    assert 'role="listitem"' not in overview
    assert '<p class="empty">-</p>' in overview
    assert '<p class="empty">-</p>' in render_paper(None, "events")
    assert '<dt>카메라</dt><dd>-</dd>' in sidebar
    assert '<dt>분석</dt><dd>-</dd>' in sidebar
    assert '<dt>마지막 갱신</dt><dd>-</dd>' in sidebar
    assert '<span class="resolution">-</span>' in render_paper(None, "video")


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
    assert '<span class="free-count">1</span>' in overview
    assert 'aria-label="A02 -"' in overview
    assert "오늘 기록된 상태 변화가 없습니다." in overview
    unavailable = {**snapshot, "slots": {"A02": snapshot["slots"]["A02"]}}
    assert '<div class="headline">-</div>' in render_paper(None, "overview", status=unavailable)
    stale = {**snapshot, "observed": now - 30}
    assert '<div class="headline">-</div>' in render_paper(None, "overview", status=stale)
    assert '점수 -' in render_paper(None, "zones", status=stale)
    assert '<p class="empty">-</p>' in render_paper(None, "events", status=stale)
