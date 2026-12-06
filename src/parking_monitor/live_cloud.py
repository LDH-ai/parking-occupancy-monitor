"""Streamlit Community Cloud에서 휴대폰 카메라 프레임을 받아 서버에서 D(S 단독) 판정을 돌린다.

카메라 휴대폰 → (WebRTC) → 서버의 CloudProcessor(앱 전체 싱글턴) → SQLite → 모든 관람객 화면.
노트북 경로(live_capture)와 같은 DetectorHolder·LiveDetector·SQLite를 그대로 쓴다.
WebRTC와 Streamlit에 의존하지 않아 작은 입력으로 시험할 수 있다.
"""

import json
import os
from pathlib import Path
from threading import Lock
import time

import cv2
import numpy as np

from . import live_state
from .live_capture import DetectorHolder
from .live_detector import camera_scale, install, validate_installation
from .roi import load_roi, scaled_polygons, validate_roi

ROOT = live_state.ROOT
CLOUD_ROI = ROOT / "configs/dashboard_roi.json"
CLOUD_INSTALLATION = ROOT / "configs/dashboard_installation.json"
LOCAL_INSTALLATION = ROOT / "results/live/installation.json"


def default_installation():
    """저장소에 올린 설치 설정을 우선 쓰고, 없으면 노트북 설치 결과를 쓴다."""
    return CLOUD_INSTALLATION if CLOUD_INSTALLATION.is_file() else LOCAL_INSTALLATION


def check_documents(roi_bytes, installation_bytes):
    """업로드한 ROI·설치 설정이 서로 맞는지 확인하고 파싱 결과를 돌려준다."""
    roi = validate_roi(json.loads(roi_bytes.decode("utf-8-sig")))
    installation = json.loads(installation_bytes.decode("utf-8-sig"))
    validate_installation(roi, installation)
    return roi, installation


