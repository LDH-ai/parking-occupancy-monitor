"""정규화 패치에서 특징 5종(P·L·E·S와 H용 통계)과 움직임 비율을 계산한다.

모든 특징은 원근 정규화한 칸 패치(geometry.PATCH)에서 계산한다. 값의 비교·정규화는 online.py에서 기준 칸으로 한다.
"""

import cv2
import numpy as np

from .geometry import PATCH, homography

HSV_BINS = (8, 4)     # H 8 x S 4
LBP_BINS = 10         # 균일 LBP(P=8, R=1)
MOTION_LEVEL = 20     # 이전 표본과의 흑백 차가 이 값 이상이면 움직인 픽셀

# 균일 LBP 표: 0~8번(전이 2회 이하 패턴의 1 개수), 9번(그 외)
_UNIFORM = np.full(256, 9, np.uint8)
for _code in range(256):
    _bits = [(_code >> i) & 1 for i in range(8)]
    if sum(_bits[i] != _bits[(i + 1) % 8] for i in range(8)) <= 2:
        _UNIFORM[_code] = sum(_bits)


def warp(frame, matrix, patch=PATCH):
    return cv2.warpPerspective(frame, matrix, patch, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def line_mask(gray):
    """칸 테두리 근처의 밝은 긴 직선(주차선 도색). True=제외할 픽셀."""
    h, w = gray.shape
    bright = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, 15, -12)
    horizontal = cv2.morphologyEx(bright, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (w // 3, 1)))
    vertical = cv2.morphologyEx(bright, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, h // 3)))
    lines = (horizontal | vertical) > 0
    band = np.zeros_like(lines)
    by, bx = max(1, h // 4), max(1, w // 4)
    band[:by], band[-by:], band[:, :bx], band[:, -bx:] = True, True, True, True
    lines &= band
    return cv2.dilate(lines.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0


def lbp_codes(gray):
    g = gray.astype(np.int16)
    center = g[1:-1, 1:-1]
    code = np.zeros(center.shape, np.uint8)
    offsets = [(-1, -1), (-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1)]
    for bit, (dy, dx) in enumerate(offsets):
        neighbour = g[1 + dy:g.shape[0] - 1 + dy, 1 + dx:g.shape[1] - 1 + dx]
        code |= ((neighbour >= center).astype(np.uint8) << bit)
    return _UNIFORM[code]


def patch_features(patch_bgr):
    """패치 하나의 특징. 반환: dict(P, L, E, S, mean, std, hsv(32), lbp(10), line_fraction)."""
    gray = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    binary = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 11, 5)
    binary = cv2.dilate(cv2.medianBlur(binary, 3), np.ones((3, 3), np.uint8))
    p = float(np.count_nonzero(binary)) / binary.size
    lap = float(np.abs(cv2.Laplacian(blur, cv2.CV_32F, ksize=1)).mean())
    edges = float(np.count_nonzero(cv2.Canny(blur, 50, 150))) / blur.size
    hsv = cv2.cvtColor(patch_bgr, cv2.COLOR_BGR2HSV)
    s = float((hsv[..., 1].std() + hsv[..., 2].std()) / 2)
    lines = line_mask(gray)
    keep = ~lines
    if keep.sum() < 0.3 * keep.size:      # 선으로 판정된 면적이 지나치게 크면 마스크를 쓰지 않는다
        keep = np.ones_like(keep)
    hist = cv2.calcHist([hsv], [0, 1], keep.astype(np.uint8) * 255, list(HSV_BINS), [0, 180, 0, 256]).ravel()
    hist /= max(hist.sum(), 1)
    codes = lbp_codes(gray)
    lbp = np.bincount(codes[keep[1:-1, 1:-1]], minlength=LBP_BINS).astype(np.float32)
    lbp /= max(lbp.sum(), 1)
    values = gray[keep]
    return {"P": p, "L": lap, "E": edges, "S": s, "mean": float(values.mean()), "std": float(values.std()),
            "hsv": hist.astype(np.float32), "lbp": lbp, "line_fraction": float(lines.mean())}


def frame_features(frame, cells, shift=np.zeros(2), scale=(1.0, 1.0), margin=0.05, previous=None):
    """한 프레임의 모든 칸 특징과 흑백 패치(다음 표본의 움직임 계산용)."""
    rows, grays = [], []
    for index, cell in enumerate(cells):
        matrix = homography(cell.vertices + shift, scale, margin)
        patch = warp(frame, matrix)
        feature = patch_features(patch)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        if previous is not None:
            feature["motion"] = float(np.mean(cv2.absdiff(gray, previous[index]) >= MOTION_LEVEL))
        else:
            feature["motion"] = 0.0
        rows.append(feature)
        grays.append(gray)
    return rows, grays
