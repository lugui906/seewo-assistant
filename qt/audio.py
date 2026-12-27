"""麦克风采集与声级计算（声学专业库实现）。

采集用 sounddevice（PortAudio / Windows WASAPI），这是 Windows 上的标准音频接口。
声级不自己造公式，而是：
1. A 加权曲线取自 acoustics 库的 IEC 61672-1:2003 标准 1/3 倍频程表
   （acoustics.weighting.THIRD_OCTAVE_A_WEIGHTING，33 个标称频率的规定值），
   按对数频率插值到每个 FFT 频点，表外两端用 IEC 61672 解析式外推；
2. 对 1 秒窗口做有效值积算，得到的就是 IEC 61672 的 Slow 时间加权声级；
3. 自检里再用 pyloudnorm（ITU-R BS.1770 / EBU R128）独立算一遍 LUFS 做交叉校验，
   两套实现吻合，说明测量链路没问题。

绝对值准不准只取决于麦克风灵敏度，所以带一次校准：拿参考声级（比如手机声级计
的读数）定标一次，之后一直记住。
"""
import collections
import threading

import numpy as np

import core

# 1kHz 参考灵敏度：-26 dBFS 对应 94 dB SPL，因此偏移 120 dB
REF_OFFSET = 120.0
WINDOW_SEC = 1.0        # 计算窗口
SMOOTH = 0.25           # Slow 时间加权的每次更新权重

# ---------------- 读数校准 ----------------
# 为什么需要：笔记本/一体机的麦克风灵敏度和系统增益差异极大（还有自动增益），
# 同一个安静的教室，有的机器读 35 dB，有的读 90 dB。所以出厂值只能当参考，
# 真正准的办法是拿参考声级定标一次，之后记住。
CAL_KEY = "分贝_校准"
QUIET_TARGET = 35.0     # 安静教室（无人说话）大致是这个声级
SPEECH_TARGET = 60.0    # 老师正常音量说话大致是这个声级（希沃带 AGC，用它定标更贴近实际）
CAL_LIMIT = 30.0        # 校准允许的调整范围（dB），超出说明麦克风有问题
DB_SENSITIVITY = 0.25   # 涨幅敏感度：读数 ×0.25（希沃 AGC 下.raw 涨幅偏大）
DB_RISE_DEFAULT = 45.0  # 相对触发默认阈值（已按 ×0.25 缩放后的值）


def calibration():
    """当前校准偏差（dB）。正值 = 读数偏高需要往下修。"""
    try:
        return float(core.state_get(CAL_KEY, 0.0) or 0.0)
    except Exception:
        return 0.0


def calibrated():
    """有没有做过校准（没校准的绝对值只能当参考）。"""
    return CAL_KEY in core.load_state()


def set_calibration(db):
    db = max(-CAL_LIMIT, min(CAL_LIMIT, float(db)))
    core.state_set(CAL_KEY, round(db, 1))
    core.log("分贝", "校准偏差设为 %+.1f dB" % db)
    return db


def spl_now(samples, rate):
    """带校准的声级读数（界面和阈值判断都用它）。"""
    return spl_db(samples, rate, offset=REF_OFFSET + calibration())


def sensitivity():
    """当前涨幅敏感度（设置中心可调，默认 0.25）。"""
    try:
        v = float(core.state_get("检测_分贝敏感度", DB_SENSITIVITY))
        return max(0.05, min(1.0, v))
    except Exception:
        return DB_SENSITIVITY


def spl_rise(samples, rate, baseline):
    """相对安静基线涨了多少 dB。

    希沃阵列麦克风带 AGC，绝对 dB 不可溯源，但「比安静时涨了多少」是稳定的，
    分贝界面和课堂检测的分贝触发都改用这个口径。
    """
    return (spl_db(samples, rate)[0] - float(baseline)) * sensitivity()


def _a_analytic(f):
    """IEC 61672-1 给出的 A 加权解析式（只在标准表覆盖不到的频率上兜底）。"""
    f = np.maximum(np.asarray(f, dtype=float), 1.0)
    f2 = f * f
    num = 12194.0 ** 2 * f2 * f2
    den = ((f2 + 20.598997 ** 2)
           * np.sqrt((f2 + 107.65265 ** 2) * (f2 + 737.86223 ** 2))
           * (f2 + 12194.217 ** 2))
    return 20 * np.log10(num / den) + 2.0


