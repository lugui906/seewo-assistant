"""座位图：拍一张照片，让 Aaim 数出「几排、每排几座」，存成 JSON。

课堂检测和设置中心都用这里：位置报阵列坐标 (x, y)（x=列，y=排），
前提是有一份座位排列；没有就退回按画面方位描述。
"""
import datetime
import json
import os
import re

import core
import llm

DIR_NAME = "课堂检测"

SEAT_PROMPT = (
    "这是一张教室座位图照片（文件路径：{path}）。请数出学生的座位排列：\n"
    "1. 一共有几排（从讲台往教室后方数）；\n"
    "2. 每排大约多少个座位；\n"
    "3. 排列是否规整，有没有空位、过道、靠窗/靠门的位置特别好认。\n"
    "坐标约定：列号 x 从左到右、排号 y 从讲台往后。报位置时写成「第y排第x列」，措辞自拟但必须带排和列。\n"
    '注意：画面中若两个人重叠或互相遮挡，要当作两个不同的人分别记录；按各自的衣服颜色和座位位置区分，不要把两人的衣服、动作、座位混在一起，也不要漏掉被挡住的人，或把一个人拆成两个。'
"只输出 JSON：{{\"rows\": 排数, \"cols\": 每排座位数, \"note\": \"一句话说明\"}}，"
    "不要输出别的文字。"
)


def path():
    return os.path.join(core.sub(DIR_NAME), "座位图.json")


def load():
    try:
        with open(path(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def save(data):
    p = path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    md = os.path.join(os.path.dirname(p), "座位图.md")
    try:
        with open(md, "w", encoding="utf-8") as f:
            f.write("# 座位图\n\n- 排数（y）：%s\n- 每排列数（x）：%s\n"
                    "- 说明：%s\n- 来源图片：%s\n- 生成时间：%s\n" % (
                        data.get("rows"), data.get("cols"), data.get("note"),
                        os.path.basename(str(data.get("image") or "")), data.get("ts")))
    except Exception:
        pass


def summary(seat):
    """一句「5 排 × 6 座」这种摘要，界面上用。"""
    s = seat or {}
    rows, cols = s.get("rows"), s.get("cols")
    if not rows:
        return "还没有座位图"
    return "座位图 y=1~%s 排 × x=1~%s 座" % (rows, cols)


def text(seat):
    """给 AI 看的座位说明。"""
    s = seat or {}
    rows, cols = s.get("rows"), s.get("cols")
    if not rows:
        return "（还没有座位图，位置按画面方位估计）"
    note = s.get("note") or ""
    return ("本班座位：共 %s 排（前→后），每排约 %s 列（左→右）。位置请说「第N排第M列」，措辞自拟但必须带排和列。%s" % (rows, cols, note))


def hint(seat):
    """提示词里那句「（本班座位图：5 排 × 6 座）」。"""
    s = seat or {}
    if not s.get("rows"):
        return ""
    return "（本班 %s 排 × %s 列）" % (s.get("rows"), s.get("cols"))


def seat_words(where):
    """把 (x=5, y=3) 转成「第3排第5列」；本来就是中文就原样返回。"""
    m = re.search(r'[（(]?\s*x\s*=\s*(\d+)\s*[,， ]\s*y\s*=\s*(\d+)\s*[)）]?',
                  str(where), re.I)
    if m:
        return "第%s排第%s列" % (m.group(2), m.group(1))
    return str(where)


def _parse_obj(t):
    if not t:
        return None
    s = t.strip()
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        try:
            o = json.loads(s[a:b + 1])
            if isinstance(o, dict):
                return o
        except Exception:
            pass
    return None


def record_from_file(src, progress=None):
    """从已有图片文件分析座位图（不占摄像头）。返回 (data, err)。"""
    def say(t):
        if progress:
            try:
                progress(t)
            except Exception:
                pass

    if not src or not os.path.isfile(src):
        return None, "文件不存在"
    say("正在分析座位图…")
    return _analyze_file(src)


def _analyze_file(src):
    local = src
    if os.path.splitext(src)[1].lower() not in (".jpg", ".jpeg", ".png"):
        try:
            import tempfile
            from PIL import Image
            im = Image.open(src).convert("RGB")
            local = os.path.join(tempfile.gettempdir(), "seewo_seat_input.png")
            im.save(local, "PNG")
        except Exception as e:
            return None, "图片读不出来：%s" % e
    answer, err = llm.chat(SEAT_PROMPT.format(path=local), [local],
                                                timeout=180)
    obj = _parse_obj(answer) if answer else None
    if not obj or not int(obj.get("rows") or 0):
        core.log("检测", "座位图文件分析失败：%s" % str(err or answer or "")[:200])
        return None, "座位图分析失败（详见日志）"
    data = {"rows": int(obj.get("rows") or 0),
            "cols": int(obj.get("cols") or 0),
            "note": str(obj.get("note") or ""),
            "image": src,
            "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    save(data)
    core.log("检测", "座位图（文件）：%s" % json.dumps(data, ensure_ascii=False)[:160])
    return data, None


def record(progress=None):
    """拍一张座位图并分析入库。返回 (data, err)。

    progress(text) 用来回报「正在拍照 / AI 正在分析」这类进度。
    """
    def say(t):
        if progress:
            try:
                progress(t)
            except Exception:
                pass

    say("正在拍座位图…")
    with core.camera_borrow(DIR_NAME):
        img, err = core.camera_grab(warm=3, timeout_s=3.0)
    if img is None:
        return None, "拍照失败：" + (err or "没有摄像头")
    blank, mean, peak = core.image_blank(img)
    if blank:
        core.log("检测", "座位图空白：均值 %.1f 峰值 %d" % (mean, peak))
        return None, "座位图是黑的（亮度 %.0f/255），请开灯、擦一下镜头再试" % mean
    folder = core.sub(os.path.join(DIR_NAME, "座位图"))
    os.makedirs(folder, exist_ok=True)
    p = os.path.join(folder, "座位图_%s.png" %
                     datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    img.save(p, "PNG")

    say("AI 正在分析座位排列…")
    answer, err = llm.chat(SEAT_PROMPT.format(path=p), [p], timeout=120)
    obj = _parse_obj(answer) if answer else None
    if not obj or not int(obj.get("rows") or 0):
        core.log("检测", "座位图分析失败：%s" % str(
            (obj or {}).get("note") or err or " ".join((answer or "").split())[:200])[:300])
        return None, "座位图分析失败（详见日志）"
    data = {"rows": int(obj.get("rows") or 0),
            "cols": int(obj.get("cols") or 0),
            "note": str(obj.get("note") or ""),
            "image": p,
            "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")}
    save(data)
    core.log("检测", "座位图：%s" % json.dumps(data, ensure_ascii=False)[:160])
    return data, None