class CloudProcessor:
    def __init__(self, roi_path=CLOUD_ROI, installation_path=None, database=live_state.LIVE_DB, fps=5.0,
                 latest=ROOT / "results/live/latest.jpg", beat_every=1.0):
        self.roi_path = Path(roi_path)
        self.installation_path = Path(installation_path or default_installation())
        self.database, self.latest, self.beat_every = database, Path(latest), beat_every
        self.interval = 1.0 / fps
        self.lock = Lock()
        self.holder = None
        self.next_at = 0.0
        self.processed = 0
        self.received = 0
        self.last_error = None
        self.last_result = None
        self.last_frame_at = None
        self.last_raw = None
        self.preview_at = None

    def ready(self):
        return self.roi_path.is_file() and self.installation_path.is_file()

    def ensure(self):
        if self.holder is None:
            if not self.ready():
                raise ValueError("ROI와 설치 설정이 아직 없습니다. 관리 화면에서 올리세요.")
            self.holder = DetectorHolder(self.roi_path, self.installation_path, self.database,
                                         latest=self.latest, beat_every=self.beat_every)
        return self.holder

    def submit(self, frame, client, now=None):
        """WebRTC 콜백 스레드에서 호출된다. 초당 fps장만 판정하고 나머지는 버린다."""
        now = time.monotonic() if now is None else now
        with self.lock:
            self.received += 1
            if now < self.next_at:
                return None
            self.next_at = now + self.interval
        if not self.ready():
            # 설치 전에도 프레임은 남겨 둬야 관리 화면에서 칸을 확인하고 현재 프레임으로 설치할 수 있다.
            self.last_raw, self.last_frame_at = frame, time.time()
            self.save_preview(frame, now)
            self.last_error = "ROI와 설치 설정이 아직 없습니다. 관리 화면에서 설치하세요."
            return None
        try:
            result = self.ensure().process(frame, client)
        except (ValueError, KeyError, OSError, cv2.error) as error:
            self.last_error = str(error)
            return None
        self.processed += 1
        self.last_raw = frame
        self.last_error = None
        self.last_result = result
        self.last_frame_at = time.time()
        return result

    def install(self, roi_bytes, installation_bytes):
        """관리 화면에서 올린 ROI·설치 설정을 검사한 뒤 원자적으로 교체한다. 수신 중이면 다음 프레임부터 적용."""
        check_documents(roi_bytes, installation_bytes)
        for path, data in ((self.roi_path, roi_bytes), (self.installation_path, installation_bytes)):
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_bytes(data)
            os.replace(temporary, path)
        # 같은 초 안에 두 번 올려도 다시 불러오도록 수정 시각을 확실히 바꾼다.
        stamp = time.time_ns()
        for path in (self.roi_path, self.installation_path):
            os.utime(path, ns=(stamp, stamp))
        self.reload()

    def save_preview(self, frame, now):
        if self.preview_at is not None and now - self.preview_at < 1:
            return
        encoded, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if encoded:
            self.latest.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.latest.with_name("latest.tmp.jpg")
            temporary.write_bytes(image.tobytes())
            os.replace(temporary, self.latest)
            self.preview_at = now

    def reload(self):
        with self.lock:
            if self.holder is not None:
                self.holder.loaded = None

    def current_frame(self):
        """설치에 쓸 프레임: 마지막으로 판정한 원본 프레임, 없으면 저장된 JPEG."""
        if self.last_raw is not None:
            return self.last_raw
        data = self.latest_jpeg()
        if data is None:
            return None
        return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)

    def roi(self):
        return load_roi(self.roi_path) if self.roi_path.is_file() else None

    def install_from_frame(self, states, reference_slots):
        """노트북 없이 서버의 현재 프레임으로 처음 상태·기준 칸을 저장하고 다음 프레임부터 판정한다."""
        roi = self.roi()
        if roi is None:
            raise ValueError("ROI가 없습니다. 먼저 ROI JSON을 올리세요.")
        frame = self.current_frame()
        if frame is None:
            raise ValueError("아직 받은 프레임이 없습니다. 카메라 화면에서 송출을 켜세요.")
        self.installation_path.parent.mkdir(parents=True, exist_ok=True)
        configuration = install(roi, frame, states, list(reference_slots), self.installation_path, replace=True)
        stamp = time.time_ns()
        os.utime(self.installation_path, ns=(stamp, stamp))
        self.reload()
        return configuration

    def overlay_jpeg(self):
        """현재 프레임 위에 ROI와 최근 판정 상태를 그린 JPEG(운영자 확인용)."""
        frame, roi = self.current_frame(), self.roi()
        if frame is None:
            return None
        image = frame.copy()
        polygons = []
        if roi is not None:
            try:
                camera_scale(roi, image)
                polygons = scaled_polygons(roi, (image.shape[1], image.shape[0]))
            except ValueError:
                cv2.putText(image, "ROI/CAMERA ASPECT MISMATCH", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.1,
                            (0, 0, 255), 3)
            slots = (self.last_result or {}).get("slots", {})
            colors = {"free": (80, 200, 80), "occupied": (60, 60, 230), "unknown": (0, 200, 230)}
            for slot, polygon in zip(roi["slots"], polygons):
                points = np.asarray(polygon, dtype=np.int32)
                state = slots.get(slot["slot_id"], {}).get("state", "unknown")
                cv2.polylines(image, [points], True, colors[state], 3)
                x, y = points.min(axis=0)
                cv2.putText(image, slot["slot_id"], (int(x) + 4, int(y) + 24), cv2.FONT_HERSHEY_SIMPLEX, .8,
                            colors[state], 2)
        encoded, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
        return data.tobytes() if encoded else None

    def latest_jpeg(self):
        return self.latest.read_bytes() if self.latest.is_file() else None

    def summary(self):
        return {"ready": self.ready(), "received": self.received, "processed": self.processed,
                "last_error": self.last_error, "last_frame_at": self.last_frame_at,
                "slots": (self.last_result or {}).get("slots", {})}
