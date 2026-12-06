"""시연 설치 화면: ROI 지정 → 칸별 처음 상태 → 빈 기준 칸 선택 → 저장(재보정 겸용).

OpenCV 창 하나에서 세 단계를 키로 오간다. 저장하면 ROI JSON과 설치 설정(저장 기준값·칸별 사건 기준점)을
함께 쓰고, 실행 중인 `live_capture capture`가 파일 변경을 감지해 새 설정으로 다시 시작한다.

- 1: ROI 단계. 칸마다 네 꼭짓점 클릭(왼쪽 위→오른쪽 위→오른쪽 아래→왼쪽 아래), U/오른쪽 클릭 되돌리기, D 마지막 칸 삭제
- 2: 처음 상태 단계. 칸을 클릭할 때마다 빈자리(초록) ↔점유(빨강). 회색은 아직 미지정
- 3: 기준 칸 단계. 지금 확실히 빈 칸을 클릭해 기준(REF)으로 지정·해제. 빈자리로 지정한 칸만 가능
- S: 저장, Q/ESC: 종료(저장 안 한 변경이 있으면 한 번 더 눌러야 종료)

모든 칸의 처음 상태를 사람이 눈으로 확인해 지정해야 저장된다. 칸별 정답 임계값은 쓰지 않는다.
"""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import time

import cv2
import numpy as np

from . import live_state
from .live_detector import install
from .roi import load_roi, read_frame, save_roi, scaled_polygons, validate_roi
from .roi_editor import EditorState

ROOT = live_state.ROOT
LATEST_FRAME = ROOT / "results/live/latest.jpg"
COLORS = {"free": (60, 180, 75), "occupied": (40, 40, 220), None: (150, 150, 150)}
STEPS = {"roi": "1 ROI", "state": "2 INITIAL STATE", "reference": "3 REFERENCE (empty bay)"}


def load_frame(image=None, video=None, frame_id=0):
    if video is not None:
        return read_frame(video, frame_id)
    path = Path(image) if image is not None else LATEST_FRAME
    # cv2.imread는 Windows 한글 경로를 열지 못하므로 바이트로 읽어 디코딩한다.
    frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR) if path.is_file() else None
    if frame is None:
        raise ValueError(f"설치 화면에 쓸 프레임을 읽을 수 없습니다: {path}. "
                         "수신(capture)을 먼저 실행하거나 --image/--video를 지정하세요.")
    return frame


