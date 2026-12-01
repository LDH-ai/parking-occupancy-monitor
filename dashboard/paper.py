"""Paper layout for the public parking journal."""

from collections import Counter, defaultdict
from datetime import datetime
from html import escape
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from parking_monitor.live_state import STALE_AFTER

SEOUL = ZoneInfo("Asia/Seoul")
LABELS = {"free": "빈자리", "occupied": "점유", "unknown": "보류"}
EVENT_LABELS = {"free": "출차", "occupied": "입차", "unknown": "보류"}
DESCRIPTIONS = {
    "free": "차가 나갔어요. 다시 비었습니다.",
    "occupied": "새 차가 들어왔어요.",
    "unknown": "주차면 상태 판정을 보류했습니다.",
}
PREVIEW_STATES = dict(zip(
    ("A01", "A02", "A03", "A04", "A05", "A06", "A07"),
    ("free", "occupied", "occupied", "free", "occupied", "occupied", "occupied"),
))
PREVIEW_EVENTS = [
    ("14:31", "A04", "free"), ("14:29", "A06", "occupied"),
    ("14:26", "A02", "occupied"), ("14:22", "A01", "free"),
    ("14:15", "A05", "occupied"), ("14:08", "A03", "occupied"),
]
PREVIEW_RATIOS = dict(zip(PREVIEW_STATES, (.04, .71, .83, .07, .66, .75, .79)))
VIEWS = {
    "overview": ("실시간 주차장 현황", "현황판"),
    "zones": ("구역별 주차 현황", "칸별"),
    "events": ("입출차 현황", "기록"),
    "video": ("실시간 영상", "LIVE"),
}


def is_live(status):
    observed = status.get("observed") if status else None
    return isinstance(observed, (float, int)) and 0 <= time.time() - observed <= STALE_AFTER


def page_link(view, theme, slot=""):
    query = {"view": view}
    if theme == "light":
        query["theme"] = "light"
    if slot:
        query["slot"] = slot
    return "?" + escape(urlencode(query))


def slot_states(roi, status):
    if roi is None and status is None:
        return PREVIEW_STATES
    slots = [slot["slot_id"] for slot in roi["slots"]] if roi else list(status["slots"])
    if is_live(status):
        return {slot: status["slots"].get(slot, {}).get("state", "unknown") for slot in slots}
    return dict.fromkeys(slots, "unknown")


def render_sidebar(roi, view, video_configured=False, status=None, theme="dark"):
    states = slot_states(roi, status)
    measured = is_live(status)
    available = (roi is None and status is None) or measured
    counts = Counter(states.values())
    total = len(states)
    occupied = counts["occupied"]
    percent = round(100 * occupied / total)
    hold_end = (occupied + counts["unknown"]) / total
    ring = f"{percent}<small>%</small>" if available else "—"
    summary = f"{total}칸 중 {occupied}칸 점유" if available else f"{total}칸 등록 · 판정 대기"
    label = f"점유율 {percent}%" if available else "점유율 판정 대기"
    details = f'빈 칸 {counts["free"]}' if available else ""
    if available and counts["unknown"]:
        details += f' · 보류 {counts["unknown"]}'
    camera_status = "노트북에서 수신 중" if measured else ("송출 주소 설정됨" if video_configured else "연결 대기")
    analysis = "판정 중" if measured else "판정 대기"
    if status and not measured:
        # heartbeat(alive)가 살아 있으면 검출은 돌고 있고 영상만 끊긴 것이다.
        detector_alive = 0 <= time.time() - status.get("alive", 0) <= STALE_AFTER
        camera_status = "영상 수신 끊김" if detector_alive else "검출 프로그램 중단"
        analysis = "판정 대기 · 모든 칸 보류"
    observed = status.get("observed") if status else None
    updated = datetime.fromtimestamp(observed, SEOUL).strftime("%H:%M:%S") if observed else "—"
    links = []
    for key, (title, tag) in VIEWS.items():
        current = ' aria-current="page"' if view == key else ""
        links.append(f'<a href="{page_link(key, theme)}" target="_self"{current}>'
                     f'<strong>{title}</strong><small>{tag}</small></a>')
    return f"""
      <div class="paper rail theme-{theme}" lang="ko">
        <div class="rail-card rail-brand">
          <p><span aria-hidden="true">P</span><strong>주차 모니터</strong></p>
          <small>Live · Parking Occupancy</small>
        </div>
        <div class="rail-card rail-status">
          <div class="ring" role="img" aria-label="{label}"
               style="--occupied:{occupied / total:.4%};--hold-end:{hold_end:.4%}">
            <div><strong>{ring}</strong><span>점유율</span></div>
          </div>
          <div><h2>지금 현황</h2><p>{summary}</p><p>{details}</p></div>
        </div>
        <nav class="rail-card rail-links" aria-label="바로가기">
          <h2>바로가기</h2>{''.join(links)}
        </nav>
        <section class="rail-card system" aria-label="시스템 상태">
          <h2>시스템 상태</h2>
          <dl><div><dt>카메라</dt><dd>{camera_status}</dd></div>
              <div><dt>분석</dt><dd>{analysis}</dd></div>
              <div><dt>마지막 갱신</dt><dd>{updated}</dd></div></dl>
        </section>
      </div>
    """