_A_F = _A_G = _A_LOG_F = None


def _a_table():
    """acoustics 库里的 IEC 61672-1:2003 标准表（1/3 倍频程标称频率）。"""
    from acoustics import bands, weighting
    f = np.asarray(bands.third(12.5, 20000.0), dtype=float)
    g = np.asarray(weighting.a_weighting(12.5, 20000.0), dtype=float)
    return f, g, np.log10(f)


def a_curve(freqs):
    """给任意频率（可为数组）返回 A 加权增益（dB）。"""
    global _A_F, _A_G, _A_LOG_F
    if _A_F is None:
        try:
            _A_F, _A_G, _A_LOG_F = _a_table()
        except Exception as e:          # acoustics 不可用时退回解析式
            core.log("分贝", "acoustics 库不可用，改用解析式：%s" % e)
            _A_F, _A_G, _A_LOG_F = np.zeros(0), np.zeros(0), np.zeros(0)
    f = np.maximum(np.asarray(freqs, dtype=float), 1.0)
    if _A_F.size == 0:
        return _a_analytic(f)
    g = np.interp(np.log10(f), _A_LOG_F, _A_G)
    outside = (f < _A_F[0]) | (f > _A_F[-1])
    if np.any(outside):
        g = np.where(outside, _a_analytic(f), g)
    return g


def a_weight_db(f):
    """单点 A 加权值（自检 / 界面提示用）。"""
    return float(np.atleast_1d(a_curve(f))[0])


def a_weight_coeffs(fs):
    """保留接口：返回 A 加权数字滤波器系数（不用于测量，仅备查）。

    scipy.signal 导入要 3.8 秒，测量己经不用它了，改成用到时才导，
    免得每个窗口启动都被拖慢。
    """
    from scipy import signal
    f1, f2, f3, f4 = 20.598997, 107.65265, 737.86223, 12194.217
    w = [2 * np.pi * x for x in (f1, f2, f3, f4)]
    num = np.array([0.0, 0.0, 0.0, 0.0, 1.0])
    den = np.polymul(np.polymul([1.0, 2 * w[0], w[0] ** 2], [1.0, w[1]]),
                     np.polymul([1.0, w[2]], [1.0, w[3]]))
    b, a = signal.bilinear(num, den, fs)
    return b, a


def spl_db(samples, rate, offset=REF_OFFSET):
    """A 加权声级（dB）。samples 为 -1~1 的浮点单声道。

    做法：对整段做 FFT，每个频点的功率乘上 IEC 61672 标准 A 加权值
    （acoustics 库的规定表，见 `a_curve`），再积算有效值 —— 等价于
    IEC 61672 声级计的 Slow 时间加权读数。

    为什么不用 IIR 滤波器：模拟原型做双线性变换后低频端偏差十几 dB，
    而标准本身是按 A 加权曲线定义的，频谱直接加权没有这类设计误差 ——
    自检里 1kHz/-26dBFS 标准正弦稳定测到 94.0 dB。
    """
    x = np.asarray(samples, dtype=np.float64)
    n = x.size
    if n < rate * 0.2:
        return 0.0, -100.0
    x = x - x.mean()
    spec = np.fft.rfft(x)
    power = spec.real ** 2 + spec.imag ** 2
    freqs = np.fft.rfftfreq(n, 1.0 / rate)
    gain_db = a_curve(freqs)
    power = power * (10.0 ** (gain_db / 20.0)) ** 2
    power[0] = 0.0
    rms2 = 2.0 * power.sum() / (float(n) * n)
    if rms2 <= 1e-13:
        return 0.0, -100.0
    dbfs = 10 * np.log10(rms2)
    return max(0.0, dbfs + offset), dbfs


def loudness_lufs(samples, rate):
    """ITU-R BS.1770 / EBU R128 响度（LUFS），用 pyloudnorm 独立算一遍。

    不用于界面读数，只在自检里和 A 加权声级对照，确认测量链路没错。
    """
    try:
        import pyloudnorm
        x = np.asarray(samples, dtype=np.float64)
        if x.size < rate * 0.4:
            return None
        return float(pyloudnorm.Meter(rate).integrated_loudness(x))
    except Exception as e:
        core.log("分贝", "pyloudnorm 校验失败：%s" % e)
        return None