class SetupState:
    """창과 분리된 설치 화면 상태(테스트 가능)."""

    def __init__(self, frame, roi=None, states=None, references=None):
        size = [frame.shape[1], frame.shape[0]]
        if roi is None:
            roi = {"schema_version": 1, "status": "live_setup_roi", "reference_size": size,
                   "source": {"video_id": "live_camera", "annotation_frame": "setup"}, "slots": []}
        else:
            width, height = roi["reference_size"]
            if abs(width / height - size[0] / size[1]) > 0.01:
                raise ValueError("기존 ROI와 현재 카메라 화면의 가로세로 비율이 다릅니다. --edit-roi로 다시 그리세요.")
            if [width, height] != size:  # 같은 비율이면 현재 해상도로 맞춘다.
                roi = deepcopy(roi)
                roi["slots"] = [{**slot, "vertices": polygon.tolist()} for slot, polygon in
                                zip(roi["slots"], scaled_polygons(roi, size))]
                roi["reference_size"] = size
        self.frame = frame
        self.editor = EditorState(roi, zone="A", prefix="A")
        self.editor.dirty = False
        self.original_hash = live_state.roi_identity(roi) if roi["slots"] else None
        self.states = dict(states or {})
        self.references = list(references or [])
        self.step = "roi"
        self.dirty = False

    @property
    def roi(self):
        return self.editor.document

    def slot_ids(self):
        return [slot["slot_id"] for slot in self.roi["slots"]]

    def slot_at(self, x, y):
        for slot in self.roi["slots"]:
            polygon = np.asarray(slot["vertices"], dtype=np.float32)
            if cv2.pointPolygonTest(polygon, (float(x), float(y)), False) >= 0:
                return slot["slot_id"]
        return None

    def click(self, x, y):
        if self.step == "roi":
            self.editor.add_point(x, y)
            self.dirty = True
            return
        slot = self.slot_at(x, y)
        if slot is None:
            return
        if self.step == "state":
            self.states[slot] = "occupied" if self.states.get(slot) == "free" else "free"
            if self.states[slot] != "free" and slot in self.references:
                self.references.remove(slot)
        else:
            if slot in self.references:
                self.references.remove(slot)
            elif self.states.get(slot) == "free":
                self.references.append(slot)
            else:
                raise ValueError(f"{slot} is not marked empty. Mark it empty in step 2 first")
        self.dirty = True

    def missing(self):
        ids = self.slot_ids()
        problems = []
        if not ids:
            problems.append("draw at least one bay")
        if self.editor.pending:
            problems.append("finish the pending bay (4 corners) or press D")
        unset = [slot for slot in ids if self.states.get(slot) not in ("free", "occupied")]
        if unset:
            problems.append("set initial state: " + ",".join(unset[:6]) + ("..." if len(unset) > 6 else ""))
        if not [slot for slot in self.references if slot in ids]:
            problems.append("pick at least one empty reference bay")
        return problems

    def save(self, roi_path, installation_path):
        problems = self.missing()
        if problems:
            raise ValueError("Cannot save: " + "; ".join(problems))
        roi_path, installation_path = Path(roi_path), Path(installation_path)
        ids = self.slot_ids()
        document = deepcopy(self.roi)
        document["status"] = "live_setup_roi"
        document.setdefault("source", {})["annotation_frame"] = time.strftime("%Y-%m-%d %H:%M:%S")
        validate_roi(document)
        current = live_state.roi_identity(document)
        if not roi_path.exists() or current != self.original_hash:
            if roi_path.exists():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                shutil.copy2(roi_path, roi_path.with_name(f"{roi_path.stem}.{stamp}{roi_path.suffix}"))
            save_roi(roi_path, document)
            self.original_hash = current
        states = {slot: self.states[slot] for slot in ids}
        references = [slot for slot in self.references if slot in ids]
        install(load_roi(roi_path), self.frame, states, references, installation_path, replace=True)
        self.editor.dirty = False
        self.dirty = False
        return {"roi": str(roi_path), "installation": str(installation_path), "slots": len(ids),
                "free": sum(state == "free" for state in states.values()), "reference_slots": references}

    def render(self):
        image = self.frame.copy()
        overlay = image.copy()
        for slot in self.roi["slots"]:
            polygon = np.asarray(slot["vertices"], dtype=np.int32)
            state = self.states.get(slot["slot_id"]) if self.step != "roi" else None
            color = COLORS.get(state, COLORS[None]) if self.step != "roi" else (0, 220, 255)
            cv2.fillPoly(overlay, [polygon], color)
        image = cv2.addWeighted(overlay, 0.3, image, 0.7, 0)
        for slot in self.roi["slots"]:
            polygon = np.asarray(slot["vertices"], dtype=np.int32)
            reference = slot["slot_id"] in self.references
            color = (255, 255, 255) if reference else (0, 220, 255)
            cv2.polylines(image, [polygon], True, color, 4 if reference else 2)
            label = slot["slot_id"] + (" REF" if reference else "")
            center = tuple(np.mean(polygon, axis=0).astype(int))
            cv2.putText(image, label, center, cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 0, 0), 4)
            cv2.putText(image, label, center, cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1)
        if self.editor.pending:
            points = np.array(self.editor.pending, dtype=np.int32)
            cv2.polylines(image, [points], False, (255, 150, 0), 2)
            for point in points:
                cv2.circle(image, tuple(point), 5, (255, 150, 0), -1)
        return image


def previous_choices(roi, installation_path, database):
    """재보정 시 직전 선택을 불러온다: 기준 칸은 직전 설치값, 처음 상태는 지금 수신 중인 판정(신선할 때만)."""
    if roi is None:
        return {}, []
    identity = live_state.roi_identity(roi)
    references, states = [], {}
    path = Path(installation_path)
    if path.is_file():
        try:
            saved = json.loads(path.read_text(encoding="utf-8-sig"))
            if saved.get("roi_hash") == identity:
                references = list(saved.get("reference_slots", []))
                states = dict(saved.get("initial_states", {}))
        except (ValueError, OSError):
            pass
    try:
        status = live_state.read(database)
    except Exception:  # noqa: BLE001 - 읽기 실패 시 직전 설치값만 쓴다.
        status = None
    if status and status["roi_hash"] == identity and 0 <= time.time() - status["observed"] <= live_state.STALE_AFTER:
        states = {slot: item["state"] for slot, item in status["slots"].items() if item["state"] in ("free", "occupied")}
    references = [slot for slot in references if states.get(slot) == "free"]
    return states, references


