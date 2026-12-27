"""课堂检测：定时/分贝触发拍照，交给 Aaim 找出「不在座位上」的学生。

和其它模块的约定：
- 位置只报座位的阵列坐标 (x, y)：x=列（左→右，从 1 起），y=排（讲台往后，从 1 起）；人物用「穿着描述」区分（颜色、款式、图案都可补充）—— 不写性别、长相、姓名。
  这是老师明确要求的：记录是为了提醒，不是给学生贴标签。
- 座位图（谁坐哪）由老师拍一张座位照片，AI 分析后存成 JSON，
  之后每次检测都带上这份座位信息，位置才报得准。
- 和班级记录仪一起用时，拍照前会先让记录仪把摄像头松手（同一台摄像头）。
- 记录按天存，启动时自动删掉 2 天及以前的，磁盘不会被照片撑爆。

界面上只留「开始/停止 + 记录表 + 几个入口」，计时、分贝阈值、座位图、导出
这些调一次就不动的选项统一挪到「设置中心」（settings.py），大屏上按钮才够得着。

「迟到对比」是可选项目：勾上以后，开始检测的第 15 秒拍一张、第 60 秒再拍一张，
让 AI 数两张照片里各有多少学生（老师不算），差出来的人就是这中间进来的。
"""
import datetime
import json
from concurrent.futures import ThreadPoolExecutor

import cv2
import re
import os
import random
import subprocess
import tempfile
import threading
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHeaderView, QMessageBox,
                               QTableWidget, QTableWidgetItem)

import alert
import audio
import badge
import core
import count
import dualwatch
import icons
import llm
import seats
import services
import ui

DIR_NAME = "课堂检测"
VIOLATION_MIN = 50       # 云端概率低于 50% 不算违纪
FOCUS_BEHAVIORS = ("讲话",)   # 讲话单独一路复核
OTHER_BEHAVIORS = ("东张西望", "不认真", "不高效", "小动作", "明显在玩",
                   "交头接耳", "传纸条", "使用手机", "睡觉", "低头做其他",
                   "发呆/走神", "离开座位", "吃东西")
OTHER_MIN = 92                 # 其它状态复核门槛
FOCUS_MIN = 90           # 讲话复核门槛
HEAD_MIN = 88            # 回头单独门槛（提高敏感度）
BEHAVIOR_ALL = ["讲话", "回头", "东张西望", "不认真", "不高效",
                "小动作", "离开座位", "吃东西", "明显在玩", "交头接耳",
                "传纸条", "举手", "看书", "写字", "使用手机", "睡觉",
                "低头做其他", "发呆/走神"]
BEHAVIOR_DEFAULT = list(BEHAVIOR_ALL)   # 全部行为交给在线模型判定
BEHAVIOR_ALERT = {"离开座位": "离开座位", "讲话": "讲话", "吃东西": "吃东西",
                  "明显在玩": "玩东西", "交头接耳": "交头接耳", "回头": "回头",
                  "东张西望": "东张西望", "不认真": "不认真", "不高效": "不专注",
                  "小动作": "搞小动作",
                  "传纸条": "传纸条", "使用手机": "玩手机", "睡觉": "睡觉"}


def enabled_behaviors():
    try:
        import core
        raw = core.state_get("检测_行为清单", "")
        values = [x.strip() for x in str(raw).split(",") if x.strip()]
        return values or BEHAVIOR_DEFAULT
    except Exception:
        return BEHAVIOR_DEFAULT


def focus_rank(behavior):
    """讲话、回头排最前，方便班委优先看。"""
    return 0 if behavior in ("讲话", "回头") else 1


def behavior_hint():
    """完整提示词，来自桌面 tsc.txt。"""
    return (
        "角色：你是教室课堂行为审核员。只依据可见事实。\n"
        "先简短描述画面整体，再重点突出所有异常/违纪，不要泛泛描述正常情况。\n"
        "本次检查：讲话、回头、东张西望、吃东西、交头接耳、传纸条、睡觉。\n"
        "##特征库\n"
        "讲话的可观察特征：头朝向/视线指向邻座、身体侧倾、多帧持续互动；\n"
        "吃东西的可观察特征：吃东西指嘴或手有食物。喝饮料/喝水不算；"
        "面部遮挡、看不清、附近有人起立走动时不判该区域。\n"
        "##扫描范围：必须覆盖画面全部；两人重叠时按两个座位分别记录，不要漏人。\n"
        "##忽略规则：附近有人起立/走动导致遮挡、喝水/喝饮料，一律不判。\n"
        "多张图时按时间顺序比较前后帧，判断动作是否持续或变化。\n"
        "##定位规则：网格每个格子左上角印有坐标，直接读该学生所在格子的标签"
        "（列字母+行数字，如C3）；座位写「第N排第M列」；"
        "每人附一句穿着（颜色+款式，如白色短袖）。\n"
        "##证据规则：每项必须写具体可见证据；写不出证据就不要列。\n"
        "对每项给出置信度（0-100）；只报证据明确、你有把握的项，写不出证据就不要列。\n"
    )


ANALYZE_PROMPT = (
    "课堂监控照片（{path}）。\n"
    "{seat}\n"
    + behavior_hint() +
    "座位图补充：{seat_hint}\n"
    "只输出严格 JSON 数组，每项形如 "
    "[{{\"位置\":\"<位置>\",\"网格\":\"<网格>\",\"行为\":\"<违纪行为>\","
    "\"穿着\":\"<违纪人穿着>\",\"证据\":\"<违纪判断原因以及证据>\"}}]；"
    "无违纪输出 []。不要解释、不要 Markdown。\n"
)


def object_prompt(scene):
    """随机抽查 / 分贝触发 / 并发两路共用的整图判违纪提示词。"""
    return (behavior_hint() + scene +
            "只输出严格 JSON 对象：{\"违纪\":true/false,\"概率\":0-100,"
            "\"类型\":\"行为\",\"违纪人数\":N,"
            "\"名单\":[{\"位置\":\"<位置>\",\"网格\":\"<网格>\","
            "\"行为\":\"<违纪行为>\",\"穿着\":\"<违纪人穿着>\","
            "\"证据\":\"<违纪判断原因以及证据\"}]}；无违纪时名单为[]。"
            "不要解释、不要 Markdown。\n")


def strip_evidence(text):
    """复核前去掉上一轮证据，避免把结论性证据喂给复核 AI。"""
    s = str(text or "")
    obj = count.parse_obj(s)
    if isinstance(obj, dict):
        for it in (obj.get("名单") if isinstance(obj.get("名单"), list) else []):
            if isinstance(it, dict):
                it.pop("证据", None)
        return json.dumps(obj, ensure_ascii=False)
    rows = _parse_json_array(s)
    if rows:
        for it in rows:
            if isinstance(it, dict):
                it.pop("证据", None)
        return json.dumps(rows, ensure_ascii=False)
    return re.sub(r'"证据"\s*:\s*"[^"]*"\s*,?', '', s)


def recheck_prompt(previous, rule, threshold, example_behavior):
    """复核专用：只确认上一轮已列出的项，不补漏。"""
    return (
        "角色：你是复核员。只核实上一轮 AI 已列出的项，不补漏、不新增。\n"
        "上一轮结论：\n" + strip_evidence(previous)[:600] + "\n"
        "核实要求：" + rule + "\n"
        "先对照图片说明看到了什么，再逐项判断是否属实；属实保留、不实剔除；"
        "每项给出证据和置信度（0-100）；没把握、没证据的不要输出。多张图按时间顺序比较。\n"
        "只输出 JSON 数组：[{\"位置\":\"第3排第5列\",\"网格\":\"C3\","
        "\"行为\":\"" + example_behavior + "\",\"穿着\":\"白色短袖\","
        "\"证据\":\"具体可见依据\",\"置信度\":0-100}]；没有则 []。"
        "不要解释。\n"
    )


def merge_answers(*answers):
    """合并多路 AI 结果，按位置+网格+行为去重。"""
    objs = [count.parse_obj(a) for a in answers if a]
    objs = [o for o in objs if isinstance(o, dict) and
            ("名单" in o or o.get("概率") is not None)]
    if objs:
        base = dict(objs[0])
        names = []
        seen = set()
        prob = 0.0
        for o in objs:
            try:
                prob = max(prob, float(o.get("概率") or 0))
            except Exception:
                pass
            for item in (o.get("名单") if isinstance(o.get("名单"), list) else []):
                if not isinstance(item, dict):
                    continue
                k = (str(item.get("位置") or ""),
                     str(item.get("网格") or ""),
                     behavior_key(item.get("行为") or ""))
                if k in seen:
                    continue
                seen.add(k)
                names.append(item)
        base["名单"] = names
        base["概率"] = int(round(prob))
        base["违纪人数"] = len({str(o.get("位置") or "—")
                              for o in names})
        base["违纪"] = bool(names)
        return json.dumps(base, ensure_ascii=False)
    rows = []
    seen = set()
    for a in answers:
        for o in _parse_json_array(a or ""):
            if not isinstance(o, dict):
                continue
            k = (str(o.get("位置") or ""), str(o.get("网格") or ""),
                 behavior_key(o.get("行为") or ""))
            if k in seen:
                continue
            seen.add(k)
            rows.append(o)
    return json.dumps(rows, ensure_ascii=False) if rows else "[]"


def parallel_detect(imgs, edge_scene, center_scene):
    """边缘/底部与中间两路并发识别，合并结果。"""
    prompts = (object_prompt(edge_scene), object_prompt(center_scene))
    with ThreadPoolExecutor(max_workers=2) as ex:
        futures = [ex.submit(llm.chat, p, images=imgs, timeout=90)
                   for p in prompts]
        results = [f.result() for f in futures]
    answers = [r[0] for r in results if r and r[0]]
    if not answers:
        return "", (results[0][1] if results else "两路 AI 都没有回应")
    return merge_answers(*answers), None


def behavior_key(b):
    """把模型给的行为归一到 BEHAVIOR_ALL 里的短标签。"""
    s = str(b or "")
    checks = (
        ("座位", "离开座位"), ("纸条", "传纸条"), ("交头接耳", "交头接耳"),
        ("手机", "使用手机"), ("睡觉", "睡觉"), ("趴", "睡觉"), ("睡", "睡觉"),
        ("低头", "低头做其他"), ("发呆", "发呆/走神"), ("走神", "发呆/走神"),
        ("小动作", "小动作"), ("摆弄", "小动作"), ("玩手指", "小动作"),
        ("玩闹", "明显在玩"), ("玩耍", "明显在玩"), ("把玩", "明显在玩"),
        ("东张西望", "东张西望"), ("左顾右盼", "东张西望"), ("张望", "东张西望"),
        ("不认真", "不认真"), ("不专心", "不认真"),
        ("不高效", "不高效"), ("效率低", "不高效"),
        ("喝饮料", ""), ("喝水", ""), ("饮料", ""),
        ("回头", "回头"), ("吃", "吃东西"), ("张嘴", "讲话"), ("讲话", "讲话"),
        ("说话", "讲话"), ("举手", "举手"), ("看书", "看书"), ("读书", "看书"),
        ("写字", "写字"), ("书写", "写字"), ("玩", "明显在玩"), ("书", "明显在玩"),
    )
    for needle, label in checks:
        if needle in s:
            return label
    return s.strip()


