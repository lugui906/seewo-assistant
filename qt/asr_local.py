"""本地语音转文字：faster-whisper（离线，tiny 模型）。

模型放在 项目根/models/faster-whisper-tiny，依赖放在 lib_asr。
只在课堂检测开启「语音触发」时使用，CPU int8 推理。
"""
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if getattr(sys, "frozen", False):
    # PyInstaller onedir：数据文件解压在 _internal（sys._MEIPASS）
    _ROOT = getattr(sys, "_MEIPASS", _ROOT)
_ASR_LIB = os.path.join(_ROOT, "lib_asr")
MODEL_DIR = os.path.join(_ROOT, "models", "faster-whisper-tiny")

_MODEL = None


def _ensure_path():
    if os.path.isdir(_ASR_LIB) and _ASR_LIB not in sys.path:
        sys.path.insert(0, _ASR_LIB)


def available():
    return os.path.isdir(os.path.join(MODEL_DIR, "models--Systran--faster-whisper-tiny"))


def transcribe(samples, rate=16000, timeout_text=""):
    """把 -1~1 单声道浮点音频转成文字。失败返回 (None, 错误)。"""
    global _MODEL
    try:
        _ensure_path()
        from faster_whisper import WhisperModel
    except Exception as e:
        return None, "没有安装 faster-whisper：%s" % e
    if not available():
        return None, "没有找到本地语音模型"
    x = np.asarray(samples, dtype=np.float32)
    if x.size < rate * 0.3:
        return "", None
    try:
        if _MODEL is None:
            # 用 HF 缓存布局加载：模型 id + download_root，离线只用本地文件
            _MODEL = WhisperModel("tiny", device="cpu", compute_type="int8",
                                  download_root=MODEL_DIR, local_files_only=True)
        segs, _info = _MODEL.transcribe(x, language="zh", vad_filter=True,
                                        beam_size=1, condition_on_previous_text=False)
        text = "".join(s.text for s in segs).strip()
        return text, None
    except Exception as e:
        return None, "本地识别失败：%s" % e