def run_setup(roi_path, installation_path, image=None, video=None, frame_id=0, database=live_state.LIVE_DB,
              edit_roi=False):
    frame = load_frame(image, video, frame_id)
    roi = load_roi(roi_path) if Path(roi_path).exists() else None
    states, references = previous_choices(roi, installation_path, database)
    state = SetupState(frame, None if edit_roi else roi, states, references)
    if roi is not None and not edit_roi:
        state.step = "state"
    size = state.roi["reference_size"]
    scale = min(1.0, 1280 / size[0], 700 / size[1])
    dw, dh = round(size[0] * scale), round(size[1] * scale)
    header = 104
    title = "Parking demo setup"
    message = ("Recalibration: check every bay's colour against the scene, then S" if roi is not None and not edit_roi
               else "Step 1: click four corners around each bay")
    quit_armed = False
    saved = None
    cv2.namedWindow(title, cv2.WINDOW_AUTOSIZE)

    def mouse(event, x, y, flags, userdata):
        nonlocal message, quit_armed
        try:
            if event == cv2.EVENT_LBUTTONDOWN and 0 <= x < dw and header <= y < dh + header:
                state.click(min(size[0] - 1, int(x * size[0] / dw)), min(size[1] - 1, int((y - header) * size[1] / dh)))
                quit_armed = False
                message = "OK"
            elif event == cv2.EVENT_RBUTTONDOWN and state.step == "roi":
                state.editor.undo()
        except ValueError as error:
            message = str(error)

    cv2.setMouseCallback(title, mouse)
    try:
        while True:
            canvas = np.zeros((dh + header, dw, 3), dtype=np.uint8)
            canvas[header:] = cv2.resize(state.render(), (dw, dh))
            free = sum(state.states.get(slot) == "free" for slot in state.slot_ids())
            problems = state.missing()
            lines = [f"[{STEPS[state.step]}]  bays {len(state.slot_ids())} | marked empty {free} | "
                     f"reference {','.join(state.references) or '-'} | {'UNSAVED' if state.dirty else 'saved'}",
                     "Keys 1 ROI / 2 state (click toggles green empty <-> red occupied) / 3 reference | "
                     "U undo D delete S save Q quit",
                     "To save: " + ("ready" if not problems else problems[0]), message]
            for i, text in enumerate(lines):
                alert = i == 3 and text.startswith(("Cannot", "REJECTED", "A0", "Finish")) or "not marked" in text
                cv2.putText(canvas, text, (8, 20 + i * 24), cv2.FONT_HERSHEY_SIMPLEX, .48,
                            (80, 80, 255) if alert else (230, 230, 230), 1)
            cv2.imshow(title, canvas)
            key = cv2.waitKey(30) & 0xFF
            if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                break
            try:
                if key in (ord("1"), ord("2"), ord("3")):
                    if key != ord("1") and state.editor.pending:
                        raise ValueError("Finish four corners or press D before leaving step 1")
                    state.step = {ord("1"): "roi", ord("2"): "state", ord("3"): "reference"}[key]
                    message = {"roi": "Click four corners per bay", "state": "Click bays to set what you SEE now",
                               "reference": "Click one or more bays that are surely empty"}[state.step]
                elif key in (ord("u"), ord("U")) and state.step == "roi":
                    state.editor.undo()
                elif key in (ord("d"), ord("D")) and state.step == "roi":
                    state.editor.delete_last()
                    state.dirty = True
                elif key in (ord("s"), ord("S")):
                    saved = state.save(roi_path, installation_path)
                    message = f"Saved {saved['slots']} bays. Running capture reloads automatically."
                    quit_armed = False
                elif key in (27, ord("q"), ord("Q")):
                    if (state.dirty or state.editor.dirty) and not quit_armed:
                        message = "Unsaved changes: S saves, Q/ESC again discards"
                        quit_armed = True
                    else:
                        break
            except (ValueError, OSError) as error:
                message = str(error)
    finally:
        cv2.destroyWindow(title)
    return saved or {"saved": False}