def render_events(events, detailed=False):
    if not events:
        return '<p class="empty">오늘 기록된 상태 변화가 없습니다.</p>'
    rows = []
    for time, slot, state in events:
        pill = f'<span class="pill {state}">{EVENT_LABELS[state]}</span>' if detailed else ""
        rows.append(f"<li><time>{time}</time><strong>{escape(slot)}</strong><p>{DESCRIPTIONS[state]}</p>{pill}</li>")
    return f"<ol>{''.join(rows)}</ol>"


def render_overview(states, events, preview, measured, status, theme, selected):
    counts = Counter(states.values())
    slot_ids = list(states)
    total = len(slot_ids)
    free, occupied, unknown = (counts[state] for state in LABELS)
    if preview or measured:
        headline = f'<span class="free-count">{free}</span> <span class="unit">곳</span>'
        remainder = (f'<strong>{unknown}면</strong>은 판정을 보류했어요.' if unknown
                     else f'<strong>{free}면</strong>이 비어 있어요.')
        summary = (f'전체 <strong>{total}면</strong> 가운데 <strong>{occupied}면</strong>에 차가 있고, '
                   + remainder)
    else:
        headline = "—"
        summary = f'주차면 <strong>{total}면</strong>이 등록되어 있어요. 최신 영상 판정을 기다리고 있습니다.'

    tiles = []
    for slot, state in states.items():
        active = ' aria-current="true"' if slot == selected else ""
        target = page_link("overview", theme, "" if active else slot)
        tiles.append(f'<div role="listitem"><a class="slot {state}" href="{target}" target="_self" '
                     f'aria-label="{escape(slot)} {LABELS[state]}"{active}>{escape(slot)}</a></div>')
    detail = "칸을 눌러 자세히 보기"
    if selected in states:
        detail = f"{escape(selected)} · {LABELS[states[selected]]}"
        score = PREVIEW_RATIOS.get(selected) if preview else (
            status["slots"].get(selected, {}).get("score") if measured else None)
        if score is not None:
            detail += f' · {"r" if preview else "점수"} {score:.2f}'
    hold_legend = '<span class="unknown">보류</span>' if unknown else ""
    order = escape(slot_ids[0] if total == 1 else f"{slot_ids[0]} → {slot_ids[-1]}")
    if preview:
        order += " (먼 곳부터)"
    return f"""
        <div class="columns">
          <section aria-label="빈자리 요약">
            <h2 class="summary-label">지금 바로 댈 수 있는 자리</h2>
            <div class="headline">{headline}</div>
            <p class="summary-text">{summary}</p>
            <div class="bar" aria-hidden="true">
              <span class="occupied" style="width:{occupied / total:.4%}"></span>
              <span class="unknown" style="width:{unknown / total:.4%}"></span>
            </div>
            <div class="legend"><span class="occupied">점유</span>{hold_legend}<span>빈 칸</span></div>
          </section>
          <div>
            <section aria-label="주차 구역">
              <div class="section-title"><h2>주차 구역</h2><span class="order">{order}</span></div>
              <div class="slots" style="--columns:{min(total, 7)}" role="list">{''.join(tiles)}</div>
              <p class="slot-detail" aria-live="polite">{detail}</p>
            </section>
            <section class="journal" aria-label="오늘의 기록"><h2>오늘의 기록</h2>{render_events(events[:4])}</section>
          </div>
        </div>
    """


