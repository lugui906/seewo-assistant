# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['Y:/seewo-assistant/qt/app.py'],
    pathex=['Y:/seewo-assistant/qt', 'Y:/seewo-assistant/lib', 'Y:/seewo-assistant/lib_asr'],
    binaries=[],
    datas=[('Y:/seewo-assistant/qt/icons', 'icons'), ('Y:/seewo-assistant/qt/app.ico', '.'), ('Y:/seewo-assistant/lib/acoustics/data', 'acoustics/data'), ('Y:/seewo-assistant/models', 'models')],
    hiddenimports=['PySide6.QtSvg', 'cv2', 'numpy', 'PIL', 'PIL.ImageGrab', 'sounddevice', 'scipy.signal', 'scipy.sparse', 'acoustics', 'acoustics.bands', 'acoustics.weighting', 'acoustics.signal', 'acoustics.decibel', 'acoustics.octave', 'acoustics.standards', 'acoustics.standards.iec_61260_1_2014', 'acoustics.standards.iec_61672_1_2013', 'acoustics.utils', 'acoustics.octave', 'tabulate', 'pyloudnorm', 'faster_whisper', 'ctranslate2', 'tokenizers', 'onnxruntime', 'av', 'huggingface_hub', 'asr_local', 'onnxruntime', 'mediapipe', 'mediapipe.tasks', 'mediapipe.tasks.python', 'mediapipe.tasks.python.vision', 'visions'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6.QtNetwork', 'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickWidgets', 'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtXml', 'PySide6.QtDBus', 'PySide6.QtDesigner', 'PySide6.QtHelp', 'PySide6.QtOpenGL', 'PySide6.QtPdf', 'PySide6.QtPrintSupport', 'PySide6.QtSensors', 'PySide6.QtSerialPort', 'PySide6.QtStateMachine', 'PySide6.QtSvgWidgets', 'PySide6.QtUiTools', 'PySide6.QtWebChannel', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets', 'tkinter', 'matplotlib', 'IPython', 'jupyter', 'pytest'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TS SPARK',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['Y:/seewo-assistant/qt/app.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TS SPARK',
)
