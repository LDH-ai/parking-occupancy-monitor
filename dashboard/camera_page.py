"""운영자 전용 화면: 휴대폰 카메라 송출(?view=camera)과 설치·재보정(?view=admin).

두 화면 모두 Secrets의 PARKING_CAMERA_TOKEN과 같은 `key` 쿼리값이 있어야 열린다.
관람객용 QR에는 key 없는 주소만 넣는다.
"""

from hmac import compare_digest
import json
import time
import uuid

import streamlit as st

from parking_monitor import live_state
from parking_monitor.live_cloud import CloudProcessor

DEFAULT_ICE = [{"urls": ["stun:stun.l.google.com:19302"]}]


def setting(key, default=""):
    try:
        return st.secrets.get(key, default)
    except FileNotFoundError:
        return default


@st.cache_resource
def processor():
    """앱 전체가 공유하는 단일 검출기. 관람객이 몇 명이든 판정은 한 번만 돈다."""
    return CloudProcessor(fps=float(setting("PARKING_PROCESS_FPS", 5)))


def authorized():
    token = setting("PARKING_CAMERA_TOKEN")
    supplied = st.query_params.get("key", "")
    if not isinstance(token, str) or len(token) < 16:
        st.error("Secrets에 16자 이상의 PARKING_CAMERA_TOKEN을 설정해야 운영자 화면을 열 수 있습니다.")
        return False
    if not compare_digest(supplied.encode(), token.encode()):
        st.error("운영자 주소가 아닙니다.")
        return False
    return True


def ice_servers():
    """Secrets의 PARKING_ICE_SERVERS(JSON 문자열 또는 TOML 표 배열). 없으면 Google STUN만 쓴다."""
    configured = setting("PARKING_ICE_SERVERS", None)
    if not configured:
        return DEFAULT_ICE
    servers = json.loads(configured) if isinstance(configured, str) else [dict(item) for item in configured]
    if not isinstance(servers, list) or not all(isinstance(item, dict) and "urls" in item for item in servers):
        raise ValueError("PARKING_ICE_SERVERS 형식을 확인하세요.")
    return servers


def camera_view():
    try:
        from streamlit_webrtc import WebRtcMode, webrtc_streamer
    except ImportError as error:
        st.error(f"streamlit-webrtc를 불러오지 못했습니다. dashboard/requirements.txt로 설치하세요. ({error})")
        return

    shared = processor()
    if "camera_client" not in st.session_state:
        st.session_state.camera_client = uuid.uuid4().hex
    client = st.session_state.camera_client

    def on_frame(frame):
        shared.submit(frame.to_ndarray(format="bgr24"), client)
        return frame

    st.subheader("카메라 송출")
    st.caption("휴대폰을 가로로 두고 고정하세요. 설치 때와 같은 위치·방향이어야 ROI가 맞습니다.")
    servers = ice_servers()
    webrtc_streamer(
        key="parking-camera",
        mode=WebRtcMode.SENDRECV,
        rtc_configuration={"iceServers": servers},
        server_rtc_configuration={"iceServers": servers},
        media_stream_constraints={"audio": False, "video": {
            "facingMode": {"ideal": "environment"}, "width": {"ideal": 1280}, "height": {"ideal": 720},
            "frameRate": {"ideal": 10, "max": 15}}},
        video_frame_callback=on_frame,
        async_processing=True,
        desired_playing_state=None,
    )
    show_summary(shared)


@st.fragment(run_every=2)
def show_summary(shared):
    show_summary_body(shared)


def show_summary_body(shared):
    summary = shared.summary()
    if not summary["ready"]:
        st.warning("ROI·설치 설정이 없습니다. 관리 화면(?view=admin)에서 먼저 올리세요.")
    if summary["last_error"]:
        st.error(f"판정 오류: {summary['last_error']}")
    age = time.time() - summary["last_frame_at"] if summary["last_frame_at"] else None
    states = [item["state"] for item in summary["slots"].values() if not item.get("reference_only")]
    st.write(f"받은 프레임 {summary['received']} · 판정 {summary['processed']} · "
             f"마지막 판정 {'—' if age is None else f'{age:.1f}초 전'} · "
             f"빈자리 {states.count('free')} / 점유 {states.count('occupied')} / 보류 {states.count('unknown')}")