def render_zones(roi, states, status):
    preview = roi is None and status is None
    zones = defaultdict(list)
    if preview:
        zones["A"] = list(states)
    elif roi is not None:
        for slot in roi["slots"]:
            zones[slot["zone"]].append(slot["slot_id"])
    else:
        for slot, item in status["slots"].items():
            zones[item["zone"]].append(slot)
    sections = []
    for zone, slots in zones.items():
        cards = []
        for slot in slots:
            state = states[slot]
            ratio = PREVIEW_RATIOS.get(slot) if preview else (
                status["slots"].get(slot, {}).get("score") if is_live(status) else None)
            value = f"{ratio:.2f}" if ratio is not None else "—"
            width = min(1, ratio) if ratio is not None else 0
            cards.append(f"""
              <div class="zone-card {state}" role="listitem">
                <div><strong>{escape(slot)}</strong><span class="pill {state}">{LABELS[state]}</span></div>
                <div class="meter" aria-hidden="true"><span style="width:{width:.2%}"></span></div>
                <small>{"r" if preview else "점수"} {value}</small>
              </div>
            """)
        sections.append(f"""
          <section class="zone-section">
            <h2>{escape(zone)} 구역 · {len(slots)}칸</h2>
            <div class="zone-grid" role="list">{''.join(cards)}</div>
          </section>
        """)
    note = ("r은 주차면 안에서 흰색으로 잡힌 픽셀 비율입니다." if preview
            else "점수는 설치 시 저장한 빈자리 기준과 비교한 값입니다.")
    return f'<p class="zone-note">{note}</p>' + "".join(sections)


def render_video(roi):
    width, height = roi["reference_size"] if roi is not None else (1280, 960)
    return f"""
      <div class="camera" style="--camera-ratio:{width}/{height}">
        <span class="camera-label">카메라 01</span>
        <span class="resolution">{width}×{height}</span>
        <p>카메라 영상이 연결되면 이 자리에 표시돼요.</p>
      </div>
    """


def render_paper(roi, view, video_configured=False, status=None, theme="dark", selected=""):
    preview = roi is None and status is None
    measured = is_live(status)
    states = slot_states(roi, status)
    clock = datetime.now(SEOUL)
    events = PREVIEW_EVENTS if preview else []
    if status:
        for event in status["events"]:
            when = datetime.fromtimestamp(event["observed"], SEOUL)
            if when.date() == clock.date() and event["slot"] in states:
                events.append((when.strftime("%H:%M"), event["slot"], event["state"]))
    updated = datetime.fromtimestamp(status["observed"], SEOUL).strftime("%H:%M:%S") if measured else None
    meta = ("시안 미리보기 · 카메라 01 · 14:32 기준" if preview
            else f"{clock:%Y.%m.%d} · 카메라 01 · " + (f"{updated} 기준" if updated else "판정 대기 중"))
    title = "주차 일지" if view == "overview" else VIEWS[view][0]
    if view == "zones":
        content = render_zones(roi, states, status)
    elif view == "events":
        content = f'<section class="journal detailed" aria-label="{title}">{render_events(events, detailed=True)}</section>'
    elif view == "video":
        if video_configured:
            meta = "카메라 01 · VDO.Ninja 송출"
            content = ""
        else:
            content = render_video(roi)
    else:
        content = render_overview(states, events, preview, measured, status, theme, selected)
    next_theme = "dark" if theme == "light" else "light"
    toggle_label = "다크 모드로 전환" if next_theme == "dark" else "라이트 모드로 전환"
    symbol = "☾" if next_theme == "dark" else "☼"
    toggle = page_link(view, next_theme, selected if view == "overview" and selected in states else "")
    return f"""
      <article class="paper theme-{theme}" lang="ko">
        <header class="paper-header">
          <h1>{title}</h1>
          <div class="header-tools"><span class="meta">{meta}</span>
            <a class="theme-button" href="{toggle}" target="_self" title="{toggle_label}" aria-label="{toggle_label}">{symbol}</a>
          </div>
        </header>
        {content}
      </article>
    """