# 行为 → 提醒里「不要 XX」的说法
BEHAVIOR_PHRASE = BEHAVIOR_ALERT


def ai_note(answer):
    """把 AI 的拒答原因翻译成一句界面能看懂的话。"""
    s = str(answer or "")
    if ("不是教室" in s or "不符合教室" in s or
            ("教室" in s and "看不到" in s) or "没有教室" in s):
        return "画面不像教室，请对准学生座位"
    if "人脸" in s or "特写" in s or "自拍" in s:
        return "摄像头离太近（只看到人脸）"
    if "一个人" in s or "只有一人" in s:
        return "画面里没看到学生座位"
    return "识别异常（详见日志）"


def grid_norm(value):
    """把 3C / C列3行 / C3 统一成 C3（列字母在前、行数字在后）。"""
    s = str(value or "").strip().upper().replace(" ", "")
    s = (s.replace("网格", "").replace("格位", "").replace("格", "")
         .replace("列", "").replace("行", ""))
    m = re.match(r"^([A-H])(\d{1,2})$", s)
    if not m:
        m = re.match(r"^(\d{1,2})([A-H])$", s)
        if m:
            row, col = int(m.group(1)), m.group(2)
        else:
            # 允许「坐标 C3 附近」这类夹带文字
            m = re.search(r"([A-H])[^0-9]{0,4}(\d{1,2})", s)
            if m:
                col, row = m.group(1), int(m.group(2))
            else:
                m = re.search(r"(\d{1,2})[^A-Z]{0,4}([A-H])", s)
                if not m:
                    return ""
                row, col = int(m.group(1)), m.group(2)
    else:
        col, row = m.group(1), int(m.group(2))
    if row < 1 or row > 8:
        return ""
    return col + str(row)


def previous_keys(answer, behaviors):
    """上一轮已列出的 (位置/网格, 行为) 键；复核只能命中这些，不能补漏。"""
    obj = count.parse_obj(answer or "")
    if isinstance(obj, dict) and isinstance(obj.get("名单"), list):
        items = obj["名单"]
    else:
        items = _parse_json_array(answer or "")
    keys = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        b = behavior_key(it.get("行为") or "")
        if b not in behaviors:
            continue
        keys.add((seat_words(str(it.get("位置") or "")), b))
        g = grid_norm(it.get("网格") or it.get("格位") or it.get("位置"))
        if g:
            keys.add((g, b))
    return keys


def unsure(o):
    """备注里说遮挡/不清晰/附近有人起立走动的，一律忽略。"""
    s = " ".join(str(o.get(k) or "") for k in ("备注", "说明", "理由", "原因"))
    return any(x in s for x in ("遮挡", "不清晰", "看不清", "起立", "走动", "走过"))


def fix_grid_side(grid, side):
    """AI 网格与画面左右冲突时，按左右修正列：A-C左、D-E中、F-H右。"""
    if not grid:
        return grid
    s = str(side or "")
    if "左" in s:
        allow, fallback = "ABC", "B"
    elif "右" in s:
        allow, fallback = "FGH", "G"
    elif "中" in s:
        allow, fallback = "DE", "E"
    else:
        return grid
    if grid[0] in allow:
        return grid
    return fallback + grid[1:]


def seat_words(where):
    """AI 万一仍返回 (x=5, y=3)，兜底转成「第3排第5列」；本来是中文就原样。"""
    m = re.search(r'[（(]?\s*x\s*=\s*(\d+)\s*[,， ]\s*y\s*=\s*(\d+)\s*[)）]?',
                  str(where), re.I)
    if m:
        return "第%s排第%s列" % (m.group(2), m.group(1))
    return str(where)


_ALERTS = alert.AlertQueue()



def _parse_json_array(text):
    """从模型输出里抠出 JSON 数组；抠不出来就当一条纯文本记录。"""
    if not text:
        return []
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:]
    a, b = s.find("["), s.rfind("]")
    if a >= 0 and b > a:
        try:
            arr = json.loads(s[a:b + 1])
            if isinstance(arr, list):
                return arr
        except Exception:
            pass
    # 兜底：输出被截断/夹带杂质时，逐个 {..} 抢救完整对象
    objs = []
    for m in re.finditer(r"\{[^{}]*\}", s):
        try:
            o = json.loads(m.group())
            if isinstance(o, dict) and (o.get("位置") or o.get("行为")):
                objs.append(o)
        except Exception:
            pass
    return objs


def _explicit_empty(text):
    """模型是真的给了空数组（= 所有人都坐着），还是干脆没按格式答？

    以前不分这两种情况，AI 答"这张图太黑没法判断"也会被当成"一切正常"，
    等于把问题藏起来，所以这里要严格区分。
    """
    s = (text or "").strip().strip("`").strip()
    if s.lower().startswith("json"):
        s = s[4:].strip()
    return s.replace(" ", "").startswith("[]")


