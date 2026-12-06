"""Paper layout for the public parking journal."""

from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from pathlib import Path
from string import Template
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
VIEWS = {
    "overview": ("실시간 주차장 현황", "현황판"),
    "zones": ("구역별 주차 현황", "칸별"),
    "events": ("입출차 현황", "기록"),
    "video": ("실시간 영상", "LIVE"),
}


PULSE_SECONDS = 2.0


def phase(period=PULSE_SECONDS):
    """반복 애니메이션이 다시 그려져도 박자가 이어지도록 현재 시각 기준 음수 지연을 준다."""
    return f"animation-delay:-{time.time() % period:.2f}s"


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
        return {}
    slots = [slot["slot_id"] for slot in roi["slots"]] if roi else list(status["slots"])
    if is_live(status):
        return {slot: status["slots"].get(slot, {}).get("state", "unknown") for slot in slots}
    return dict.fromkeys(slots, "unknown")


def has_confirmed(states):
    return any(state in ("free", "occupied") for state in states.values())


def render_sidebar(roi, view, status=None, theme="dark", video_live=None, source="노트북", motion=None):
    states = slot_states(roi, status)
    measured = is_live(status)
    video_live = measured if video_live is None else video_live
    available = has_confirmed(states)
    counts = Counter(states.values())
    total = len(states)
    occupied = counts["occupied"]
    occupied_share = occupied / total if total else 0
    hold_end = (occupied + counts["unknown"]) / total if available else 0
    percent = round(100 * occupied_share)
    ring = f"{percent}<small>%</small>" if available else "-"
    summary = f"{total}칸 중 {occupied}칸 점유" if available else f"등록 {total or '-'} · 점유 -"
    label = f"점유율 {percent}%" if available else "점유율 판정 대기"
    details = f'빈 칸 {counts["free"]}' if available else "빈 칸 -"
    if available and counts["unknown"]:
        details += f' · 보류 {counts["unknown"]}'
    camera_status = f"{source}에서 수신 중" if measured or video_live else "-"
    analysis = "판정 중" if measured else "-"
    if status and not measured:
        alive = status.get("alive")
        if isinstance(alive, (float, int)):
            camera_status = "영상 수신 끊김" if 0 <= time.time() - alive <= STALE_AFTER else "검출 프로그램 중단"
    observed = status.get("observed") if status else None
    updated = datetime.fromtimestamp(observed, SEOUL).strftime("%H:%M:%S") if observed else "-"
    links = []
    for key, (title, tag) in VIEWS.items():
        current = ' aria-current="page"' if view == key else ""
        dot = (f'<i class="live-dot" style="{phase()}" aria-hidden="true"></i>' if key == "video" and video_live else "")
        hint = ' aria-label="실시간 영상 연결됨"' if dot else ""
        links.append(f'<a href="{page_link(key, theme)}" target="_self"{current}{hint}>'
                     f'<strong>{title}</strong><small>{dot}{tag}</small></a>')
    ring_style = f"--occupied:{occupied_share:.4%};--hold-end:{hold_end:.4%}"
    ring_class = "ring"
    if motion is not None:
        before = motion.get("ring")
        if before is None or before != (round(occupied_share, 4), round(hold_end, 4)):
            start = before or (0.0, 0.0)
            ring_class += " fill"
            ring_style += f";--occupied-from:{start[0]:.4%};--hold-from:{start[1]:.4%}"
        motion["ring"] = (round(occupied_share, 4), round(hold_end, 4))
    return f"""
      <div class="paper rail theme-{theme}" lang="ko">
        <div class="rail-card rail-brand">
          <p><span aria-hidden="true">P</span><strong>주차 모니터</strong></p>
          <small>Live · Parking Occupancy</small>
        </div>
        <div class="rail-card rail-status">
          <div class="{ring_class}" role="img" aria-label="{label}" style="{ring_style}">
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


def render_events(events, current, detailed=False, motion=None):
    """motion이 있으면 처음 화면은 차례로 나타나고, 이후 새로 생긴 기록만 미끄러져 들어온다."""
    if not events:
        message = "오늘 기록된 상태 변화가 없습니다." if current else "-"
        return f'<p class="empty">{message}</p>'
    keys = [event[3] if len(event) > 3 else event[:3] for event in events]
    seen = motion.get("events") if motion is not None else None
    rows = []
    for index, ((time, slot, state, *_), key) in enumerate(zip(events, keys)):
        pill = f'<span class="pill {state}">{EVENT_LABELS[state]}</span>' if detailed else ""
        style = ""
        if motion is None:
            css = ""
        elif seen is None:
            css, style = ' class="intro"', f' style="animation-delay:{index * 70}ms"'
        else:
            css = ' class="new"' if key not in seen else ""
        rows.append(f"<li{css}{style}><div class=\"row\"><time>{time}</time><strong>{escape(slot)}</strong>"
                    f"<p>{DESCRIPTIONS[state]}</p>{pill}</div></li>")
    if motion is not None:
        motion["events"] = set(keys) | (seen or set())
    return f"<ol>{''.join(rows)}</ol>"


DIGIT_STRIP = "".join(f"<span>{digit}</span>" for digit in range(10))


def digit_column(css, to, frm=None, extra=""):
    motion = f";--from:{frm}" if frm is not None else ""
    return (f'<span class="digit{css}" style="--to:{to}{motion}{extra}" aria-hidden="true">'
            f'<span class="strip">{DIGIT_STRIP}</span></span>')


def rotator(previous, value):
    """빈자리 수: 바뀐 자릿수만 0~9 띠를 굴려 새 숫자로 옮긴다(barvian/number-flow의 생각을 CSS로 구현).

    previous가 None이면 첫 등장, 같으면 정지 상태, 다르면 자릿수별로 굴린다.
    자릿수가 늘면 새 자리가 폭을 열며 들어오고, 줄면 사라지는 자리가 폭을 닫으며 빠진다.
    """
    new = str(value)
    if previous is None:
        columns = [digit_column(" rise", d, extra=f";--i:{i}") for i, d in enumerate(new)]
        return f'<span class="free-count digits" role="img" aria-label="{value}">{"".join(columns)}</span>'
    old = str(previous)
    width = max(len(old), len(new))
    old, new_padded = old.rjust(width), new.rjust(width)
    columns = []
    for o, n in zip(old, new_padded):
        if n == " ":
            columns.append(digit_column(" leave", o, o))
        elif o == " ":
            columns.append(digit_column(" enter", n, 0))
        elif o != n:
            columns.append(digit_column(" roll", n, o))
        else:
            columns.append(digit_column("", n))
    return f'<span class="free-count digits" role="img" aria-label="{value}">{"".join(columns)}</span>'


def bar_span(state, share, previous):
    """막대 한 구간. 이전 비율과 다르면 이전 너비에서 새 너비로 부드럽게 바뀐다."""
    animate = previous is not None and abs(previous - share) > 1e-9
    motion = f";--from:{previous:.4%};--to:{share:.4%}" if animate else ""
    css = f"{state} grow" if animate else state
    return f'<span class="{css}" style="width:{share:.4%}{motion}"></span>'


def render_overview(states, events, measured, status, theme, selected, motion=None):
    counts = Counter(states.values())
    slot_ids = list(states)
    total = len(slot_ids)
    free, occupied, unknown = (counts[state] for state in LABELS)
    available = has_confirmed(states)
    if available:
        if motion is None:
            number, unit = rotator(free, free), "unit"
        else:
            previous = motion.get("free") if motion.get("ready") else None
            number = rotator(previous, free)
            unit = "unit rise-late" if previous is None else "unit"
        headline = f'{number} <span class="{unit}">곳</span>'
        remainder = (f'<strong>{unknown}면</strong>은 판정을 보류했어요.' if unknown
                     else f'<strong>{free}면</strong>이 비어 있어요.')
        summary = (f'전체 <strong>{total}면</strong> 가운데 <strong>{occupied}면</strong>에 차가 있고, '
                   + remainder)
    else:
        headline = '<span class="waiting" style="{pulse}">-</span>'
        summary = f'전체 <strong>{total or "-"}</strong> · 점유 <strong>-</strong> · 빈자리 <strong>-</strong>'

    tiles = []
    seen_states = motion.get("slots") if motion is not None and motion.get("ready") else None
    for index, (slot, state) in enumerate(states.items()):
        before_state = seen_states.get(slot) if seen_states else None
        change = f" from-{before_state}" if before_state and before_state != state else ""
        tile_style = f' style="--i:{index}"' 
        active = ' aria-current="true"' if slot == selected else ""
        target = page_link("overview", theme, "" if active else slot)
        label = LABELS[state] if measured and state != "unknown" else "-"
        tiles.append(f'<div role="listitem"{tile_style}><a class="slot {state}{change}" href="{target}" target="_self" '
                     f'aria-label="{escape(slot)} {label}"{active}><span>{escape(slot)}</span></a></div>')
    detail = "칸을 눌러 자세히 보기" if slot_ids else "주차면 정보 -"
    if selected in states:
        selected_state = states[selected]
        label = LABELS[selected_state] if measured and selected_state != "unknown" else "-"
        score = status["slots"].get(selected, {}).get("score") if measured else None
        detail = f'{escape(selected)} · {label} · 점수 {f"{score:.2f}" if score is not None else "-"}'
    hold_legend = '<span class="unknown">보류</span>' if available and unknown else ""
    order = escape(f"{slot_ids[0]} → {slot_ids[-1]}" if total > 1 else (slot_ids[0] if total else "-"))
    shares = (occupied / total, unknown / total) if total else (0, 0)
    before = (motion.get("bar") if motion.get("ready") else (0.0, 0.0)) if motion is not None else (None, None)
    before = before or (0.0, 0.0)
    chart = (f'<div class="bar" aria-hidden="true">{bar_span("occupied", shares[0], before[0])}'
             f'{bar_span("unknown", shares[1], before[1])}</div>'
             f'<div class="legend"><span class="occupied">점유</span>{hold_legend}<span>빈 칸</span></div>'
             if available else '<div class="bar bar-unavailable" style="{pulse}" aria-hidden="true"></div>')
    html = f"""
        <div class="columns">
          <section aria-label="빈자리 요약">
            <h2 class="summary-label">지금 바로 댈 수 있는 자리</h2>
            <div class="headline">{headline}</div>
            <p class="summary-text">{summary}</p>
            {chart}
          </section>
          <div>
            <section aria-label="주차 구역">
              <div class="section-title"><h2>주차 구역</h2><span class="order">{order}</span></div>
              <div class="slots" style="--columns:{max(1, min(total, 7))}" role="list">{''.join(tiles)}</div>
              <p class="slot-detail" aria-live="polite">{detail}</p>
            </section>
            <section class="journal" aria-label="오늘의 기록"><h2>오늘의 기록</h2>{render_events(events[:4], measured, motion=motion)}</section>
          </div>
        </div>
    """
    if motion is not None:
        motion.update(ready=True, free=free if available else None, slots=dict(states),
                      bar=(occupied / total, unknown / total) if available and total else None)
    return html


def render_zones(roi, states, status):
    zones = defaultdict(list)
    measured = is_live(status)
    if roi is not None:
        for slot in roi["slots"]:
            zones[slot["zone"]].append(slot["slot_id"])
    elif status is not None:
        for slot, item in status["slots"].items():
            zones[item["zone"]].append(slot)
    sections = []
    for zone, slots in zones.items():
        cards = []
        for slot in slots:
            state = states[slot]
            ratio = status["slots"].get(slot, {}).get("score") if measured else None
            value = f"{ratio:.2f}" if ratio is not None else "-"
            label = LABELS[state] if measured and state != "unknown" else "-"
            width = min(1, ratio) if ratio is not None else 0
            cards.append(f"""
              <div class="zone-card {state}" role="listitem">
                <div><strong>{escape(slot)}</strong><span class="pill {state}">{label}</span></div>
                <div class="meter" aria-hidden="true"><span style="width:{width:.2%}"></span></div>
                <small>점수 {value}</small>
              </div>
            """)
        sections.append(f"""
          <section class="zone-section">
            <h2>{escape(zone)} 구역 · {len(slots)}칸</h2>
            <div class="zone-grid" role="list">{''.join(cards)}</div>
          </section>
        """)
    if not sections:
        return '<p class="zone-note">주차면 정보 -</p>'
    return '<p class="zone-note">점수는 설치 시 저장한 빈자리 기준과 비교한 값입니다.</p>' + "".join(sections)


def render_video(roi, waiting="카메라 영상이 연결되면 이 자리에 표시돼요."):
    width, height = roi["reference_size"] if roi is not None else (1280, 960)
    return f"""
      <div class="camera" style="--camera-ratio:{width}/{height}">
        <span class="camera-label">카메라 01</span>
        <span class="resolution">ROI -</span>
        <p>{waiting}</p>
      </div>
    """


def render_video_overlay(source, roi):
    width, height = roi["reference_size"]
    polygons = []
    for slot in roi["slots"]:
        vertices = slot["vertices"]
        points = " ".join(f"{x},{y}" for x, y in vertices)
        label_x = sum(x for x, _ in vertices) / len(vertices)
        label_y = sum(y for _, y in vertices) / len(vertices)
        polygons.append(f'<polygon points="{points}"></polygon>'
                        f'<text x="{label_x:g}" y="{label_y:g}">{escape(slot["slot_id"])}</text>')
    template = Path(__file__).with_name("video_roi.html").read_text(encoding="utf-8")
    return Template(template).substitute(source=escape(source), width=width, height=height,
                                         polygons="\n      ".join(polygons), slot_count=len(polygons),
                                         label_size=f"{max(12, min(width, height) * 0.035):g}px")


def render_paper(roi, view, video_configured=False, status=None, theme="dark", selected="", motion=None,
                 server_video=None):
    """server_video: None=서버 영상 미사용, True=휴대폰 영상 수신 중, False=수신 대기."""
    measured = is_live(status)
    states = slot_states(roi, status)
    clock = datetime.now(SEOUL)
    events = []
    if status:
        for event in status["events"]:
            when = datetime.fromtimestamp(event["observed"], SEOUL)
            if when.date() == clock.date() and event["slot"] in states:
                events.append((when.strftime("%H:%M"), event["slot"], event["state"],
                               (event["observed"], event["slot"], event["state"])))
    updated = datetime.fromtimestamp(status["observed"], SEOUL).strftime("%H:%M") if measured else None
    meta = f"{clock:%Y.%m.%d} · 카메라 01 · " + (f"{updated} 기준" if updated else "판정 대기 · 마지막 갱신 -")
    first = motion is not None and not motion.get("entered")
    title = "주차 일지" if view == "overview" else VIEWS[view][0]
    if view == "zones":
        content = render_zones(roi, states, status)
    elif view == "events":
        content = (f'<section class="journal detailed" aria-label="{title}">'
                   f'{render_events(events, measured, detailed=True, motion=motion)}</section>')
    elif view == "video":
        if server_video is not None:
            meta = "카메라 01 · 휴대폰 실시간" if server_video else "카메라 01 · 연결 대기"
            content = "" if server_video else render_video(roi, "휴대폰 카메라 송출이 시작되면 이 자리에 표시돼요.")
        elif video_configured:
            meta = "카메라 01 · VDO.Ninja"
            if roi is None:
                meta += " · ROI -"
            content = ""
        else:
            content = render_video(roi)
    else:
        content = render_overview(states, events, measured, status, theme, selected, motion=motion)
    next_theme = "dark" if theme == "light" else "light"
    toggle_label = "다크 모드로 전환" if next_theme == "dark" else "라이트 모드로 전환"
    symbol = "☾" if next_theme == "dark" else "☼"
    toggle = page_link(view, next_theme, selected if view == "overview" and selected in states else "")
    chip = '<span class="live-chip" style="{pulse}"><i aria-hidden="true"></i>실시간</span>' if measured else ""
    html = f"""
      <article class="paper theme-{theme}{' enter' if first else ''}" lang="ko">
        <header class="paper-header">
          <h1>{title}</h1>
          <div class="header-tools">{chip}<span class="meta">{meta}</span>
            <a class="theme-button" href="{toggle}" target="_self" title="{toggle_label}" aria-label="{toggle_label}">{symbol}</a>
          </div>
        </header>
        {content}
      </article>
    """
    if motion is None:
        return html.replace("{pulse}", "")
    # 내용이 그대로면 직전 박자를 그대로 써서 HTML이 바뀌지 않게 한다(불필요한 다시 그리기 방지).
    if motion.get("paper") != html:
        motion["paper"], motion["pulse"] = html, phase()
    motion["entered"] = True
    return html.replace("{pulse}", motion["pulse"])
