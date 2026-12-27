"""用 PyInstaller 打包成独立 exe（onedir）。

为什么 onedir 而不是 onefile：onefile 每次启动都要把几百 MB 解压到临时目录，
开机自启时慢得明显；onedir 直接就地加载，启动快。

注意：这台机器的 Python 是嵌入版，带 `._pth` 文件，会忽略 PYTHONPATH
环境变量（所以 `python -m PyInstaller` 在子进程里找不到模块）。
这里改成在进程内直接 sys.path 插入后调用 PyInstaller 的 API。
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QT = os.path.join(ROOT, "qt")
LIB = os.path.join(ROOT, "lib")
ASR = os.path.join(ROOT, "lib_asr")
MODELS = os.path.join(ROOT, "models")
PKGS = os.path.join(ROOT, ".build")
BUILD = os.path.join(ROOT, "build-tools")
DIST = os.path.join(ROOT, "dist")
NAME = "TS SPARK"
LOG = os.path.join(ROOT, "build-exe.log")

for p in (PKGS, LIB, ASR, QT):
    if p not in sys.path:
        sys.path.insert(0, p)

# 不需要的 Qt / 大包，排除后体积能小不少
EXCLUDES = [
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtXml", "PySide6.QtDBus",
    "PySide6.QtDesigner", "PySide6.QtHelp", "PySide6.QtOpenGL", "PySide6.QtPdf",
    "PySide6.QtPrintSupport", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "PySide6.QtStateMachine", "PySide6.QtSvgWidgets", "PySide6.QtUiTools",
    "PySide6.QtWebChannel", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "tkinter", "matplotlib", "IPython", "jupyter", "pytest",
]

HIDDEN = [
    "PySide6.QtSvg", "cv2", "numpy", "PIL", "PIL.ImageGrab",
    "sounddevice", "scipy.signal", "scipy.sparse",
    # 分贝：acoustics 的 IEC 61672 A 加权表 + pyloudnorm 交叉校验
    "acoustics", "acoustics.bands", "acoustics.weighting",
    "acoustics.signal", "acoustics.decibel", "acoustics.octave",
    "acoustics.standards", "acoustics.standards.iec_61260_1_2014",
    "acoustics.standards.iec_61672_1_2013", "acoustics.utils", "acoustics.octave",
    "tabulate", "pyloudnorm",
    "faster_whisper", "ctranslate2", "tokenizers", "onnxruntime",
    "av", "huggingface_hub", "asr_local",
    "onnxruntime", "mediapipe", "mediapipe.tasks",
    "mediapipe.tasks.python", "mediapipe.tasks.python.vision", "visions",
]


def main():
    os.makedirs(BUILD, exist_ok=True)

    import PyInstaller.__main__ as pimain

    args = [
        "--noconfirm", "--clean",
        "--name", NAME,
        "--distpath", DIST,
        "--workpath", os.path.join(BUILD, "work"),
        "--specpath", BUILD,
        "--windowed",
        "--paths", QT,
        "--paths", LIB,
        "--paths", ASR,
        "--icon", os.path.join(QT, "app.ico"),
        "--add-data", os.pathsep.join([os.path.join(QT, "icons"), "icons"]),
        "--add-data", os.pathsep.join([os.path.join(QT, "app.ico"), "."]),
        "--add-data", os.pathsep.join(
            [os.path.join(LIB, "acoustics", "data"), os.path.join("acoustics", "data")]),
    ]
    if os.path.isdir(MODELS):
        args += ["--add-data", os.pathsep.join([MODELS, "models"])]
    args += [
    ]
    for e in EXCLUDES:
        args += ["--exclude-module", e]
    for h in HIDDEN:
        args += ["--hidden-import", h]
    args.append(os.path.join(QT, "app.py"))

    rc = 0
    try:
        pimain.run(args)
    except SystemExit as e:
        rc = e.code or 0
    except Exception as e:
        rc = 1
        with io.open(LOG, "a", encoding="utf-8") as f:
            f.write("打包异常: %s\n" % e)

    out = os.path.join(DIST, NAME)
    exe = os.path.join(out, NAME + ".exe")
    lines = []
    if not os.path.isfile(exe):
        lines.append("没生成 exe: %s" % exe)
        rc = 1
    else:
        total = 0
        count = 0
        for dirpath, _, files in os.walk(out):
            for f in files:
                total += os.path.getsize(os.path.join(dirpath, f))
                count += 1
        lines.append("输出目录: %s" % out)
        lines.append("可执行文件: %s" % exe)
        lines.append("文件数: %d" % count)
        lines.append("总体积: %.0f MB" % (total / 1024.0 / 1024.0))
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main())
