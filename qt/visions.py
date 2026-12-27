"""本地视觉模型：NanoDet-Plus（人体检测）+ MediaPipe FaceLandmarker（头姿）。

模型位置：
  models/nanodet/nanodet.onnx + nanodet_ref.py
  models/face/face_landmarker.task
依赖：lib_asr（mediapipe 0.10.x）与 lib（opencv/numpy）。
模型不存在或依赖缺失时，调用方应退回 OpenCV 特征，不抛异常。
"""
import importlib.util
import os
import sys

import numpy as np
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if getattr(sys, "frozen", False):
    _ROOT = getattr(sys, "_MEIPASS", _ROOT)
ASR_LIB = os.path.join(_ROOT, "lib_asr")
NANO_DIR = os.path.join(_ROOT, "models", "nanodet")
FACE_MODEL = os.path.join(_ROOT, "models", "face", "face_landmarker.task")

_nano = None
_face = None
_fail = set()
_MODEL_LOCK = threading.Lock()   # MediaPipe/ONNX 非线程安全，必须串行


def _path():
    if os.path.isdir(ASR_LIB) and ASR_LIB not in sys.path:
        sys.path.insert(0, ASR_LIB)


class NanoDetPeople:
    """NanoDet-Plus-416 人体检测（onnxruntime 解码，只取 person 类）。"""

    IMG = 416
    STRIDES = (8, 16, 32)
    REG_MAX = 7

    def __init__(self):
        _path()
        import onnxruntime as ort
        model = os.path.join(NANO_DIR, "nanodet.onnx")
        if not os.path.isfile(model):
            raise FileNotFoundError("缺少 NanoDet 模型")
        so = ort.SessionOptions()
        so.log_severity_level = 4
        self.sess = ort.InferenceSession(model, sess_options=so,
                                         providers=["CPUExecutionProvider"])
        self.in_name = self.sess.get_inputs()[0].name
        self.mean = np.array([103.53, 116.28, 123.675], dtype=np.float32)
        self.std = np.array([57.375, 57.12, 58.395], dtype=np.float32)
        self.project = np.arange(self.REG_MAX + 1, dtype=np.float32)

    def detect(self, bgr):
        """返回 [(x1,y1,x2,y2,score)]（原图坐标）。"""
        import cv2
        with _MODEL_LOCK:
            return self._detect_unlocked(bgr)

    def _detect_unlocked(self, bgr):
        import cv2
        H, W = bgr.shape[:2]
        img = cv2.resize(bgr, (self.IMG, self.IMG)).astype(np.float32)
        img = (img - self.mean) / self.std
        blob = np.ascontiguousarray(img.transpose(2, 0, 1)[None])
        outs = self.sess.run(None, {self.in_name: blob})
        cls_list, reg_list = outs[:3], outs[3:]
        boxes, scores = [], []
        for s, cls, reg in zip(self.STRIDES, cls_list, reg_list):
            cls = cls[0]                       # [N,80]
            reg = reg[0].reshape(-1, 4, self.REG_MAX + 1)
            exp = np.exp(reg - reg.max(axis=2, keepdims=True))
            prob = exp / exp.sum(axis=2, keepdims=True)
            dist = prob.dot(self.project) * s  # [N,4]
            f = self.IMG // s
            gy, gx = np.mgrid[0:f, 0:f]
            cx = (gx.reshape(-1) * s + 0.5 * (s - 1))
            cy = (gy.reshape(-1) * s + 0.5 * (s - 1))
            x1 = cx - dist[:, 0]
            y1 = cy - dist[:, 1]
            x2 = cx + dist[:, 2]
            y2 = cy + dist[:, 3]
            sc = cls                          # 模型输出已是概率
            labels = np.argmax(sc, axis=1)
            conf = np.max(sc, axis=1)
            keep = (labels == 0) & (conf >= 0.35)
            if np.any(keep):
                boxes.append(np.stack([x1[keep], y1[keep], x2[keep], y2[keep]], axis=1))
                scores.append(conf[keep])
        if not boxes:
            return []
        boxes = np.concatenate(boxes, axis=0)
        scores = np.concatenate(scores, axis=0)
        idx = cv2.dnn.NMSBoxes([[float(b[0]), float(b[1]),
                                 float(b[2] - b[0]), float(b[3] - b[1])] for b in boxes],
                               [float(c) for c in scores], 0.35, 0.6)
        people = []
        for i in np.array(idx).reshape(-1):
            b = boxes[i]
            people.append((float(b[0]) * W / self.IMG, float(b[1]) * H / self.IMG,
                           float(b[2]) * W / self.IMG, float(b[3]) * H / self.IMG,
                           float(scores[i])))
        return people


class FaceMesh:
    """MediaPipe FaceLandmarker：从一张 ROI 估 pitch/yaw 代理。"""

    def __init__(self):
        _path()
        if not os.path.isfile(FACE_MODEL):
            raise FileNotFoundError("缺少 FaceLandmarker 模型")
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision
        base = mp_python.BaseOptions(model_asset_path=FACE_MODEL)
        opts = vision.FaceLandmarkerOptions(
            base_options=base, running_mode=vision.RunningMode.IMAGE,
            num_faces=1, min_face_detection_confidence=0.4)
        self.landmarker = vision.FaceLandmarker.create_from_options(opts)
        self._mp = mp

    def features(self, bgr):
        """返回 {pitch, yaw}（鼻尖相对双眼的归一化偏移，单位约等于度）。"""
        with _MODEL_LOCK:
            return self._features_unlocked(bgr)

    def _features_unlocked(self, bgr):
        rgb = bgr[:, :, ::-1]
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB,
                             data=np.ascontiguousarray(rgb))
        res = self.landmarker.detect(img)
        if not res.face_landmarks:
            return None
        lm = res.face_landmarks[0]
        # 468 点：33/133 左右眼角，1 鼻尖，152 下巴
        lx, ly = lm[33].x, lm[33].y
        rx, ry = lm[133].x, lm[133].y
        nx, ny = lm[1].x, lm[1].y
        eye_mid_x = (lx + rx) / 2.0
        eye_mid_y = (ly + ry) / 2.0
        face_h = max(0.05, abs(lm[152].y - eye_mid_y))
        yaw = (nx - eye_mid_x) / max(0.05, abs(rx - lx)) * 45.0
        pitch = (ny - eye_mid_y) / face_h * 45.0
        return {"pitch": round(pitch, 1), "yaw": round(yaw, 1)}


def people_detector():
    global _nano
    if _nano is None and "nano" not in _fail:
        try:
            import core
            if not bool(core.state_get("检测_NanoDet", False)):
                _fail.add("nano")          # 默认关闭，避免 ONNX 原生库冲突
                return None
        except Exception:
            pass
        try:
            _nano = NanoDetPeople()
        except Exception:
            _fail.add("nano")
    return _nano


def face_mesh():
    global _face
    if _face is None and "face" not in _fail:
        try:
            import core
            if not bool(core.state_get("检测_FaceMesh", False)):
                _fail.add("face")          # 默认关闭，避免 MediaPipe 原生库冲突
                return None
        except Exception:
            pass
        try:
            _face = FaceMesh()
        except Exception:
            _fail.add("face")
    return _face


def available():
    return (os.path.isfile(os.path.join(NANO_DIR, "nanodet.onnx")),
            os.path.isfile(FACE_MODEL))
