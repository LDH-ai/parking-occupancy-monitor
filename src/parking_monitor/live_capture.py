"""Local VDO.Ninja receiver and authenticated dashboard status export."""

import argparse
import base64
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
import time
import tomllib
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

from . import live_state
from .live_detector import LiveDetector, install
from .roi import load_roi, read_frame


ROOT = live_state.ROOT
ROI = ROOT / "configs/dashboard_roi.json"
INSTALLATION = ROOT / "results/live/installation.json"
LATEST_FRAME = ROOT / "results/live/latest.jpg"
CAPTURE = ROOT / "dashboard/capture.html"
MAX_REQUEST = 6 * 1024 * 1024


def setting(key):
    path = ROOT / ".streamlit/secrets.toml"
    if key in os.environ:
        return os.environ[key]
    if path.is_file():
        return tomllib.loads(path.read_text(encoding="utf-8")).get(key, "")
    return ""


def decode_frame(data):
    prefix = "data:image/jpeg;base64,"
    if not isinstance(data, str) or not data.startswith(prefix):
        raise ValueError("JPEG 프레임이 필요합니다.")
    image = base64.b64decode(data[len(prefix):], validate=True)
    frame = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
    if frame is None or not (2 <= min(frame.shape[:2]) <= max(frame.shape[:2]) <= 1920):
        raise ValueError("수신 프레임의 크기를 확인하세요.")
    return frame


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_body(self, status, body, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.send_body(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(),
                       "application/json; charset=utf-8")


class CaptureHandler(LocalHandler):
    @property
    def host(self):
        return f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if self.headers.get("Host") != self.host:
            self.send_error(403)
        elif self.path == "/":
            self.send_body(200, CAPTURE.read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/source":
            self.send_json(200, {"url": self.server.source})
        else:
            self.send_error(404)

    def do_POST(self):
        if self.headers.get("Host") != self.host or self.headers.get("Origin") != f"http://{self.host}":
            self.send_error(403)
            return
        if self.path != "/frame":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST or self.headers.get_content_type() != "application/json":
                raise ValueError("유효한 프레임 요청이 필요합니다.")
            data = json.loads(self.rfile.read(length))
            client = data["client"]
            if not isinstance(client, str) or not 1 <= len(client) <= 80:
                raise ValueError("수신 탭을 다시 여세요.")
            self.send_json(200, self.server.holder.process(decode_frame(data["frame"]), client))
        except (KeyError, TypeError, ValueError, cv2.error) as error:
            self.send_json(400, {"error": str(error)})
        except sqlite3.Error:
            self.send_json(503, {"error": "SQLite에 기록할 수 없습니다."})


class StatusHandler(LocalHandler):
    def do_GET(self):
        if self.path != "/status":
            self.send_error(404)
            return
        supplied = self.headers.get("Authorization", "").encode()
        if not compare_digest(supplied, self.server.authorization):
            self.send_error(403)
            return
        try:
            self.send_json(200, {"status": live_state.public_status(self.server.database)})
        except sqlite3.Error:
            self.send_json(503, {"error": "SQLite을 읽을 수 없습니다."})


class DetectorHolder:
    """검출기를 들고 있다가 설치 설정 파일이 바뀌면(재보정) 새 설정으로 바꾼다.

    - 1초마다 heartbeat를 써서 '검출 프로그램 중단'과 '영상 끊김'을 화면이 구분하게 한다.
    - 설치 화면이 현재 장면으로 재보정할 수 있도록 마지막 프레임을 노트북에만 저장한다(results/, Git 제외).
    """

    def __init__(self, roi_path, installation_path, database, latest=LATEST_FRAME, beat_every=1.0):
        self.roi_path, self.installation_path = Path(roi_path), Path(installation_path)
        self.database, self.latest = database, Path(latest)
        self.lock = Lock()
        self.saved_at = 0.0
        self.loaded = None
        self.detector = None
        self.load()
        self.stop = Event()
        if beat_every:
            Thread(target=self.heartbeat, args=(beat_every,), daemon=True).start()

    def signature(self):
        try:
            return tuple(path.stat().st_mtime_ns for path in (self.roi_path, self.installation_path))
        except FileNotFoundError:
            return None

    def load(self):
        signature = self.signature()
        if signature is None:
            self.detector = None
            self.loaded = None
            return
        installation = json.loads(self.installation_path.read_text(encoding="utf-8-sig"))
        self.detector = LiveDetector(load_roi(self.roi_path), installation, self.database)
        self.loaded = signature

    def heartbeat(self, every):
        while not self.stop.wait(every):
            try:
                live_state.beat(self.database, time.time())
            except sqlite3.Error:
                pass

    def process(self, frame, client):
        with self.lock:
            if self.signature() != self.loaded:
                self.load()
                if self.detector is not None:
                    print("설치 설정이 바뀌어 검출기를 다시 불러왔습니다.", flush=True)
            detector = self.detector
            if time.monotonic() - self.saved_at >= 1:
                self.save_frame(frame)
        if detector is None:
            return {"slots": {}, "setup_required": True}
        return detector.process(frame, client)

    def save_frame(self, frame):
        self.latest.parent.mkdir(parents=True, exist_ok=True)
        # cv2.imwrite는 Windows 한글 경로에서 실패하므로 메모리에서 인코딩해 쓴다.
        encoded, image = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
        if encoded:
            temporary = self.latest.with_name("latest.tmp.jpg")
            temporary.write_bytes(image.tobytes())
            os.replace(temporary, self.latest)
            self.saved_at = time.monotonic()


def run_server(port, handler, **settings):
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        vars(server).update(settings)
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install")
    setup.add_argument("video", type=Path, help="초기 상태가 확인된 설치 영상")
    setup.add_argument("--frame", type=int, default=0)
    setup.add_argument("--roi", type=Path, default=ROI)
    setup.add_argument("--states", type=Path, required=True, help="칸 ID와 free/occupied를 기록한 JSON")
    setup.add_argument("--reference-slot", action="append", required=True)
    setup.add_argument("--output", type=Path, default=INSTALLATION)
    setup.add_argument("--replace", action="store_true", help="재보정: 기존 설정을 사본으로 남기고 교체")
    screen = commands.add_parser("setup", help="마우스로 ROI·처음 상태·기준 칸을 지정하는 설치 화면")
    screen.add_argument("--image", type=Path, help="기본값: 수신 중 저장된 마지막 프레임 results/live/latest.jpg")
    screen.add_argument("--video", type=Path, help="수신 대신 영상 파일의 한 프레임 사용")
    screen.add_argument("--frame", type=int, default=0)
    screen.add_argument("--roi", type=Path, default=ROI)
    screen.add_argument("--installation", type=Path, default=INSTALLATION)
    screen.add_argument("--database", type=Path, default=live_state.LIVE_DB)
    screen.add_argument("--edit-roi", action="store_true", help="기존 ROI가 있어도 칸을 다시 그림")
    capture = commands.add_parser("capture")
    capture.add_argument("--roi", type=Path, default=ROI)
    capture.add_argument("--installation", type=Path, default=INSTALLATION)
    capture.add_argument("--database", type=Path, default=live_state.LIVE_DB)
    capture.add_argument("--port", type=int, default=8767)
    status = commands.add_parser("status")
    status.add_argument("--database", type=Path, default=live_state.LIVE_DB)
    status.add_argument("--port", type=int, default=8768)
    args = parser.parse_args()
    try:
        if args.command == "install":
            states = json.loads(args.states.read_text(encoding="utf-8-sig"))
            install(load_roi(args.roi), read_frame(args.video, args.frame), states, args.reference_slot, args.output,
                    replace=args.replace)
            print(f"설치 설정 저장 {args.output}")
        elif args.command == "capture":
            source = setting("PARKING_VIEW_URL")
            if not isinstance(source, str):
                raise ValueError("PARKING_VIEW_URL에 VDO.Ninja 단일 VIEW 주소를 설정하세요.")
            url = urlsplit(source)
            views = parse_qs(url.query).get("view", [])
            if (url.scheme != "https" or url.netloc != "vdo.ninja" or url.path not in ("/", "")
                    or len(views) != 1 or "," in views[0]):
                raise ValueError("PARKING_VIEW_URL에 VDO.Ninja 단일 VIEW 주소를 설정하세요.")
            holder = DetectorHolder(args.roi, args.installation, args.database)
            run_server(args.port, CaptureHandler, holder=holder, source=source)
        elif args.command == "setup":
            from .live_setup import run_setup
            result = run_setup(args.roi, args.installation, image=args.image, video=args.video,
                               frame_id=args.frame, database=args.database, edit_roi=args.edit_roi)
            print(json.dumps(result, ensure_ascii=False))
        else:
            token = setting("PARKING_STATUS_TOKEN")
            if not isinstance(token, str) or len(token) < 32:
                raise ValueError("PARKING_STATUS_TOKEN에 32자 이상의 접근 토큰을 설정하세요.")
            run_server(args.port, StatusHandler, database=args.database, authorization=f"Bearer {token}".encode())
    except (ValueError, OSError, OverflowError, sqlite3.Error, cv2.error) as error:
        parser.exit(1, f"오류: {error}\n")


if __name__ == "__main__":
    main()