class DetectWindow(ui.Win):
    # 后台线程 → 界面
    _sig_round = Signal(str, str, str, str, str)   # 时间, 触发, 位置, 描述, 图片
    _sig_status = Signal(str, str)                 # 文本, 颜色
    _sig_alert = Signal(str, str, str)             # 标题, 话, 颜色
    _sig_voice = Signal()                          # 语音判断命中，回主线程触发
    _sig_local = Signal(object)                    # 本地哨兵证据，回主线程记录
    _sig_badge = Signal(int)                       # AI 判定的违纪人数 → 悬浮球

    LATE_FIRST = 15.0        # 迟到对比：第 1 张在开始后 15 秒
    LATE_SECOND = 60.0       # 迟到对比：第 2 张在开始后 60 秒
    DB_COOLDOWN = 300.0      # 分贝触发后至少隔 5 分钟才再拍
    MAX_SESSION_SEC = 60 * 60  # 最长 60 分钟，到点强制停止并保存

    def __init__(self):
        super().__init__("课堂检测", 760, 600)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._db_timer = QTimer(self)
        self._db_timer.setInterval(1000)
        self._db_timer.timeout.connect(self._tick_db)
        self._idle_timer = QTimer(self)
        self._idle_timer.setInterval(10000)
        self._idle_timer.timeout.connect(self._idle_work)
        self._cfg_timer = QTimer(self)
        self._cfg_timer.setInterval(2000)
        self._cfg_timer.timeout.connect(self._poll_cfg)
        self._cfg_timer.start()

        self._mic = None
        self._running = False
        self._session_start = 0.0
        self._busy = False
        self._debug_busy = False
        self._clip_cancel = False
        self._idle_evidence = ""
        self._idle_busy = False
        self._prob_ema = {}
        self._late_busy = False
        self._late_t0 = 0.0
        self._plan_left = 0
        self._next_at = 0.0
        self._next_interval = 0
        self._rand_total = 0
        self._rand_t0 = 0.0
        self._db_pending = None
        self._last_db_trigger = 0.0
        self._plan_done = False
        self._busy_since = 0.0
        self._records = []
        self._images = {}          # 图片只存内存，不落盘
        self._evidence_cache = {}  # AI 依据只进内存，悬停显示
        self._badge = None
        self._voice_next = 0.0
        self._voice_busy = False
        self._sentinel = None
        self._events = None
        self._max_images = 60
        self._cam_lock = threading.Lock()
        self._cfg = {}
        self._cfg_mtime = 0.0
        self._seat = seats.load()
        self._shots_dir = core.sub(DIR_NAME)
        self._session_dir = None

        self._sig_round.connect(self._on_round)
        self._sig_status.connect(self._on_status)
        self._sig_alert.connect(self._show_alert)
        self._sig_voice.connect(self._round_if_idle)
        self._sig_local.connect(self._on_local_event)
        self._sig_badge.connect(self._set_badge)

        # ---- 第一行：开始 / 停止 ----
        self.start_btn = ui.button("开始检测", primary=True, w=168, h=ui.BTN_H_LARGE,
                                   icon_name="monitor", icon_size=26, size=12)
        self.start_btn.clicked.connect(self._toggle)
        self.state = ui.label("未开始", 11, True, ui.SUB)
        self.state.setWordWrap(True)
        self.body.addWidget(self.row(self.start_btn, self.state, None,
                                     h=ui.BTN_H_LARGE))

        # ---- 分贝实时显示（相对涨幅，安静基线为 0） ----
        self.db_lbl = ui.label("分贝：未开启（到设置中心打开「分贝触发」）", 11, True, ui.SUB)
        self.body.addWidget(self.row(self.db_lbl, None, h=ui.BTN_H - 6))

        # ---- 第二行：可选项目（迟到对比，勾上才拍两张比人数） ----
        self.late_on = QCheckBox(self._late_text())
        self.late_on.setMinimumHeight(ui.sp(ui.BTN_H - 12))
        self.late_on.stateChanged.connect(self._on_late_toggle)
        self.body.addWidget(self.row(self.late_on, None, h=ui.BTN_H))

        # ---- 第三行：唯一的入口 ----
        # 「桌面快捷方式」「打开文件夹」这类装好只点一次的东西都挪进设置中心了，
        # 主界面只留「开始 / 停止 + 迟到对比 + 设置中心」，大屏上伸手就够得着。
        self.set_btn = ui.button("设置中心", w=170, h=ui.BTN_H,
                                 icon_name="add", icon_size=22)
        self.set_btn.clicked.connect(self._open_settings)
        self.body.addWidget(self.row(self.set_btn, None, h=ui.BTN_H))

        self.cfg_lbl = ui.label("", 10, False, ui.FAINT)
        self.cfg_lbl.setWordWrap(True)
        self.body.addWidget(self.cfg_lbl)

        # ---- 记录表格 ----
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["时间", "触发", "位置", "描述"])
        self.table.setWordWrap(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.itemDoubleClicked.connect(lambda *_: self._open_photo())
        self.body.addWidget(ui.table_frame(self.table), 1)

        # ---- 底部按钮 ----
        self.photo_btn = ui.button("原图", w=84, h=ui.BTN_H - 14, size=10)
        self.photo_btn.setStyleSheet("text-decoration: none;")
        self.photo_btn.clicked.connect(self._open_photo)
        self.rec_btn = ui.button("记录", w=84, h=ui.BTN_H - 14, size=10)
        self.rec_btn.setToolTip("打开当天记录文件夹（MD / Excel / 照片）")
        self.rec_btn.clicked.connect(self._open_records)
        self.export_btn = ui.button("导出 MD / Excel", w=180, h=ui.BTN_H)
        self.export_btn.clicked.connect(lambda: self._export(force=True))
        self.count_lbl = ui.label("记录 0 条 · 仅留今天（自动清理）", 10, False, ui.FAINT)
        self.test_btn = ui.button("测试图片", w=96, h=ui.BTN_H - 14, size=10)
        self.test_btn.setToolTip("选一张本地图片，直接跑识别（调试用）")
        self.test_btn.clicked.connect(self._debug_pick)
        self.clip_btn = ui.button("视频测试", w=96, h=ui.BTN_H - 14, size=10)
        self.clip_btn.setToolTip("选一段视频，随机抽 75 帧做本地连续动作分析")
        self.clip_btn.clicked.connect(self._clip_pick)
        self.body.addWidget(self.row(self.photo_btn, self.rec_btn,
                                     self.export_btn, self.count_lbl, None,
                                     self.test_btn, self.clip_btn, h=ui.BTN_H))


        self._load_cfg()
        self._refresh_cfg_lbl()

    # ---------------- 设置（设置中心里改，这里只读） ----------------
    def _load_cfg(self):
        st = core.load_state()
        try:
            self._cfg_mtime = os.path.getmtime(core.STATE_PATH)
        except Exception:
            self._cfg_mtime = 0.0
        self._cfg = {
            "随机": bool(st.get("检测_随机")),
            "间隔分钟": int(st.get("检测_间隔分钟", 10) or 10),
            "抽查总时长": int(st.get("检测_抽查总时长", 40) or 40),
            "复核": bool(st.get("检测_复核", False)),
            "抽查次数": int(st.get("检测_抽查次数", 0) or 0),
            "次数": int(st.get("检测_次数", 3) or 0),
            "分贝触发": bool(st.get("检测_分贝触发", False)),
            "弹窗提醒": bool(st.get("检测_弹窗提醒", False)),
            "图片落盘": bool(st.get("检测_图片落盘", False)),
            "语音触发": bool(st.get("检测_语音触发", False)),
            "语音字数": int(st.get("检测_语音字数", 20) or 20),
            "语音冷却秒": int(st.get("检测_语音冷却秒", 180) or 180),
            "双模式": bool(st.get("检测_双模式", False)),
            # 相对涨幅触发：旧版存的是绝对 dB（40~110），迁移成默认 20 dB
            "分贝阈值": (lambda v: v if 5 <= v <= 100 else int(audio.DB_RISE_DEFAULT))(
                int(st.get("检测_分贝阈值", 45) or 45)),
            # 迟到对比的两张照片时间点，和「迟到检测」窗口共用同一组键，
            # 一边改另一边也跟着变，免得两个入口说法不一致。
            "分贝冷却秒": (lambda v: v if 30 <= v <= 900 else int(self.DB_COOLDOWN))(
                int(st.get("检测_分贝冷却秒", int(self.DB_COOLDOWN)) or self.DB_COOLDOWN)),
            "迟到1秒": int(st.get("迟到_第一张秒", 15) or 15),
            "迟到2秒": int(st.get("迟到_第二张秒", 60) or 60),
        }
        if "检测_迟到对比" in st:
            self.late_on.setChecked(bool(st.get("检测_迟到对比")))
        if "检测_自动导出" in st:
            self._cfg["自动导出"] = bool(st.get("检测_自动导出"))
        else:
            self._cfg["自动导出"] = st.get("检测_导出选择") != "never"

    def _poll_cfg(self):
        """设置中心是另一个进程，改完存盘 → 这里看 mtime 变了就重读。"""
        try:
            mt = os.path.getmtime(core.STATE_PATH)
        except Exception:
            return
        if mt != self._cfg_mtime:
            was_running = self._running
            self._load_cfg()
            self._refresh_cfg_lbl()
            if not was_running:
                self._seat = seats.load()

    def _late_seconds(self):
        """迟到对比的两个时间点（秒）。设置中心改的就是这两个键。"""
        first = int(self._cfg.get("迟到1秒") or self.LATE_FIRST)
        second = int(self._cfg.get("迟到2秒") or self.LATE_SECOND)
        if second <= first:
            second = first + 45
        return first, second

    def _late_text(self):
        first, second = self.LATE_FIRST, self.LATE_SECOND
        if getattr(self, "_cfg", None):
            first, second = self._late_seconds()
        return ("迟到对比：第 %d 秒拍一张、第 %d 秒再拍一张，比人数（老师不算）" %
                (first, second))

    def _on_late_toggle(self, _state=0):
        """勾了就记住，下次打开还是勾着。"""
        core.state_set("检测_迟到对比", self.late_on.isChecked())

    def _refresh_cfg_lbl(self):
        c = self._cfg
        if c.get("随机"):
            n, m = self._random_plan()
            rhythm = "抽查 %d 分钟内 %d 次（间隔≤9分钟）" % (n, m)
        else:
            rhythm = "每 %d 分钟一次" % int(c.get("间隔分钟") or 10)
            times = int(c.get("次数") or 0)
            rhythm += "，共 %s 次" % (times if times else "（只按分贝）")
        if c.get("分贝触发"):
            rhythm += "，另按涨幅 ≥%d dB 补拍（至少隔 3 分钟）" % int(
                    c.get("分贝阈值") or audio.DB_RISE_DEFAULT)
        seat = seats.summary(self._seat)
        self.cfg_lbl.setText("%s · %s · 导出：%s" % (
            rhythm, seat, "开" if c.get("自动导出") else "关"))
        self.late_on.setText(self._late_text())

    def _set_db(self, text, color=ui.SUB):
        self.db_lbl.setText(text)
        self.db_lbl.setStyleSheet("color: %s;" % color)

    @staticmethod
    def _db_word_color(v):
        if v < 6:
            return "很安静", ui.OK
        if v < 15:
            return "正常交谈", ui.OK
        if v < 25:
            return "有点吵", ui.ACCENT
        if v < 35:
            return "偏吵", ui.WARN
        return "太吵了", ui.DANGER

    def _open_settings(self):
        try:
            import ballhost
            subprocess.Popen(ballhost.self_command("settings"),
                             cwd=os.path.dirname(os.path.abspath(__file__)),
                             creationflags=0x00000008, close_fds=True)
            self._on_status("设置中心已打开，改完直接生效", ui.OK)
        except Exception as e:
            self._on_status("打不开设置中心：%s" % e, ui.DANGER)

    # ---------------- 开始 / 停止 ----------------
    def _toggle(self):
        if self._running:
            self._finish("已停止", ask_export=True)
        else:
            self._start()

    def _start(self):
        self._load_cfg()
        times = int(self._cfg.get("次数") or 0)
        db_on = bool(self._cfg.get("分贝触发"))
        if times == 0 and not db_on:
            QMessageBox.information(
                self, "课堂检测",
                "次数设成 0 就是「只按分贝触发」，请到设置中心把分贝触发勾上；"
                "或者把次数改成 1 以上。")
            return
        core.prune_day_dirs(self._shots_dir, keep_days=1)
        core.prune_day_dirs(core.sub("迟到检测"), keep_days=1)

        self._seat = seats.load()
        if not (self._seat or {}).get("rows"):
            r = QMessageBox.question(
                self, "课堂检测",
                "还没有座位图，AI 只能用画面方位描述位置。\n"
                "现在去设置中心录一张吗？（站到教室后面拍，能看全所有座位）",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if r == QMessageBox.Yes:
                self._open_settings()

        self._session_dir = os.path.join(
            self._shots_dir, datetime.date.today().isoformat())
        os.makedirs(self._session_dir, exist_ok=True)
        self.table.setRowCount(0)
        self._records = []
        self._count_lbl_refresh()

        self._running = True
        self._session_start = time.time()
        if self._cfg.get("随机"):
            n, m = self._random_plan()
            self._rand_total = n * 60
            self._rand_t0 = time.time()
            self._plan_left = m
        else:
            self._rand_total = 0
            self._plan_left = times
        self._plan_done = False
        self._schedule_next()
        self._timer.start()
        self._idle_timer.start()

        if db_on:
            self._start_mic()
            self._db_timer.start()
        self._voice_busy = False
        self._voice_pending = ""      # 累计待分析的转写文字
        self._voice_last = 0.0        # 上次分析时间（冷却用）
        self._voice_next = time.time() + 15   # 15 秒后采第一段

        self._events = dualwatch.EventLog()
        if self._cfg.get("双模式"):
            seat = self._seat or seats.load()
            grid = dualwatch.SeatGrid((seat or {}).get("rows") or 5,
                                      (seat or {}).get("cols") or 6)
            self._sentinel = dualwatch.LocalSentinel(grid)
            threading.Thread(target=self._sentinel_loop, daemon=True).start()
            core.log("检测", "双模式巡查：本地哨兵已启动（%s 排 × %s 列）" % (
                grid.rows, grid.cols))

        self.start_btn.setText("停止检测")
        self.start_btn.setIcon(icons.icon("stop", ui.sp(26), ui.ACCENT))
        try:
            if self._badge is None:
                self._badge = badge.Badge(on_click=self._badge_clicked)
            self._badge.set_count(0)
            self._badge.show()
        except Exception:
            core.log_exception("检测")
        core.log("检测", "开始：%s，共 %d 次，分贝触发=%s，迟到对比=%s" % (
            ("抽查 %d 分钟内 %d 次" % self._random_plan()) if self._cfg.get("随机")
            else "每 %d 分钟" % int(self._cfg.get("间隔分钟") or 10),
            self._plan_left, db_on, self.late_on.isChecked()))

        if self.late_on.isChecked():
            core.state_set("检测_迟到对比", True)
            # 迟到对比要先占住摄像头，定时那一轮往后挪，别两张照片撞在一起
            first, second = self._late_seconds()
            self._late_t0 = time.time()
            self._late_busy = True
            self._next_at = self._late_t0 + second + 8
            threading.Thread(target=self._late_work, daemon=True).start()
            self._on_status("已开始：第 %d 秒拍第 1 张、第 %d 秒拍第 2 张比人数" %
                            (first, second), ui.OK)
        else:
            core.state_set("检测_迟到对比", False)
            self._on_status("已开始，第 1 次马上拍", ui.OK)
            if self._plan_left > 0:
                QTimer.singleShot(300, self._round_if_idle)

    def _random_plan(self):
        """返回 (N 分钟, m 次)。m=0 时按 N 自动：40→5，50→7，间隔≤9 分钟。"""
        n = max(10, int(self._cfg.get("抽查总时长") or 40))
        m = int(self._cfg.get("抽查次数") or 0)
        if m <= 0:
            m = max(1, int(round(n / 9.0)) + 1)
        m = min(m, max(1, n))
        return n, m

    # ---------------- 双模式：本地动态哨兵 ----------------
    def _sentinel_loop(self):
        """低频连续帧扫描（约 2 秒一帧）；图片不出本机。"""
        self._lower_priority()
        while self._running and self._cfg.get("双模式"):
            if self._busy or self._late_busy or self._debug_busy:
                time.sleep(1.0)
                continue
            try:
                img, err = core.camera_grab(warm=1, timeout_s=1.5)
            except Exception:
                img = None
            if img is not None:
                try:
                    import numpy as np
                    frame = np.asarray(img.convert("RGB"))[:, :, ::-1]  # RGB->BGR
                    events = self._sentinel.push(frame)
                except Exception:
                    core.log_exception("检测")
                    events = []
                if events:
                    for ev in events:
                        # 每条本地证据都交给云端判断是否违纪（文本，图片不传）
                        try:
                            viol, obj = self._cloud_verdict(
                                dualwatch.semantic_prompt([ev]))
                        except Exception:
                            viol, obj = None, None
                            core.log_exception("检测")
                        self._sig_local.emit({"ev": ev, "违纪": viol, "verdict": obj})
            time.sleep(2.0)

    def _on_local_event(self, payload):
        if isinstance(payload, dict):
            ev = payload.get("ev") or {}
            viol = payload.get("违纪")
            obj = payload.get("verdict")
        else:
            ev, viol, obj = payload, None, None
        if self._events is None:
            return
        rec = self._events.add(ev, "本地")
        desc = self._events.summary(rec) + self._verdict_tag(viol, obj)
        core.log("检测", "本地哨兵（仅证据，不显示）：%s" % desc[:160])

    def _voice_check(self):
        if not self._running or self._voice_busy:
            return
        if not self._cfg.get("语音触发"):
            return
        if time.time() < getattr(self, "_voice_next", 0):
            return
        # 每 15 秒采一段 5 秒音频做本地转写（不立刻分析）
        self._voice_next = time.time() + 15
        self._voice_busy = True
        threading.Thread(target=self._voice_work, daemon=True).start()

    def _voice_work(self):
        try:
            import asr_local
            if not asr_local.available():
                core.log("检测", "语音触发：没有本地语音模型")
                return
            mic = self._mic
            own = False
            if mic is None or not mic.running:
                mic = audio.MicStream()
                err = mic.start()
                own = True
                if err:
                    core.log("检测", "语音触发麦克风不可用：%s" % err)
                    return
            try:
                time.sleep(5.0)
                data = mic.recent(5.0)
                if data is None:
                    return
                text, err = asr_local.transcribe(data, mic.rate)
            finally:
                if own:
                    mic.stop()
            if not text:
                return
            text = text.strip()
            if len(text) < 2:
                return
            self._voice_pending = (self._voice_pending + text)[-500:]
            need = max(5, int(self._cfg.get("语音字数") or 20))
            cool = max(30, int(self._cfg.get("语音冷却秒") or 180))
            # 每多出 N 字触发一次，且距上次分析至少 180 秒
            if len(self._voice_pending) >= need and time.time() - self._voice_last >= cool:
                chunk = self._voice_pending
                self._voice_pending = ""
                self._voice_last = time.time()
                core.log("检测", "语音触发：累计 %d 字待分析" % len(chunk))
                prompt = ("这是一段课堂录音转成的文字：\n%s\n"
                          "判断里面是否有学生在讲话、喧闹或起哄。"
                          "只回答「有」或「没有」，不要解释。" % chunk[:500])
                ans, err = llm.chat(prompt, timeout=90)
                if ans and ans.strip().startswith("有"):
                    core.log("检测", "语音触发命中：%s" % ans.strip()[:40])
                    self._sig_voice.emit()
        except Exception:
            core.log_exception("检测")
        finally:
            self._voice_busy = False

    def _schedule_next(self):
        if self._cfg.get("随机") and self._rand_total:
            rounds_left = max(1, self._plan_left)
            used = time.time() - self._rand_t0
            remain = max(60.0, self._rand_total - used)
            base = remain / rounds_left
            sec = int(min(9 * 60, max(60, base * random.uniform(0.75, 1.0))))
        elif self._cfg.get("随机"):
            sec = random.randint(5 * 60 + 1, 15 * 60 - 1)
        else:
            sec = int(self._cfg.get("间隔分钟") or 10) * 60
        self._next_interval = sec
        self._next_at = time.time() + sec

    def _finish(self, msg, ask_export=False, force_export=False):
        was_running = self._running
        self._running = False
        if self._badge is not None:
            try:
                self._badge.close()
            except Exception:
                pass
            self._badge = None
        self._timer.stop()
        self._db_timer.stop()
        self._idle_timer.stop()
        self._stop_mic()
        self.start_btn.setText("开始检测")
        self.start_btn.setIcon(icons.icon("monitor", ui.sp(26), ui.ACCENT))
        self._on_status(msg, ui.SUB)
        core.log("检测", msg)
        if ask_export and was_running and self._records:
            self._export(force=force_export)

    # ---------------- 分贝触发 ----------------
    def _start_mic(self):
        mic = audio.MicStream()
        err = mic.start()
        if err:
            self._on_status("分贝触发不可用：" + err[:30], ui.WARN)
            core.log("检测", "麦克风不可用：%s" % err)
            return
        self._mic = mic
        # 相对触发：先安静 2 秒记录基线，之后按「比基线涨了多少」判断
        self._db_base = None
        self._db_samples = []
        self._db_t0 = time.time()
        self._set_db("分贝：正在记录安静基准（保持安静 2 秒）…", ui.ACCENT)

    def _stop_mic(self):
        m, self._mic = self._mic, None
        self._set_db("分贝：未开启（到设置中心打开「分贝触发」）", ui.SUB)
        if m is not None:
            try:
                m.stop()
            except Exception:
                pass

    def _tick_db(self):
        if self._mic is None:
            return
        data = self._mic.recent(0.6)
        if data is None:
            return
        raw = audio.spl_db(data, self._mic.rate)[0]
        if raw <= 0:
            return
        th = int(self._cfg.get("分贝阈值") or audio.DB_RISE_DEFAULT)
        # 开头 2 秒取最安静的一帧当基线（说话时的值不会被当成基线）
        if self._db_base is None:
            self._db_samples.append(raw)
            self._set_db("分贝：记录安静基准中…（保持安静 2 秒）", ui.ACCENT)
            if time.time() - self._db_t0 < 2.0:
                return
            self._db_base = min(self._db_samples)
            core.log("检测", "分贝基线 %.1f dB（相对触发，涨幅阈值 %d dB）" % (
                self._db_base, th))
            self._set_db("分贝：+0 dB 很安静（基准 %.0f · 阈值 %d）" % (
                self._db_base, th), ui.OK)
            return
        rise = raw - self._db_base
        if rise < 0:
            rise = 0.0
        word, color = self._db_word_color(rise)
        cool_s = float(self._cfg.get("分贝冷却秒") or self.DB_COOLDOWN)
        left = cool_s - (time.time() - self._last_db_trigger)
        cool = (" · %d秒后可再触发" % int(left)) if 0 < left < cool_s else ""
        self._set_db("分贝：+%d dB %s（基准 %.0f · 阈值 %d%s）" % (
            round(rise), word, self._db_base, th, cool), color)
        cool_s = float(self._cfg.get("分贝冷却秒") or self.DB_COOLDOWN)
        if rise >= th and time.time() - self._last_db_trigger > cool_s:
            self._last_db_trigger = time.time()
            core.log("检测", "分贝触发：涨幅 +%d dB ≥ %d，取两张相隔 2 秒的图片" % (rise, th))
            threading.Thread(target=self._db_vision_work, args=(rise,),
                             daemon=True).start()

    # ---------------- 拍照 ----------------
    def _shot(self, tag):
        """拍一张，图片只放内存，返回 (token, 错误)。不落盘。"""
        stamp = datetime.datetime.now()
        try:
            with self._cam_lock:
                with core.camera_borrow(DIR_NAME):
                    img, err = core.camera_grab(warm=3, timeout_s=3.0)
        except Exception as e:
            return None, "拍照异常：%s" % e
        if img is None:
            return None, err or "没有摄像头"
        blank, mean, peak = core.image_blank(img)
        if blank:
            core.log("检测", "%s 照片全黑（均值 %.1f 峰值 %d）" % (tag, mean, peak))
            return None, "照片是黑的（亮度 %.0f），请检查摄像头/开灯" % mean
        token = stamp.strftime("%H%M%S_%f") + "_" + tag
        self._images[token] = img
        while len(self._images) > self._max_images:
            self._images.pop(next(iter(self._images)), None)
        # 设置中心可选「图片写入磁盘」；默认只放内存
        if self._cfg.get("图片落盘") and self._session_dir:
            try:
                os.makedirs(self._session_dir, exist_ok=True)
                img.save(os.path.join(self._session_dir, token + ".png"), "PNG")
            except Exception:
                core.log_exception("检测")
        return token, None

    def _temp_jpg(self, token):
        """给 AI 看图时临时写一个 jpg，调用方用完立刻删。"""
        img = self._images.get(token)
        if img is None:
            return None
        path = os.path.join(tempfile.gettempdir(),
                            "seewo_shot_%d.png" % int(time.time() * 1000))
        try:
            img.save(path, "PNG")
            return path
        except Exception:
            return None

    def _sleep_until(self, ts, label):
        """等到 ts；期间每秒报一次倒计时。用户点了停止就返回 False。"""
        while True:
            if not self._running:
                return False
            left = ts - time.time()
            if left <= 0:
                return True
            if left <= 25:
                self._sig_status.emit("%s：还有 %d 秒" % (label, int(left + 0.5)), ui.ACCENT)
            time.sleep(0.5)

    # ---------------- 迟到对比（可选项目） ----------------
    def _late_work(self):
        try:
            first, second = self._late_seconds()
            if not self._sleep_until(self._late_t0 + first, "迟到对比 · 第 1 张"):
                return
            p1, err = self._shot("迟到1")
            if not p1:
                self._sig_status.emit("迟到对比第 1 张失败：" + err, ui.DANGER)
                return
            if not self._sleep_until(self._late_t0 + second, "迟到对比 · 第 2 张"):
                return
            p2, err = self._shot("迟到2")
            if not p2:
                self._sig_status.emit("迟到对比第 2 张失败：" + err, ui.DANGER)
                return
            self._sig_status.emit("迟到对比：AI 正在数两张照片的人数…", ui.ACCENT)
            f1, f2 = self._temp_jpg(p1), self._temp_jpg(p2)
            try:
                res, err = count.compare(f1, f2, timeout=180)
            finally:
                for f in (f1, f2):
                    try:
                        if f and os.path.exists(f):
                            os.remove(f)
                    except Exception:
                        pass
            t = datetime.datetime.now().strftime("%H:%M:%S")
            if not res:
                self._sig_status.emit("迟到对比失败：" + (err or "")[:40], ui.DANGER)
                self._sig_round.emit(t, "迟到对比", "—",
                                     "AI 没能对比：" + (err or "没有回应")[:80], p2)
                return
            delta = int(res.get("新增") or 0)
            before, after = res.get("之前"), res.get("现在")
            head = "%s → %s 人" % ("?" if before < 0 else before,
                                   "?" if after < 0 else after)
            if delta > 0:
                names = count.names_text(res.get("名单") or [])
                self._sig_round.emit(t, "迟到对比", "新增 %d 人" % delta,
                                     "人数 %s（不含老师）：%s" % (
                                         head, names or "AI 没给出具体位置"), p2)
            else:
                self._sig_round.emit(t, "迟到对比", "没有新增",
                                     "人数 %s（不含老师），这一分钟内没有新人坐下" % head, p2)
        except Exception as e:
            core.log_exception("检测")
            self._sig_status.emit("迟到对比异常：%s" % e, ui.DANGER)
        finally:
            self._late_busy = False

    # ---------------- 定时循环 ----------------
    def _tick(self):
        if not self._running:
            return
        if (self._session_start and
                time.time() - self._session_start >= self.MAX_SESSION_SEC):
            core.log("检测", "达到 60 分钟上限，强制停止并导出")
            self._finish("已到 60 分钟上限，自动停止并保存记录",
                         ask_export=True, force_export=True)
            return
        try:
            self._voice_check()
        except Exception:
            core.log_exception("检测")
        if self._busy:
            el = time.time() - self._busy_since
            if el > 180:
                # AI 迟迟不回来不能把整节课卡住：这一张记成超时，继续走计时
                self._busy = False
                self._sig_round.emit(datetime.datetime.now().strftime("%H:%M:%S"),
                                     "超时", "—", "AI 超过 3 分钟没回应，这一张跳过", "")
                core.log("检测", "AI 分析超时，已跳过一张")
            else:
                self._on_status("AI 正在分析（%d 秒）…" % int(el), ui.ACCENT)
            return
        if self._db_pending is not None:
            db, self._db_pending = self._db_pending, None
            self._round("涨幅 +%d dB" % db)
            return
        if self._plan_left <= 0:
            # 计划次数拍满了：开了分贝触发就继续监听（老师不点停止就一直看着）
            if self._cfg.get("分贝触发"):
                if not self._plan_done:
                    self._plan_done = True
                    self._on_status(
                        "计划次数已拍完，继续按涨幅监听（≥%d dB 补拍），点「停止检测」结束" %
                        int(self._cfg.get("分贝阈值") or audio.DB_RISE_DEFAULT), ui.OK)
                    core.log("检测", "计划次数已满，转为分贝监听")
                return
            self._finish("已拍满 %d 次" % int(self._cfg.get("次数") or 0), ask_export=True)
            return
        left = self._next_at - time.time()
        if left <= 0:
            if self._late_busy:
                self._on_status("迟到对比还在进行，稍等再拍下一张", ui.ACCENT)
                return
            self._round("定时")
            return
        m, s = int(left // 60), int(left % 60)
        tag = "下次检测 %d 分 %02d 秒" % (m, s)
        tag += "（还差 %d 次）" % self._plan_left
        self._on_status(tag + ("，分贝监听中" if self._mic else ""), ui.OK)

    def _round_if_idle(self):
        if self._running and not self._busy and not self._late_busy:
            self._round("定时")

    def _round(self, trigger):
        self._busy = True
        self._busy_since = time.time()
        # 排下一轮：分贝补拍不占用计划次数
        if trigger == "定时" and self._plan_left > 0:
            self._plan_left -= 1
            self._schedule_next()
        threading.Thread(target=self._round_work, args=(trigger,), daemon=True).start()

    # ---------------- 随机抽查：连续帧:单帧 = 3:1 ----------------
    def _capture_frames(self, seconds, interval):
        """抓帧：重试 CameraFeed，失败退回逐帧 camera_grab。返回 BGR 列表。"""
        frames = []
        count = max(1, int(seconds / max(0.05, interval)) + 1)
        try:
            with core.camera_borrow(DIR_NAME, wait=2.2):
                feed = None
                for attempt in range(3):
                    feed = core.CameraFeed()
                    err = feed.start(1920, 1080)
                    if err:
                        core.log("检测", "摄像头打开失败（第%d次）：%s" % (attempt + 1, err))
                        feed.stop()
                        feed = None
                        time.sleep(1.0)
                        continue
                    # 等第一帧真正到达（最多 2 秒）
                    t1 = time.time()
                    while time.time() - t1 < 2.0 and feed.latest() is None:
                        time.sleep(0.1)
                    if feed.latest() is not None:
                        break
                    core.log("检测", "第%d次没有拿到摄像头首帧" % (attempt + 1))
                    feed.stop()
                    feed = None
                    time.sleep(1.0)
                if feed is not None:
                    for i in range(count):
                        f = feed.latest()
                        if f is not None:
                            frames.append(f.copy())
                        time.sleep(interval)
                    feed.stop()
                if not frames:
                    # 兜底：逐帧抓（打开/关闭设备，慢但可靠）
                    for i in range(count):
                        img, err = core.camera_grab(warm=1, timeout_s=2.0)
                        if img is not None:
                            frames.append(cv2.cvtColor(
                                np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR))
                        else:
                            core.log("检测", "兜底抓帧失败：%s" % err)
                        time.sleep(max(0, interval - 0.2))
        except Exception:
            core.log_exception("检测")
        return frames

    def _grid(self):
        seat = self._seat or seats.load()
        return dualwatch.SeatGrid((seat or {}).get("rows") or 5,
                                  (seat or {}).get("cols") or 6)

    def _focus_recheck(self, answer, imgs):
        """讲话专项复核：只收 ≥96% 的结果，未确认的直接丢弃。"""
        if not imgs:
            return answer
        prompt = recheck_prompt(
            answer,
            "讲话看头朝向/视线是否指向邻座、身体侧倾、多帧持续互动；一人清晰也可报；属实保留",
            FOCUS_MIN, "讲话")
        ans, err = llm.chat(prompt, images=imgs, timeout=60)
        if not ans:
            ans = "[]"
        prev = previous_keys(answer, FOCUS_BEHAVIORS)
        checked = []
        seen = set()
        for o in _parse_json_array(ans):
            if not isinstance(o, dict):
                continue
            if unsure(o):
                continue
            b = behavior_key(o.get("行为") or "")
            if b not in FOCUS_BEHAVIORS:
                continue
            try:
                c = float(o.get("置信度"))
            except Exception:
                c = 0.0
            if c < FOCUS_MIN:
                continue
            where = seat_words(str(o.get("位置") or "—"))
            grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
            grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
            key = (where, b)
            if key not in prev and (grid, b) not in prev:
                continue          # 复核不允许补漏
            if key in seen:
                continue
            seen.add(key)
            evi = str(o.get("证据") or "").strip()
            if not evi or any(x in evi for x in
                    ("可能", "疑似", "不确定", "看不清", "遮挡")):
                continue
            core.log("检测依据", "%s %s %s" % (where, b, evi[:120]))
            checked.append({"位置": where, "网格": grid, "行为": b,
                            "证据": evi,
                            "同伴": str(o.get("同伴") or "").strip(),
                            "穿着": str(o.get("穿着") or o.get("衣服") or "").strip(),
                            "置信度": int(round(c))})
        if not checked:
            return answer          # 复核失败/为空时回退第一遍，避免整组消失
        obj = count.parse_obj(answer or "")
        if isinstance(obj, dict) and ("名单" in obj or obj.get("概率") is not None):
            names = obj.get("名单") if isinstance(obj.get("名单"), list) else []
            keep = [o for o in names if not (
                isinstance(o, dict) and behavior_key(
                    o.get("行为") or obj.get("类型") or "") in FOCUS_BEHAVIORS)]
            merged = keep + checked          # 未确认的讲话直接丢弃
            obj["名单"] = merged
            obj["违纪"] = bool(merged)
            try:
                obj["概率"] = (max(float(obj.get("概率") or 0),
                                 max(x["置信度"] for x in checked))
                               if merged else 0)
            except Exception:
                obj["概率"] = 0
            obj["违纪人数"] = len({str(o.get("位置") or "—")
                                 for o in merged if isinstance(o, dict)})
            return json.dumps(obj, ensure_ascii=False)
        rows = _parse_json_array(answer or "")
        keep = [o for o in rows if not (
            isinstance(o, dict) and behavior_key(o.get("行为") or "") in FOCUS_BEHAVIORS)]
        merged = keep + checked
        return json.dumps(merged, ensure_ascii=False) if merged else "[]"

    def _headturn_recheck(self, answer, imgs):
        """回头专项复核：只保留头部明显转向后/侧方、且与身体朝向不一致的人。"""
        if not imgs:
            return answer
        prompt = recheck_prompt(
            answer,
            "回头=头转向后/侧方、短暂也算；正常看黑板不算；边缘和底部同样要查",
            HEAD_MIN, "回头")
        ans, err = llm.chat(prompt, images=imgs, timeout=60)
        if not ans:
            ans = "[]"
        prev = previous_keys(answer, ("回头",))
        checked = []
        seen = set()
        for o in _parse_json_array(ans):
            if not isinstance(o, dict):
                continue
            if unsure(o):
                continue
            if behavior_key(o.get("行为") or "") != "回头":
                continue
            try:
                c = float(o.get("置信度"))
            except Exception:
                c = 0.0
            if c < HEAD_MIN:
                continue
            where = seat_words(str(o.get("位置") or "—"))
            grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
            grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
            key = (where, "回头")
            if key not in prev and (grid, "回头") not in prev:
                continue          # 复核不允许补漏
            if key in seen:
                continue
            seen.add(key)
            evi = str(o.get("证据") or "").strip()
            if any(x in evi for x in ("低头", "看桌面", "看黑板")):
                continue
            if not any(x in evi for x in ("转", "后脑", "侧后", "侧方", "头部", "头向")):
                continue          # 只写“明显回头”没有可见事实的不算
            if evi:
                core.log("检测依据", "%s %s %s" % (where, "回头", evi[:120]))
            checked.append({"位置": where, "网格": grid, "行为": "回头",
                            "证据": evi,
                            "穿着": str(o.get("穿着") or o.get("衣服") or "").strip(),
                            "置信度": int(round(c))})
        if not checked:
            return answer          # 复核失败/为空时回退第一遍
        obj = count.parse_obj(answer or "")
        if isinstance(obj, dict) and ("名单" in obj or obj.get("概率") is not None):
            names = obj.get("名单") if isinstance(obj.get("名单"), list) else []
            keep = [o for o in names if not (
                isinstance(o, dict) and behavior_key(
                    o.get("行为") or obj.get("类型") or "") == "回头")]
            merged = keep + checked
            obj["名单"] = merged
            if merged:
                obj["违纪"] = True
            else:
                obj["违纪"] = False
                try:
                    obj["概率"] = min(float(obj.get("概率") or 0), 49)
                except Exception:
                    obj["概率"] = 0
            obj["违纪人数"] = len({str(o.get("位置") or "—")
                                 for o in merged if isinstance(o, dict)})
            return json.dumps(obj, ensure_ascii=False)
        rows = _parse_json_array(answer or "")
        keep = [o for o in rows if not (
            isinstance(o, dict) and behavior_key(o.get("行为") or "") == "回头")]
        merged = keep + checked
        return json.dumps(merged, ensure_ascii=False) if merged else "[]"

    def _other_recheck(self, answer, imgs):
        """其它状态独立复核：玩、不认真、不高效、东张西望、走神等。"""
        if not imgs:
            return answer
        prompt = recheck_prompt(
            answer,
            "非讲话行为：东张西望/小动作/明显在玩/不认真/不高效/交头接耳/传纸条/手机/睡觉/走神/离座/吃东西",
            OTHER_MIN, "东张西望")
        ans, err = llm.chat(prompt, images=imgs, timeout=60)
        if not ans:
            ans = "[]"
        prev = previous_keys(answer, OTHER_BEHAVIORS)
        checked = []
        seen = set()
        for o in _parse_json_array(ans):
            if not isinstance(o, dict):
                continue
            if unsure(o):
                continue
            b = behavior_key(o.get("行为") or "")
            if b not in OTHER_BEHAVIORS:
                continue
            try:
                c = float(o.get("置信度"))
            except Exception:
                c = 0.0
            if c < OTHER_MIN:
                continue
            where = seat_words(str(o.get("位置") or "—"))
            grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
            grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
            key = (where, b)
            if key not in prev and (grid, b) not in prev:
                continue          # 复核不允许补漏
            if key in seen:
                continue
            seen.add(key)
            evi = str(o.get("证据") or "").strip()
            if evi:
                core.log("检测依据", "%s %s %s" % (where, b, evi[:120]))
            checked.append({"位置": where, "网格": grid, "行为": b,
                            "证据": evi,
                            "穿着": str(o.get("穿着") or o.get("衣服") or "").strip(),
                            "置信度": int(round(c))})
        if not checked:
            return answer          # 复核失败/为空时回退第一遍
        obj = count.parse_obj(answer or "")
        if isinstance(obj, dict) and ("名单" in obj or obj.get("概率") is not None):
            names = obj.get("名单") if isinstance(obj.get("名单"), list) else []
            keep = [o for o in names if not (
                isinstance(o, dict) and behavior_key(
                    o.get("行为") or obj.get("类型") or "") in OTHER_BEHAVIORS)]
            merged = keep + checked      # 未确认的其它行为直接丢弃
            obj["名单"] = merged
            obj["违纪"] = bool(merged)
            try:
                obj["概率"] = max(float(obj.get("概率") or 0),
                                 max(x["置信度"] for x in checked))
            except Exception:
                pass
            obj["违纪人数"] = len({str(o.get("位置") or "—")
                                 for o in merged if isinstance(o, dict)})
            return json.dumps(obj, ensure_ascii=False)
        rows = _parse_json_array(answer or "")
        keep = [o for o in rows if not (
            isinstance(o, dict) and behavior_key(o.get("行为") or "") in OTHER_BEHAVIORS)]
        merged = keep + checked
        return json.dumps(merged, ensure_ascii=False) if merged else "[]"

    def _annotate_ref(self, ref, boxes):
        """按 AI 返回的网格画框，返回指向标注图的 ref。失败则原样返回。"""
        if not ref:
            return ref
        try:
            parts = str(ref).split("|")
            src = ""
            for p in parts:
                if p and os.path.isfile(p):
                    src = p
                    break
            if not src or "_AI标注" in os.path.basename(src):
                return ref
            base = os.path.basename(src)
            has_grid = ("_网格" in base or base.startswith(
                ("seewo_round_", "seewo_db_", "seewo_peak_")))
            if not boxes and has_grid:
                return ref
            day = self._session_dir or os.path.join(
                core.sub(DIR_NAME), datetime.date.today().isoformat())
            os.makedirs(day, exist_ok=True)
            out = os.path.join(day, datetime.datetime.now().strftime(
                "%H%M%S_%f")[:10] + "_AI标注.png")
            with_grid = not has_grid
            core.annotate_grid_boxes(src, boxes, out, with_grid=with_grid)
            return "%s|%s" % (parts[0], out)
        except Exception:
            core.log_exception("检测标注")
            return ref

    def _emit_llm_rows(self, t, trigger, answer, ref=""):
        obj = count.parse_obj(answer or "")
        if isinstance(obj, dict) and obj.get("概率") is not None:
            try:
                prob = float(obj.get("概率"))
            except Exception:
                prob = 0.0
            kind = str(obj.get("类型") or "")
            key = (kind, str(obj.get("名单") or "")[:80])
            prev = self._prob_ema.get(key)
            prob = prob if prev is None else (0.6 * prev + 0.4 * prob)  # EMA 平滑
            self._prob_ema[key] = prob
            if prob >= VIOLATION_MIN:
                names = obj.get("名单") or []
                # 人数：优先 AI 给的违纪人数字段，否则按名单里的不同座位算
                try:
                    n_bad = int(obj.get("违纪人数") or obj.get("违规人数") or 0)
                except Exception:
                    n_bad = 0
                if n_bad <= 0 and isinstance(names, list):
                    seats_found = set()
                    for o in names:
                        if isinstance(o, dict):
                            seats_found.add(str(o.get("位置") or "—"))
                    n_bad = len(seats_found)
                if n_bad <= 0 and obj.get("违纪"):
                    n_bad = 1
                self._sig_badge.emit(n_bad)
                detail = []
                reasons = []
                ordered = []
                if isinstance(names, list):
                    ordered = sorted(
                        [o for o in names if isinstance(o, dict)],
                        key=lambda o: focus_rank(behavior_key(
                            o.get("行为") or kind)))
                if ordered:
                    for o in ordered[:6]:
                        if isinstance(o, dict):
                            where = str(o.get("位置") or "—")
                            grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                            grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
                            if grid and grid not in where:
                                where = "%s·%s" % (where, grid)
                            cloth = str(o.get("穿着") or o.get("衣服") or "").strip()
                            mate = str(o.get("同伴") or "").strip()
                            evi = str(o.get("证据") or "").strip()
                            if evi:
                                core.log("检测依据", "%s %s %s" % (
                                    where, o.get("行为") or kind, evi[:120]))
                                reasons.append("%s：%s" % (where, evi))
                            detail.append("%s %s%s%s" % (
                                where, o.get("行为") or kind,
                                ("（%s）" % cloth) if cloth else "",
                                ("·同伴%s" % mate) if mate else ""))
                            phrase = BEHAVIOR_PHRASE.get(
                                behavior_key(o.get("行为") or kind))
                            if phrase and self._cfg.get("弹窗提醒"):
                                self._sig_alert.emit("课堂行为提醒",
                                    "%s同学，不要%s" % (where, phrase), ui.DANGER)
                desc = "云端：%s（违纪概率 %.0f%%）" % (kind or "违纪", prob)
                if detail:
                    desc += " · " + "；".join(detail)
                boxes = []
                if ordered:
                    for o in ordered:
                        if isinstance(o, dict):
                            g = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                            if g:
                                evi_box = str(o.get("证据") or "").strip()
                                label = behavior_key(o.get("行为") or kind)
                                if evi_box:
                                    label += " " + evi_box[:14]
                                boxes.append((g, label))
                if reasons:
                    self._evidence_cache[(t, "—", desc)] = "；".join(reasons)[:400]
                self._sig_round.emit(t, trigger, "—", desc,
                                     self._annotate_ref(ref, boxes))
            else:
                self._sig_badge.emit(0)
                self._sig_round.emit(t, trigger, "—",
                                     "云端：未发现违纪（概率 %.0f%%）" % prob,
                                     self._annotate_ref(ref, []))
            return
        rows = _parse_json_array(answer or "")
        if rows:
            prepared = []
            boxes = []
            for o in rows:
                if not isinstance(o, dict):
                    continue
                where = seat_words(str(o.get("位置") or o.get("seat") or
                                       o.get("位置描述") or "—"))
                grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
                if grid and grid not in where:
                    where = "%s·%s" % (where, grid)
                behavior = behavior_key(o.get("行为") or o.get("行为描述") or "")
                cloth = str(o.get("穿着") or o.get("衣服") or "").strip()
                evi2 = str(o.get("证据") or "").strip()
                if evi2:
                    core.log("检测依据", "%s %s %s" % (where, behavior, evi2[:120]))
                prepared.append((where, behavior, cloth, evi2))
                if grid:
                    label = behavior + ((" " + evi2[:14]) if evi2 else "")
                    boxes.append((grid, label))
            prepared.sort(key=lambda x: focus_rank(x[1]))
            ref2 = self._annotate_ref(ref, boxes)
            for where, behavior, cloth, evi2 in prepared:
                desc = (behavior or "") + (("（%s）" % cloth) if cloth else "")
                if evi2:
                    self._evidence_cache[(t, where, desc)] = evi2[:400]
                self._sig_round.emit(t, trigger, where, desc, ref2)
                phrase = BEHAVIOR_PHRASE.get(behavior)
                if phrase and self._cfg.get("弹窗提醒"):
                    self._sig_alert.emit("课堂行为提醒",
                                         "%s同学，不要%s" % (where, phrase),
                                         ui.DANGER)
        elif _explicit_empty(answer or ""):
            self._sig_round.emit(t, trigger, "—", "都在座位上",
                                 self._annotate_ref(ref, []))
        else:
            core.log("检测", "云端未按格式回答：%s" % " ".join((answer or "").split())[:300])
            self._sig_round.emit(t, trigger, "—", ai_note(answer), ref)

    def _round_work(self, trigger):
        t = datetime.datetime.now().strftime("%H:%M:%S")
        imgs = []
        try:
            # 连续帧:单帧 = 3:1；多帧窗口固定 2.5 秒（5 帧，约 0.625s 一帧）
            continuous = random.random() < 0.75
            count = 5 if continuous else 1
            interval = 0.625 if continuous else 0.5
            span = 2.5 if continuous else 0.5
            self._sig_status.emit(
                ("随机抽查：5 帧连续分析（2.5 秒）…" if continuous
                 else "随机抽查：单帧分析…"), ui.ACCENT)
            frames = self._capture_frames(span, interval)
            if not frames:
                self._sig_round.emit(t, trigger, "—", "摄像头没有画面", "")
                return
            from PIL import Image
            kept = []
            for i, fr in enumerate(frames[:count]):
                path = os.path.join(tempfile.gettempdir(),
                                    "seewo_round_%d_%d.png" % (i, int(time.time() * 1000)))
                try:
                    pil = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
                    core.grid_overlay(pil).save(path, "PNG")
                    imgs.append(path)
                    # 本地留存（默认开启）：写进当天的课堂检测目录
                    if self._cfg.get("图片落盘") and self._session_dir:
                        try:
                            os.makedirs(self._session_dir, exist_ok=True)
                            keep = os.path.join(
                                self._session_dir,
                                datetime.datetime.now().strftime("%H%M%S_%f") +
                                "_抽查%d_网格.png" % i)
                            core.grid_overlay(pil).save(keep, "PNG")
                            kept.append(keep)
                        except Exception:
                            core.log_exception("检测")
                except Exception:
                    pass
            if not imgs:
                self._sig_round.emit(t, trigger, "—", "没有可用的照片", "")
                return
            if continuous:
                scene = "同一间教室在2.5秒内连续拍的5张照片（带网格），按时间顺序观察动作变化。\n"
            else:
                scene = "教室照片（带网格）。\n"
            answer, err = parallel_detect(
                imgs,
                "只检查画面左右边缘和底部最后两行，不要判中间区域。\n",
                "只检查画面中间区域，不要判左右边缘和底部。\n")
            if not answer:
                self._sig_status.emit("识别失败（%s）" % (err or "")[:40], ui.DANGER)
                return
            answer = self._focus_recheck(answer, imgs)  # 讲话强制复核
            if self._cfg.get("复核"):
                answer = self._headturn_recheck(answer, imgs)
                answer = self._other_recheck(answer, imgs)
            ref_imgs = kept or imgs[:1]
            self._emit_llm_rows(
                t, trigger + ("·5帧连续" if continuous else "·单帧"), answer,
                ("5帧连续" if continuous else "单帧") +
                ("|" + "|".join(ref_imgs) if ref_imgs else ""))
            self._idle_evidence = ""
            core.log("检测", "%s抽查：%s" % ("5帧连续" if continuous else "单帧",
                                            " ".join(answer.split())[:200]))
        except Exception as e:
            core.log_exception("检测")
            self._sig_status.emit("异常：%s" % e, ui.DANGER)
        finally:
            for p in imgs:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
            self._busy = False

    # ---------------- 分贝触发：相隔 2 秒两张交云端 ----------------
    def _db_vision_work(self, rise):
        t = datetime.datetime.now().strftime("%H:%M:%S")
        paths = []
        try:
            imgs = []
            for i in range(2):
                with core.camera_borrow(DIR_NAME):
                    img, err = core.camera_grab(warm=1, timeout_s=2.0)
                if img is None:
                    continue
                path = os.path.join(tempfile.gettempdir(),
                                    "seewo_db_%d_%d.png" % (i, int(time.time() * 1000)))
                core.grid_overlay(img).save(path, "PNG")
                paths.append(path)
                imgs.append(path)
                if i == 0:
                    time.sleep(2.0)
            if len(imgs) < 2:
                self._sig_round.emit(t, "分贝触发", "—",
                                     "没能取到两张照片（涨幅 +%d dB）" % rise, "")
                return
            answer, err = parallel_detect(
                imgs,
                "同一间教室相隔2秒的两张照片；只查左右边缘和底部，涨幅+%d dB。\n"
                % int(rise),
                "同一间教室相隔2秒的两张照片；只查中间区域，涨幅+%d dB。\n"
                % int(rise))
            if answer:
                answer = self._focus_recheck(answer, imgs)  # 讲话强制复核
                if self._cfg.get("复核"):
                    answer = self._headturn_recheck(answer, imgs)
                    answer = self._other_recheck(answer, imgs)
                self._emit_llm_rows(t, "分贝触发", answer,
                                    "涨幅+%ddB|%s" % (rise, imgs[0]))
            else:
                self._sig_round.emit(t, "分贝触发", "—",
                                     "云端识别失败（%s）" % (err or "")[:40], "")
        except Exception as e:
            core.log_exception("检测")
            self._sig_status.emit("分贝识别异常：%s" % e, ui.DANGER)
        finally:
            for p in paths:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass

    # ---------------- 空闲：10 秒本地预分析，顺带进下次云端调用 ----------------
    def _idle_work(self):
        """QTimer 在 GUI 线程触发：只做判断，绝不在这里抓摄像头。"""
        if not self._cfg.get("双模式"):     # 本地模型默认关闭
            return
        if (not self._running or self._busy or self._late_busy or
                self._debug_busy or self._idle_busy):
            return
        self._idle_busy = True
        threading.Thread(target=self._idle_work_thread, daemon=True).start()

    def _idle_work_thread(self):
        try:
            frames = self._capture_frames(3.0, 0.3)
            if not frames:
                return
            ev, _st = dualwatch._analyze_frames(frames, self._grid())
            self._idle_evidence = dualwatch.semantic_prompt(ev) if ev else ""
        except Exception:
            core.log_exception("检测")
        finally:
            self._idle_busy = False

    # ---------------- 调试：手动上传图片 ----------------
    def _debug_pick(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择测试图片", "", "图片 (*.jpg *.jpeg *.png *.webp)")
        if not path:
            return
        if self._debug_busy:
            self._on_status("上一次测试还在跑，稍等", ui.WARN)
            return
        self._debug_busy = True
        self.test_btn.setEnabled(False)
        self._on_status("正在识别测试图片…", ui.ACCENT)
        threading.Thread(target=self._debug_work, args=(path,), daemon=True).start()

    def _debug_work(self, path):
        try:
            local, err = count.ensure_local(path)
            if not local:
                self._sig_status.emit("图片打不开：" + err, ui.DANGER)
                return
            seat = self._seat or seats.load()
            grid_path = os.path.join(tempfile.gettempdir(),
                                     "seewo_test_grid_%d.png" % int(time.time() * 1000))
            core.save_grid(local, grid_path)
            answer, err = parallel_detect(
                [grid_path],
                "只检查画面左右边缘和底部最后两行，不要判中间区域。\n",
                "只检查画面中间区域，不要判左右边缘和底部。\n")
            if not answer:
                core.log("检测", "测试图片识别失败：%s" % err)
                self._sig_status.emit("识别失败（详见日志）", ui.DANGER)
                return
            answer = self._focus_recheck(answer, [grid_path])  # 讲话强制复核
            if self._cfg.get("复核"):
                answer = self._headturn_recheck(answer, [grid_path])
                answer = self._other_recheck(answer, [grid_path])
            t = datetime.datetime.now().strftime("%H:%M:%S")
            rows = _parse_json_array(answer)
            boxes = []
            if rows:
                for o in rows:
                    if isinstance(o, dict):
                        g = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                        if g:
                            boxes.append((g, behavior_key(
                                o.get("行为") or o.get("行为描述") or "")))
                ref2 = self._annotate_ref(path, boxes)
                for o in rows:
                    if not isinstance(o, dict):
                        continue
                    where = seat_words(
                        str(o.get("位置") or o.get("seat") or o.get("位置描述") or "—"))
                    grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                    grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
                    if grid and grid not in where:
                        where = "%s·%s" % (where, grid)
                    behavior = behavior_key(o.get("行为") or o.get("行为描述") or "")
                    cloth = str(o.get("穿着") or o.get("衣服") or "").strip()
                    desc = (behavior or "") + (("（%s）" % cloth) if cloth else "")
                    self._sig_round.emit(t, "测试", where, desc, ref2)
                    phrase = BEHAVIOR_PHRASE.get(behavior)
                    if phrase and self._cfg.get("弹窗提醒"):
                        self._sig_alert.emit(
                            "课堂行为提醒",
                            "%s同学，不要%s" % (where, phrase), ui.DANGER)
            elif _explicit_empty(answer):
                self._sig_round.emit(t, "测试", "—", "都在座位上",
                                     self._annotate_ref(path, []))
            else:
                core.log("检测", "测试图片 AI 未按格式回答：%s" % " ".join(answer.split())[:300])
                self._sig_round.emit(t, "测试", "—", ai_note(answer),
                                     self._annotate_ref(path, []))
            self._sig_status.emit("测试图片识别完成", ui.OK)
        except Exception as e:
            core.log_exception("检测")
            self._sig_status.emit("测试异常：%s" % e, ui.DANGER)
        finally:
            try:
                if "grid_path" in locals() and os.path.exists(grid_path):
                    os.remove(grid_path)
            except Exception:
                pass
            self._debug_busy = False
            self._deliver.emit(lambda: self.test_btn.setEnabled(True))

    # ---------------- 本地片段：10 秒 75 帧连续动作分析 ----------------
    def _clip_pick(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", "", "视频 (*.mp4 *.avi *.mov *.mkv *.webm)")
        if not path:
            return
        if self._debug_busy:
            self._clip_cancel = True
            self._on_status("正在取消…", ui.WARN)
            return
        self._clip_cancel = False
        self._debug_busy = True
        self.test_btn.setEnabled(False)
        self.clip_btn.setText("取消")
        self._on_status("本地深度分析中：300 帧 / 20 组…", ui.ACCENT)
        threading.Thread(target=self._clip_work, args=(path,), daemon=True).start()

    def _clip_work(self, path):
        self._lower_priority()
        try:
            seat = self._seat or seats.load()
            grid = dualwatch.SeatGrid((seat or {}).get("rows") or 5,
                                      (seat or {}).get("cols") or 6)
            # 300 帧 / 20 组 / 每组连续 15 帧（0.3s 一帧）/ 随机起点 / 2 组并行
            res = dualwatch.analyze_deep(
                path, grid, total_frames=300, groups=20, step_sec=0.3, parallel=2,
                progress=lambda d, n: self._sig_status.emit(
                    "本地分析 %d/%d 组…" % (d, n), ui.ACCENT),
                cancel=lambda: self._clip_cancel)
            groups = res.get("groups") or []
            total_ev = 0
            verdicts = {}
            if summary_placeholder := res.get("summary_text"):
                self._sig_status.emit("云端逐组判断是否违纪…", ui.ACCENT)
                vprompt = ("下面是课堂视频 20 组本地证据。请逐组判断是否构成课堂违纪"
                           "（讲话、离座、吃东西、玩东西、交头接耳、回头、传纸条等）。\n"
                           "只输出 JSON 数组，每项形如 "
                           '{\"组\": 编号, \"违纪\": true 或 false, '
                           '\"类型\": \"行为或空\", \"置信度\": 0.0 到 1.0}\n'
                           "证据：\n" + summary_placeholder)
                vans, verr = llm.chat(vprompt, timeout=120)
                for o in count.parse_arr(vans or ""):
                    try:
                        verdicts[int(o.get("组"))] = o
                    except Exception:
                        pass
            for gobj in groups:
                v = verdicts.get(int(gobj.get("组") or 0))
                vtag = self._verdict_tag(
                    None if v is None else bool(v.get("违纪")), v)
                # 本地视频：时间列写视频时间轴（该组窗口），不写电脑时钟
                win = str(gobj.get("窗口") or "—")
                for ev in gobj.get("events") or []:
                    total_ev += 1
                    desc = str(ev.get("类型") or "")
                    extra = []
                    for k in ("在场率", "动作", "pitch", "yaw", "方差", "样本"):
                        if ev.get(k) is not None:
                            extra.append("%s=%s" % (k, ev[k]))
                    if extra:
                        desc += "（" + "，".join(extra) + "）"
                    desc += vtag
                    self._sig_round.emit(win, "深度%02d" % int(gobj.get("组") or 0),
                                         ev.get("座位") or "—", desc, "")
                if not (gobj.get("events") or []) and v is not None and bool(v.get("违纪")):
                    self._sig_round.emit(win, "深度%02d" % int(gobj.get("组") or 0),
                                         "—", "本地无明显动作" + vtag, "")
            summary = res.get("summary_text") or ""
            if not summary:
                self._sig_status.emit("本地分析没有结果", ui.WARN)
                return
            self._sig_status.emit("云端综合 %d 组结论…" % len(groups), ui.ACCENT)
            prompt = ("下面是课堂视频的本地分析证据（按 20 组连续片段整理，图片没有上传）：\n"
                      "%s\n"
                      "请综合判断：整体课堂纪律如何、哪些座位/行为需要提醒、可信度如何。"
                      "只根据这些证据说，不要编造画面细节。" % summary)
            ans, err = llm.chat(prompt, timeout=120)
            if ans:
                self._sig_round.emit("全片", "AI 综合", "全课",
                                     " ".join(ans.split())[:300], "")
            else:
                self._sig_round.emit("全片", "AI 综合", "全课",
                                     "联网归纳失败：" + str(err)[:60], "")
            # 音轨峰值：最响 / 第二响处抽帧，交云端 VL 识别（不走本地模型）
            self._sig_status.emit("扫描音轨分贝峰值…", ui.ACCENT)
            try:
                peaks = dualwatch.audio_peaks(path, top=2)
            except Exception:
                peaks = []
            seat2 = self._seat or seats.load()
            for pi, (sec, db) in enumerate(peaks):
                frame = dualwatch.frame_at(path, sec)
                if frame is None:
                    continue
                import cv2
                self._sig_status.emit(
                    "云端识别%s帧…" % ("分贝最高" if pi == 0 else "分贝第二"),
                    ui.ACCENT)
                tmp = os.path.join(tempfile.gettempdir(),
                                   "seewo_peak_%d.png" % int(time.time() * 1000))
                ans = None
                try:
                    from PIL import Image as _PILImage
                    _pil = _PILImage.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                    core.grid_overlay(_pil).save(tmp, "PNG")
                    prompt = ANALYZE_PROMPT.format(path=tmp, seat=seats.text(seat2),
                                                   seat_hint=seats.hint(seat2))
                    ans, err = llm.chat(prompt, images=[tmp], timeout=120)
                finally:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except Exception:
                        pass
                label = ("分贝最高" if pi == 0 else
                         ("分贝第二" if pi == 1 else "分贝峰值%d" % (pi + 1)))
                vtime = "%02d:%04.1f" % (sec // 60, sec % 60)
                rows = _parse_json_array(ans or "")
                if rows:
                    for o in rows:
                        beh = str(o.get("行为") or o.get("行为描述") or "")
                        cloth = str(o.get("穿着") or o.get("衣服") or "").strip()
                        if beh:
                            desc = beh + (("·" + cloth) if cloth else "") + ("（%.1f dB）" % db)
                        else:
                            desc = (cloth + "（%.1f dB）" % db) if cloth else ("（%.1f dB）" % db)
                        where = str(o.get("位置") or "—")
                        grid = grid_norm(o.get("网格") or o.get("格位") or o.get("位置"))
                        grid = fix_grid_side(grid, o.get("左右") or o.get("位置"))
                        if grid and grid not in where:
                            where = "%s·%s" % (where, grid)
                        self._sig_round.emit(vtime, label, where, desc, "")
                elif _explicit_empty(ans or ""):
                    self._sig_round.emit(vtime, label, "—",
                                         "云端：无异常（%.1f dB）" % db, "")
                else:
                    core.log("检测", "分贝峰值云端识别未按格式：%s" %
                             " ".join((ans or "").split())[:300])
                    self._sig_round.emit(vtime, label, "—",
                                         "云端识别异常（详见日志，%.1f dB）" % db, "")
            if self._clip_cancel:
                self._sig_status.emit("已取消（已完成 %d 组）" % len(groups), ui.WARN)
            else:
                self._sig_status.emit("深度分析完成：%d 组，%d 个本地事件，%d 个分贝峰值" % (
                    len(groups), total_ev, len(peaks)), ui.OK)
            core.log("检测", "深度分析 %s：%d 组，%d 事件" % (
                os.path.basename(path), len(groups), total_ev))
        except Exception as e:
            core.log_exception("检测")
            self._sig_status.emit("深度分析失败：%s" % e, ui.DANGER)
        finally:
            self._debug_busy = False
            self._deliver.emit(lambda: (self.test_btn.setEnabled(True),
                                        self.clip_btn.setEnabled(True),
                                        self.clip_btn.setText("视频测试")))

    # ---------------- 表格 ----------------
    @staticmethod
    def _lower_priority():
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetThreadPriority(k32.GetCurrentThread(), -1)  # BELOW_NORMAL
        except Exception:
            pass

    def _cloud_verdict(self, text):
        """把一段本地证据交给云端判断是否违纪。返回 (True/False/None, obj)。"""
        prompt = ("判断下面这条课堂本地证据是否构成违纪（讲话、离座、吃东西、"
                  "玩东西、交头接耳、回头、传纸条等）。\n"
                  "只输出 JSON：{\"违纪\": true 或 false, \"类型\": \"行为或空\", "
                  "\"置信度\": 0.0 到 1.0}\n证据：\n" + str(text)[:800])
        ans, err = llm.chat(prompt, timeout=60)
        obj = count.parse_obj(ans or "")
        if not obj:
            return None, None
        return bool(obj.get("违纪")), obj

    def _verdict_tag(self, viol, obj):
        if viol is True:
            tag = "｜云端：违纪"
            if obj and obj.get("类型"):
                tag += "·" + str(obj.get("类型"))
        elif viol is False:
            tag = "｜云端：未违纪"
        else:
            tag = "｜云端：待确认"
        if obj and obj.get("置信度") is not None:
            try:
                tag += " %.0f%%" % (float(obj.get("置信度")) * 100)
            except Exception:
                pass
        return tag

    def _show_alert(self, title, phrase, color):
        _ALERTS.show(title, phrase, color)

    def _on_round(self, t, trigger, where, desc, path):
        img_path = ""
        if path:
            parts = str(path).split("|")
            for candidate in parts[1:]:
                if candidate and os.path.isfile(candidate):
                    img_path = candidate
                    break
        rec = {"时间": t, "触发": trigger, "位置": where,
               "描述": desc, "图片": img_path}
        self._records.append(rec)
        r = self.table.rowCount()
        self.table.insertRow(r)
        cells = [t, trigger, where, desc]
        quiet = ("—", "都在座位上", "没有新增")
        for c, text in enumerate(cells):
            it = QTableWidgetItem(text)
            it.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            reason = self._evidence_cache.get((t, where, desc), "")
            if reason:
                it.setToolTip("AI依据：" + reason)
            if c == 0:
                it.setData(Qt.UserRole, img_path)
            if c >= 2 and text not in quiet:
                it.setForeground(Qt.red)
            self.table.setItem(r, c, it)
        self.table.resizeRowToContents(r)
        self.table.scrollToBottom()
        self._count_lbl_refresh()
        self._on_status("检测完成 %s" % t, ui.OK)
        core.log("检测", "%s %s %s %s" % (t, trigger, where, desc[:60]))
        if self._events is not None and where not in ("—", "") and "都在座位上" not in desc:
            kind = desc.split(" · ")[-1] if " · " in desc else desc
            rec = self._events.add({"座位": where, "类型": kind, "ts": time.time()}, "云端")
            if "本地" in (rec.get("来源") or []):
                self._on_status("双模一致：%s（置信 %d%%）" % (
                    rec.get("座位"), int(round(rec.get("置信度", 0.6) * 100))), ui.OK)

    def _badge_clicked(self):
        try:
            if self._badge is not None:
                self._badge.close()
                self._badge = None
        except Exception:
            pass
        core.minimize_all_windows()
        self._on_status("已隐藏悬浮球并最小化 TS SPARK 窗口", ui.SUB)

    def _set_badge(self, n):
        if self._badge is not None:
            self._badge.set_count(n)

    def _count_lbl_refresh(self):
        counts = {}
        for rec in self._records:
            desc = str(rec.get("描述") or "")
            for label in BEHAVIOR_ALL:
                if label in desc:
                    counts[label] = counts.get(label, 0) + 1
        top = " ".join("%s%d" % (k, v) for k, v in
                       sorted(counts.items(), key=lambda x: -x[1])[:4])
        self.count_lbl.setText("记录 %d 条%s · 仅留今天" % (
            len(self._records), (" · " + top) if top else ""))

    def _current_photo(self):
        r = self.table.currentRow()
        if r < 0 and self.table.rowCount():
            r = self.table.rowCount() - 1
        if r < 0:
            return None
        it = self.table.item(r, 0)
        return it.data(Qt.UserRole) if it else None

    def _open_records(self):
        day = self._session_dir or os.path.join(
            self._shots_dir, datetime.date.today().isoformat())
        if not os.path.isdir(day):
            os.makedirs(day, exist_ok=True)
        try:
            os.startfile(day)
        except Exception as e:
            self._on_status("打不开记录文件夹：%s" % e, ui.DANGER)

    def _open_photo(self):
        token = self._current_photo()
        if not token:
            self._on_status("这一行没有对应的照片", ui.WARN)
            return
        token = str(token)
        if os.path.isfile(token):
            try:
                os.startfile(token)
                return
            except Exception as e:
                self._on_status("打不开图片：%s" % e, ui.DANGER)
                return
        img = self._images.get(token)
        if img is None:
            try:
                day = self._session_dir or os.path.join(
                    self._shots_dir, datetime.date.today().isoformat())
                os.makedirs(day, exist_ok=True)
                os.startfile(day)
                self._on_status("单图已释放，已打开当天记录文件夹", ui.SUB)
            except Exception:
                self._on_status("未找到单图，已打开记录目录", ui.WARN)
            return
        try:
            tmp = os.path.join(tempfile.gettempdir(),
                               "seewo_view_%d.png" % int(time.time() * 1000))
            img.save(tmp, "PNG")
            os.startfile(tmp)
        except Exception as e:
            self._on_status("打不开图片：%s" % e, ui.DANGER)

    # ---------------- 导出 ----------------
    def _export(self, force=False):
        if not self._records:
            if force:
                QMessageBox.information(self, "课堂检测", "还没有记录。")
            return
        if not force and not self._cfg.get("自动导出", True):
            return
        self._on_status("正在导出 MD / Excel…", ui.ACCENT)
        threading.Thread(target=self._export_work, daemon=True).start()

    def _records_text(self):
        lines = ["| 时间 | 触发 | 位置 | 描述 |", "| --- | --- | --- | --- |"]
        for r in self._records:
            lines.append("| %s | %s | %s | %s |" % (
                r["时间"], r["触发"],
                str(r["位置"]).replace("|", "/"),
                str(r["描述"]).replace("|", "/")))
        return "\n".join(lines)

    def _export_work(self):
        try:
            day = self._session_dir or core.sub(DIR_NAME)
            os.makedirs(day, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
            base = os.path.join(day, "课堂检测记录_" + stamp)
            md_path, xls_path = base + ".md", base + ".xlsx"
            table = self._records_text()
            ok_md, ok_xls = self._write_files_local(md_path, xls_path, table)
            if not (ok_md and ok_xls):
                self._sig_status.emit("导出失败：文件写入不成功", ui.DANGER)
                return
            core.log("检测", "导出 MD/Excel（本地）→ %s" % base)
            self._sig_status.emit("已导出：%s（.md / .xlsx）" % os.path.basename(base), ui.OK)
        except Exception as e:
            core.log_exception("检测导出")
            self._sig_status.emit("导出异常：%s" % e, ui.DANGER)

    def _write_files_local(self, md_path, xls_path, table):
        ok_md = ok_xls = False
        try:
            with open(md_path, "w", encoding="utf-8") as f:
                f.write("# 课堂检测记录\n\n共 %d 条。\n\n%s\n" % (len(self._records), table))
            ok_md = True
        except Exception:
            pass
        try:
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            ws.title = "课堂检测"
            ws.append(["时间", "触发", "位置", "描述"])
            for r in self._records:
                ws.append([r["时间"], r["触发"], r["位置"], r["描述"]])
            wb.save(xls_path)
            ok_xls = True
        except Exception:
            # 没有 openpyxl 就退成 CSV（Excel 一样能打开）
            try:
                with open(xls_path.replace(".xlsx", ".csv"), "w",
                          encoding="utf-8-sig", newline="") as f:
                    import csv
                    w = csv.writer(f)
                    w.writerow(["时间", "触发", "位置", "描述"])
                    for r in self._records:
                        w.writerow([r["时间"], r["触发"], r["位置"], r["描述"]])
            except Exception:
                pass
        return ok_md, ok_xls

    # ---------------- 状态 ----------------
    def _on_status(self, text, color):
        self.state.setText(text)
        self.state.setStyleSheet("color: %s;" % color)

    def closeEvent(self, e):
        if self._running:
            self._finish("窗口关闭，已停止")
        self._stop_mic()
        super().closeEvent(e)
