"""Streamlit entry point for the parking journal."""

import json
import math
from pathlib import Path
import sqlite3
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import cv2
import streamlit as st

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
ROI_PATH = ROOT / "configs" / "dashboard_roi.json"
sys.path.insert(0, str(ROOT / "src"))

from parking_monitor.roi import load_roi  # noqa: E402
from parking_monitor import live_state  # noqa: E402
from paper import VIEWS, render_paper, render_sidebar, render_video_overlay  # noqa: E402


def setting(key):
    try:
        return st.secrets.get(key, "")
    except FileNotFoundError:
        return ""


def video_url():
    configured = setting("PARKING_VIEW_URL")
    if not configured:
        return None
    if not isinstance(configured, str):
        raise ValueError("PARKING_VIEW_URL에 VDO.Ninja VIEW 주소를 입력하세요.")
    url = urlsplit(configured.strip())
    query = parse_qsl(url.query, keep_blank_values=True)
    views = [value for key, value in query if key == "view"]
    if (url.scheme != "https" or url.netloc != "vdo.ninja" or url.path not in ("", "/")
            or len(views) != 1 or not views[0].strip() or "," in views[0]):
        raise ValueError("PARKING_VIEW_URL에 VDO.Ninja 단일 VIEW 주소를 입력하세요.")
    query = [(key, value) for key, value in query if key not in {"cleanoutput", "noaudio"}]
    query.extend([("cleanoutput", ""), ("noaudio", "")])
    return urlunsplit(("https", "vdo.ninja", "/", urlencode(query), ""))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


@st.cache_data(ttl=1, show_spinner=False)
def load_status(url, token, database=""):
    if not url:
        return live_state.public_status(Path(database) if database else live_state.LIVE_DB)
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or not token:
        raise ValueError("상태 조회 HTTPS 주소와 접근 토큰을 확인하세요.")
    with build_opener(NoRedirect()).open(
            Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}),
            timeout=2) as response:
        status = json.loads(response.read(256_000))["status"]
    if status is None:
        return None
    if (not isinstance(status, dict) or not isinstance(status.get("slots"), dict) or not status["slots"]
            or not isinstance(status.get("events"), list) or not isinstance(status.get("roi_hash"), str)
            or not isinstance(status.get("observed"), (float, int)) or not math.isfinite(status["observed"])):
        raise ValueError("상태 응답 형식을 확인하세요.")
    return status


def cloud_processor():
    """휴대폰→서버 판정(PARKING_CAMERA_TOKEN)을 쓰면 카메라 화면과 같은 서버 판정기를 돌려준다."""
    if not setting("PARKING_CAMERA_TOKEN") or not (APP_DIR / "camera_page.py").is_file():
        return None
    from camera_page import processor
    return processor()


@st.fragment(run_every=1)
def refresh_dashboard(sidebar, roi, view, source, theme, selected):
    shared = cloud_processor()
    try:
        # 휴대폰→서버 판정(PARKING_CAMERA_TOKEN)을 켜면 노트북 상태 주소 대신 이 서버의 SQLite를 읽는다.
        remote = "" if setting("PARKING_CAMERA_TOKEN") else setting("PARKING_STATUS_URL")
        status = load_status(remote, setting("PARKING_STATUS_TOKEN"), setting("PARKING_STATUS_DB"))
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        status = None
    if status and roi and status["roi_hash"] != live_state.roi_identity(roi):
        status = None
    roi = live_state.public_roi(roi)  # 기준 전용 영역은 관람객 화면의 칸 수·점유율에 넣지 않는다.
    video_live = None
    if shared is not None:
        seen = shared.last_frame_at
        video_live = seen is not None and 0 <= time.time() - seen <= live_state.STALE_AFTER
    # 화면은 매초 다시 그려지므로, 이 세션에서 직전에 보여준 값을 기억해 바뀐 곳만 움직인다.
    motion = st.session_state.setdefault("parking_motion", {})
    sidebar.html(render_sidebar(roi, view, status=status, theme=theme, video_live=video_live,
                                source="휴대폰" if shared is not None else "노트북", motion=motion))
    st.html(render_paper(roi, view, video_configured=source is not None, status=status, theme=theme,
                         selected=selected, motion=motion, server_video=video_live))
    if view == "video" and video_live:
        frame = shared.overlay_jpeg()
        if frame:
            with st.container(key="server_video"):
                st.image(frame, caption="휴대폰 카메라 · 칸 색: 녹색 빈자리 · 적색 점유 · 황색 보류", width="stretch")


def parking_journal():
    try:
        roi = load_roi(ROI_PATH)
    except FileNotFoundError:
        roi = None
    except (ValueError, OSError, OverflowError, cv2.error) as error:
        st.error(f"저장소의 ROI 설정을 읽을 수 없습니다. {error}")
        return

    view = st.query_params.get("view", "overview")
    if view in ("camera", "admin") and (APP_DIR / "camera_page.py").is_file():
        from camera_page import operator_page
        if operator_page(view):
            return
    if view not in VIEWS:
        view = "overview"

    try:
        # 휴대폰 영상을 서버가 받는 경우에는 VDO.Ninja 대신 그 영상을 쓴다.
        source = None if cloud_processor() is not None else video_url()
    except ValueError:
        source = None
        if view == "video":
            st.warning("Streamlit 설정의 PARKING_VIEW_URL에 VDO.Ninja 단일 VIEW 주소를 입력하세요.")

    theme = "light" if st.query_params.get("theme") == "light" else "dark"
    selected = st.query_params.get("slot", "") if view == "overview" else ""
    refresh_dashboard(st.sidebar.empty(), roi, view, source, theme, selected)
    if view == "video" and source:
        with st.container(key="parking_video"):
            if roi is None:
                st.iframe(source, height=480, alt="카메라 01의 VDO.Ninja 실시간 영상")
            else:
                st.iframe(render_video_overlay(source, live_state.public_roi(roi)), height=480, alt="실시간 영상과 주차면 ROI")


if __name__ == "__main__":
    st.set_page_config(page_title="주차 일지", layout="wide", initial_sidebar_state="auto")
    st.html(APP_DIR / "paper.css")
    parking_journal()
