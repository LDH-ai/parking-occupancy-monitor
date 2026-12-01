"""제안서 항목 캐시: 열화 조건(해상도 75·50%, 흐림, 가우시안 잡음, 한 요인씩)과 픽셀 비율 형태학 변형(미적용·열림·닫힘).

영상을 한 번 디코딩하며 모든 조건을 함께 계산한다. 표본 프레임은 기준 캐시와 같다(0.2초 간격 + 라벨 프레임).
- 열화: 조건마다 특징 전체(P·L·E·S·H 통계)를 다시 계산한다. 해상도 조건은 프레임을 줄이고 ROI도 같은 배율로 줄인다.
  잡음은 프레임 번호로 시드를 고정한다(난수 시드 = 1000 + frame_id).
- 형태학: 원본 프레임에서 P만 형태학을 바꿔 다시 계산하고, 나머지 특징은 기준 캐시 값을 그대로 복사한다.
"""

import json
from pathlib import Path

import cv2
import numpy as np

from .cache import SCALARS, SCHOOL_START, STEP_S, label_frames
from .features import frame_features, warp
from .geometry import homography, load_views

DEGRADATIONS = {
    "res75": {"scale": 0.75}, "res50": {"scale": 0.50},
    "blur_s1.5": {"blur": 1.5}, "blur_s3": {"blur": 3.0},
    "noise_s5": {"noise": 5.0}, "noise_s10": {"noise": 10.0},
}
MORPHOLOGY = ("none", "open", "close")   # 기준(dilate)은 기존 캐시


def degrade(frame, spec, frame_id):
    if "scale" in spec:
        h, w = frame.shape[:2]
        return cv2.resize(frame, (int(round(w * spec["scale"])), int(round(h * spec["scale"]))),
                          interpolation=cv2.INTER_AREA)
    if "blur" in spec:
        return cv2.GaussianBlur(frame, (0, 0), spec["blur"])
    rng = np.random.default_rng(1000 + frame_id)
    noisy = frame.astype(np.float32) + rng.normal(0, spec["noise"], frame.shape)
    return np.clip(noisy, 0, 255).astype(np.uint8)


def pixel_ratio(patch_bgr, morphology):
    """features.patch_features의 P와 같은 처리에서 형태학만 바꾼다."""
    gray = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    binary = cv2.medianBlur(cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 11, 5), 3)
    kernel = np.ones((3, 3), np.uint8)
    if morphology == "open":
        binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
    elif morphology == "close":
        binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
    elif morphology == "dilate":
        binary = cv2.dilate(binary, kernel)
    return float(np.count_nonzero(binary)) / binary.size


def cache_conditions(view, video_id, path, base_cache, out_root):
    capture = cv2.VideoCapture(str(path))
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps * STEP_S)))
    labelled = label_frames().get(video_id, set())
    start = SCHOOL_START if view.keyframe_shift is not None else 0
    last = int(view.keyframe_shift[0][-1]) if view.keyframe_shift is not None else None
    store = {name: {"scalars": [], "hsv": [], "lbp": [], "previous": None} for name in DEGRADATIONS}
    morph = {name: [] for name in MORPHOLOGY}
    ids = []
    index = -1
    while capture.grab():
        index += 1
        if index < start or (last is not None and index > last):
            continue
        if index % step and index not in labelled:
            continue
        ok, frame = capture.retrieve()
        if not ok:
            break
        ids.append(index)
        shift = view.shift_at(index)
        for name, spec in DEGRADATIONS.items():
            image = degrade(frame, spec, index)
            scale = (image.shape[1] / frame.shape[1], image.shape[0] / frame.shape[0])
            rows, grays = frame_features(image, view.cells, shift, scale, 0.05, store[name]["previous"])
            store[name]["previous"] = grays
            store[name]["scalars"].append([[row[key] for key in SCALARS] for row in rows])
            store[name]["hsv"].append([row["hsv"] for row in rows])
            store[name]["lbp"].append([row["lbp"] for row in rows])
        patches = [warp(frame, homography(cell.vertices + shift, (1.0, 1.0), 0.05)) for cell in view.cells]
        for name in MORPHOLOGY:
            morph[name].append([pixel_ratio(patch, name) for patch in patches])
    capture.release()
    base = dict(np.load(Path(base_cache) / f"{video_id}.npz", allow_pickle=False))
    if not np.array_equal(base["frame_ids"], np.array(ids)):
        raise ValueError(f"기준 캐시와 표본 프레임이 다릅니다: {video_id}")
    meta = {k: base[k] for k in ("frame_ids", "times", "fps", "cell_ids", "roles", "low")}
    for name, entry in store.items():
        folder = Path(out_root) / "degradation" / "cache" / name
        folder.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(folder / f"{video_id}.npz", **meta, scalars=np.array(entry["scalars"], np.float32),
                            hsv=np.array(entry["hsv"], np.float16), lbp=np.array(entry["lbp"], np.float16))
    for name, values in morph.items():
        folder = Path(out_root) / "morphology" / "cache" / name
        folder.mkdir(parents=True, exist_ok=True)
        scalars = base["scalars"].copy()
        scalars[:, :, 0] = np.array(values, np.float32)
        np.savez_compressed(folder / f"{video_id}.npz", **meta, scalars=scalars, hsv=base["hsv"], lbp=base["lbp"])
    return video_id


def run(base_cache, out_root, views_filter, workers=6):
    from concurrent.futures import ProcessPoolExecutor
    views = load_views()
    base_meta = json.loads((Path(base_cache) / "cache_meta.json").read_text(encoding="utf-8"))
    jobs = []
    for view_id in views_filter:
        for video_id, path in views[view_id].videos.items():
            done = all((Path(out_root) / "degradation" / "cache" / n / f"{video_id}.npz").exists() for n in DEGRADATIONS) \
                and all((Path(out_root) / "morphology" / "cache" / n / f"{video_id}.npz").exists() for n in MORPHOLOGY)
            if not done:   # 체크포인트: 끝난 영상은 건너뛴다
                jobs.append((views[view_id], video_id, path))
    for kind, names in (("degradation", DEGRADATIONS), ("morphology", MORPHOLOGY)):
        for name in names:
            folder = Path(out_root) / kind / "cache" / name
            folder.mkdir(parents=True, exist_ok=True)
            meta = dict(base_meta, condition=name, kind=kind,
                        spec=DEGRADATIONS.get(name, {"morphology": name}))
            (folder / "cache_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(cache_conditions, view, video_id, path, base_cache, out_root) for view, video_id, path in jobs]
        for future in futures:
            print(future.result(), flush=True)