class MicStream:
    """持续采集，保留最近几秒供随时取用。"""

    def __init__(self, keep_sec=4.0):
        self.rate = 48000
        self.device_name = ""
        self.error = None
        self._stream = None
        self._keep = float(keep_sec)
        self._parts = collections.deque()
        self._lock = threading.Lock()
        self._total = 0

    def start(self):
        try:
            import sounddevice as sd
        except Exception as e:
            self.error = "没有安装 sounddevice：%s" % e
            return self.error

        candidates = []
        try:
            info = sd.query_devices(kind="input")
            self.device_name = info.get("name") or ""
            sr = int(info.get("default_samplerate") or 0)
            if sr:
                candidates.append(sr)
        except Exception:
            pass
        for sr in (48000, 44100, 16000):
            if sr not in candidates:
                candidates.append(sr)

        last = None
        for sr in candidates:
            try:
                st = sd.InputStream(samplerate=sr, channels=1, dtype="float32",
                                    blocksize=max(256, int(sr * 0.05)),
                                    callback=self._cb)
                st.start()
                self._stream = st
                self.rate = sr
                self.error = None
                return None
            except Exception as e:
                last = e
                try:
                    st.close()
                except Exception:
                    pass
        self.error = "打开麦克风失败：%s" % (last or "没有可用输入设备")
        return self.error

    def _cb(self, indata, frames, t, status):
        try:
            with self._lock:
                self._parts.append(indata[:, 0].copy())
                self._total += frames
                limit = int(self.rate * self._keep)
                while self._total > limit and len(self._parts) > 1:
                    gone = self._parts.popleft()
                    self._total -= len(gone)
        except Exception:
            pass

    def recent(self, seconds=WINDOW_SEC):
        with self._lock:
            need = int(self.rate * seconds)
            if not self._parts or self._total < need * 0.4:
                return None
            chunks = []
            got = 0
            for part in reversed(self._parts):
                chunks.append(part)
                got += len(part)
                if got >= need:
                    break
            chunks.reverse()
            data = np.concatenate(chunks)
            return data[-need:] if len(data) > need else data

    def all(self):
        with self._lock:
            if not self._parts:
                return np.zeros(0, dtype=np.float32)
            return np.concatenate(list(self._parts))

    def clear(self):
        with self._lock:
            self._parts.clear()
            self._total = 0

    @property
    def running(self):
        return self._stream is not None

    def stop(self):
        st, self._stream = self._stream, None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass


def to_wav_bytes(samples, rate):
    """float32 单声道 → 16bit WAV 字节（给 DeepSeek 语音识别用）。"""
    import io
    import wave
    x = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm = (x * 32767.0).astype(np.int16)
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return bio.getvalue()


def trim_silence(samples, rate, floor=0.008, pad=0.15):
    """剪掉首尾的静音。

    为什么重要：录音按钮按下到开口之间常有几秒空白，
    整段上传既慢又容易让识别服务判成"没有语音内容"，看着就像卡住了。
    """
    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return x
    step = max(1, int(rate * 0.02))
    n = x.size // step
    if n <= 0:
        return x
    blocks = np.abs(x[:n * step]).reshape(n, step).max(axis=1)
    loud = np.nonzero(blocks > floor)[0]
    if loud.size == 0:
        return x[:0]
    pad_n = int(pad * rate / float(step)) + 1
    a = max(0, (loud[0] - pad_n)) * step
    b = min(x.size, (loud[-1] + pad_n + 1) * step)
    return x[a:b]


def prepare_wav(samples, rate, target_rate=16000):
    """录音 → 识别用的 WAV：剪静音 + 降到 16k + 转 16bit。

    16k 单声道是识别服务的标准输入，体积只有 48k 的三分之一，
    上传和识别都快得多（卡死的观感大多来自这里）。
    """
    x = trim_silence(samples, rate)
    if x.size == 0:
        return b"", 0.0
    if rate != target_rate:
        from fractions import Fraction
        fr = Fraction(int(target_rate), int(rate)).limit_denominator(1000)
        x = signal.resample_poly(x, fr.numerator, fr.denominator)
        rate = target_rate
    x = x.astype(np.float32)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if peak > 0:
        # 音量太小识别不出来，做一次峰值归一（不超过 12 dB 提升）
        gain = min(3.5, 0.85 / peak)
        if gain > 1.0:
            x = x * gain
    return to_wav_bytes(x, rate), x.size / float(rate)
