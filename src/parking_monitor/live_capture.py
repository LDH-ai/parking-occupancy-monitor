"""Local VDO.Ninja receiver and authenticated dashboard status export."""

import argparse
import base64
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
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
            self.send_json(200, self.server.detector.process(decode_frame(data["frame"]), client))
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
            install(load_roi(args.roi), read_frame(args.video, args.frame), states, args.reference_slot, args.output)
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
            installation = json.loads(args.installation.read_text(encoding="utf-8-sig"))
            detector = LiveDetector(load_roi(args.roi), installation, args.database)
            run_server(args.port, CaptureHandler, detector=detector, source=source)
        else:
            token = setting("PARKING_STATUS_TOKEN")
            if not isinstance(token, str) or len(token) < 32:
                raise ValueError("PARKING_STATUS_TOKEN에 32자 이상의 접근 토큰을 설정하세요.")
            run_server(args.port, StatusHandler, database=args.database, authorization=f"Bearer {token}".encode())
    except (ValueError, OSError, OverflowError, sqlite3.Error, cv2.error) as error:
        parser.exit(1, f"오류: {error}\n")


if __name__ == "__main__":
    main()