def admin_view():
    shared = processor()
    st.subheader("설치·재보정")
    st.markdown(
        "1. 카메라 화면(`?view=camera`)에서 START를 눌러 송출을 켭니다.\n"
        "2. 아래 화면에서 칸 위치가 실제 주차면과 맞는지 확인합니다. 안 맞으면 맨 아래에서 ROI JSON을 새로 올립니다.\n"
        "3. 각 칸의 지금 상태(눈으로 본 그대로)와 빈 기준 칸을 고르고 **현재 프레임으로 설치**를 누르면 "
        "다음 프레임부터 판정합니다. 비가 오거나 조명이 바뀌면 같은 방법으로 다시 설치합니다.\n"
        "4. 서버가 재시작돼도 남기려면 아래에서 내려받은 두 JSON을 `configs/dashboard_roi.json`, "
        "`configs/dashboard_installation.json`으로 배포 브랜치에 커밋합니다.")
    live_preview(shared)

    roi = None
    try:
        roi = shared.roi()
    except (ValueError, OSError) as error:
        st.error(f"ROI를 읽을 수 없습니다: {error}")
    if roi is not None:
        ids = [slot["slot_id"] for slot in roi["slots"]]
        # 기준 전용 영역은 주차면이 아니라 늘 빈 바닥이므로 처음 상태를 묻지 않고 빈자리로 둔다.
        spare = [slot["slot_id"] for slot in roi["slots"] if slot.get("reference_only") is True]
        parking = [slot_id for slot_id in ids if slot_id not in spare]
        with st.form("install_from_frame"):
            st.markdown("**현재 프레임으로 설치**")
            columns = st.columns(min(len(parking), 7))
            states = dict.fromkeys(spare, "free")
            for index, slot_id in enumerate(parking):
                with columns[index % len(columns)]:
                    choice = st.radio(slot_id, ["빈자리", "점유"], key=f"state_{slot_id}")
                    states[slot_id] = "free" if choice == "빈자리" else "occupied"
            help_text = (f"만차라 빈 주차면이 없으면 기준 전용 영역({', '.join(spare)})을 고르세요. "
                         "그 영역에 사람·물건이 없을 때 설치하세요.") if spare else None
            references = st.multiselect("빈 기준 칸(지금 확실히 비어 있는 칸, 1개 이상)", ids, key="reference_slots",
                                        help=help_text)
            if st.form_submit_button("현재 프레임으로 설치", type="primary"):
                try:
                    shared.install_from_frame(states, references)
                    st.success("설치했습니다. 다음 프레임부터 이 기준으로 판정합니다.")
                except (ValueError, KeyError, TypeError, OSError) as error:
                    st.error(f"설치하지 못했습니다: {error}")

    downloads = st.columns(2)
    for column, path, name in ((downloads[0], shared.roi_path, "dashboard_roi.json"),
                               (downloads[1], shared.installation_path, "dashboard_installation.json")):
        if path.is_file():
            column.download_button(f"{name} 내려받기", path.read_bytes(), file_name=name, mime="application/json")

    with st.expander("ROI·설치 JSON 직접 올리기(칸 위치를 바꿀 때)"):
        st.caption("노트북에서 `python -m parking_monitor.live_capture setup --image <현재 프레임>`으로 만든 "
                   "`configs/dashboard_roi.json`과 `results/live/installation.json`을 올립니다.")
        latest = shared.latest_jpeg()
        if latest:
            st.download_button("현재 프레임 내려받기", latest, file_name="camera_frame.jpg", mime="image/jpeg")
        with st.form("install"):
            roi_file = st.file_uploader("ROI JSON", type="json")
            installation = st.file_uploader("설치 설정 JSON", type="json")
            if st.form_submit_button("적용"):
                if roi_file is None or installation is None:
                    st.error("두 파일을 모두 올리세요.")
                else:
                    try:
                        shared.install(roi_file.getvalue(), installation.getvalue())
                        st.success("적용했습니다. 다음 프레임부터 새 기준으로 판정합니다.")
                    except (ValueError, KeyError, TypeError) as error:
                        st.error(f"적용하지 못했습니다: {error}")
    status = live_state.read()
    if status:
        st.caption(f"기준값 {status['reference']:.4f} · 기준 갱신 "
                   f"{time.strftime('%H:%M:%S', time.localtime(status['reference_updated']))}")


@st.fragment(run_every=2)
def live_preview(shared):
    overlay = shared.overlay_jpeg()
    if overlay:
        st.image(overlay, caption="서버가 받은 현재 프레임과 칸(녹색 빈자리·적색 점유·황색 보류)", width="stretch")
    else:
        st.info("아직 받은 프레임이 없습니다. 카메라 화면에서 송출을 켜세요.")
    show_summary_body(shared)


def operator_page(view):
    """운영자 화면이면 그리고 True를 돌려준다."""
    if view not in ("camera", "admin"):
        return False
    if authorized():
        camera_view() if view == "camera" else admin_view()
    return True
