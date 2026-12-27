"""人数对比：数「坐在座位上的学生」，并且把老师排除掉。

迟到检测（15 秒拍一张、1 分钟再拍一张，比人数）和课堂检测里的
「迟到对比」可选项目共用这里的提示词和解析，避免两处各写一套、结论对不上。

口径和其它模块一致：位置报座位的阵列坐标 (x, y)（x=列，y=排），人物用穿着描述区分（颜色、款式、图案都可补充），
不记录性别、年龄、长相、发型、姓名。老师单列一行数字，绝不并进学生人数。
"""
import hashlib
import json
import os
import re
import tempfile

import core
import seats
import llm

COUNT_PROMPT = (
    "这是一间教室的摄像头照片（文件路径：{path}）。\n"
    "请数清画面里的人数，分成下面三类分别数：\n"
    "1.「坐在座位」：正常坐在自己座位上的学生；\n"
    "2.「站立走动」：站着、走动、离开座位的学生；\n"
    "3.「老师」：讲台上讲课的、明显是成年人的老师。\n"
    "要求：\n"
    "- 老师绝对不能算进学生人数；\n"
    "- 分不清是学生还是老师时按学生算，并在「说明」里写一句哪一处没把握；\n"
    "- 不要写性别、年龄、长相、发型、姓名。\n"
    "只输出严格 JSON：{{\"坐在座位\": 数字, \"站立走动\": 数字, \"老师\": 数字, "
    "\"学生\": 数字, \"说明\": \"一句话\"}}，其中「学生」= 坐在座位 + 站立走动。"
)

DIFF_PROMPT = (
    "这是同一间教室先后拍的两张照片。\n"
    "第一张（之前）：{prev}\n"
    "第二张（现在）：{cur}\n"
    "请做两件事：\n"
    "1. 分别数出两张照片里「学生」的人数（坐着的 + 站立走动的，讲台上的老师不算）；\n"
    "2. 找出「第二张里才出现」的学生 —— 这两张之间才进来的，很可能就是迟到的。\n"
    "要求：\n"
    "- 位置必须说成「第N排第M列」（排从讲台往后、列从左到右），禁止写 x=、y=；看不清才用画面方位；\n"
    "- 人物用穿着描述区分，可补充颜色、款式、图案，例如「蓝色连帽外套」「白底黑条纹短袖」；不要写性别、年龄、长相、发型、姓名；\n"
    "- 不要评价、不要建议。\n"
    "只输出严格 JSON：{{\"之前\": 数字, \"现在\": 数字, \"新增\": 数字, "
    "\"名单\": [{{\"位置\": \"第2排第3列\", \"衣服\": \"蓝色外套\"}}]}}；"
    '注意：画面中若两个人重叠或互相遮挡，要当作两个不同的人分别记录；按各自的衣服颜色和座位位置区分，不要把两人的衣服、动作、座位混在一起，也不要漏掉被挡住的人，或把一个人拆成两个。'
"「新增」= 现在 - 之前，最小为 0；没有新人时「名单」输出 []。"
    "只有对编号有 90% 以上把握时才列入名单，没把握的不要猜。"
)

_WORD_NUM = {"零": 0, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _as_int(v, default=0):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return int(round(v))
    s = str(v or "").strip()
    m = re.search(r"-?\d+", s)
    if m:
        return int(m.group())
    if s and s[0] in _WORD_NUM and len(s) <= 2:
        return _WORD_NUM.get(s[0], default)
    return default


def _pick(d, *names):
    """模型字段名偶尔会漂（坐在座位 / 坐着 / 座位上），都认。"""
    for n in names:
        if n in d:
            return d[n]
    return None


def parse_obj(text):
    """从模型输出里抠 JSON 对象。"""
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:]
    a, b = s.find("{"), s.rfind("}")
    if a >= 0 and b > a:
        try:
            o = json.loads(s[a:b + 1])
            if isinstance(o, dict):
                return o
        except Exception:
            pass
    return None


def parse_arr(text):
    if not text:
        return []
    s = text.strip().strip("`")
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
    return []


def explicit_empty(text):
    """模型是真给了空数组（没有新人），还是干脆没按格式答。"""
    s = (text or "").strip().strip("`").strip()
    if s.lower().startswith("json"):
        s = s[4:].strip()
    return s.replace(" ", "").startswith("[]")


def ensure_local(path):
    """webp / bmp / gif 先转成 jpg 再交给 Aaim 看图（看图接口对 webp 不稳）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".jpg", ".jpeg", ".png"):
        return path, None
    try:
        from PIL import Image
        im = Image.open(path)
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
        im = im.convert("RGB")
        tag = hashlib.md5(os.path.abspath(path).encode("utf-8")).hexdigest()[:10]
        out = os.path.join(tempfile.gettempdir(), "seewo_count_%s.png" % tag)
        im.save(out, "PNG")
        return out, None
    except Exception as e:
        return None, "图片读不出来：%s" % e


def normalize(obj):
    """把模型给的对象整理成固定结构。"""
    obj = obj or {}
    sit = _as_int(_pick(obj, "坐在座位", "坐着", "座位", "坐姿"), 0)
    stand = _as_int(_pick(obj, "站立走动", "站立", "走动", "站着"), 0)
    teacher = _as_int(_pick(obj, "老师", "教师", "teacher"), 0)
    total = _as_int(_pick(obj, "学生", "学生总数", "总数", "人数"), 0)
    if total <= 0:
        total = sit + stand
    if total < sit + stand:
        total = sit + stand
    return {"坐在座位": sit, "站立走动": stand, "学生": total,
            "老师": teacher, "说明": str(_pick(obj, "说明", "备注", "note") or "")}


def count_students(path, timeout=180):
    """数一张照片里的学生 / 老师人数。返回 (info, err)。"""
    local, err = ensure_local(path)
    if not local:
        return None, err
    answer, err = llm.chat(
        COUNT_PROMPT.format(path=local), [local], timeout=timeout)
    if not answer:
        return None, err or "AI 没有回应"
    obj = parse_obj(answer)
    if not obj:
        core.log("检测", "人数识别未按格式回答：%s" % " ".join(answer.split())[:300])
        s = str(answer or "")
        if "不是教室" in s or "不符合教室" in s or "人脸" in s or "特写" in s:
            return None, "画面不像教室，请对准学生座位"
        return None, "识别异常（详见日志）"
    return normalize(obj), None


def compare(prev_path, cur_path, timeout=180):
    """两张照片对比：各自人数 + 新增名单。返回 (res, err)。

    res = {"之前": n, "现在": m, "新增": d, "名单": [{"位置","衣服"}], "说明": s}
    """
    p, err = ensure_local(prev_path)
    if not p:
        return None, err
    c, err = ensure_local(cur_path)
    if not c:
        return None, err
    answer, err = llm.chat(
        DIFF_PROMPT.format(prev=p, cur=c), [p, c], timeout=timeout)
    if not answer:
        return None, err or "AI 没有回应"
    obj = parse_obj(answer)
    names = []
    if obj:
        raw = _pick(obj, "名单", "新增学生", "列表", "list") or []
        if isinstance(raw, dict):
            raw = [raw]
        for o in raw if isinstance(raw, list) else []:
            if not isinstance(o, dict):
                continue
            where = seats.seat_words(_pick(o, "位置", "座位", "seat") or "—")
            who = str(_pick(o, "衣服", "描述", "desc") or "")
            names.append({"位置": where, "衣服": who})
        before = _as_int(_pick(obj, "之前", "第一张", "before"), -1)
        after = _as_int(_pick(obj, "现在", "第二张", "after"), -1)
    else:
        arr = parse_arr(answer)
        for o in arr:
            if isinstance(o, dict):
                names.append({"位置": seats.seat_words(_pick(o, "位置", "座位") or "—"),
                              "衣服": str(_pick(o, "衣服", "描述") or "")})
        before = after = -1
    delta = _as_int(_pick(obj or {}, "新增", "新增人数", "delta"), -1)
    if delta < 0:
        delta = max(0, after - before) if (before >= 0 and after >= 0) else len(names)
    if not obj and not names and not explicit_empty(answer):
        core.log("检测", "迟到对比未按格式回答：%s" % " ".join(answer.split())[:300])
        s = str(answer or "")
        if "不是教室" in s or "不符合教室" in s or "人脸" in s or "特写" in s:
            return None, "画面不像教室，请对准学生座位"
        return None, "识别异常（详见日志）"
    return {"之前": before, "现在": after, "新增": delta, "名单": names,
            "说明": str(_pick(obj or {}, "说明", "备注") or "")}, None


def names_text(names, limit=4):
    """名单压成一行，表格里放得下。"""
    parts = []
    for o in names[:limit]:
        where = o.get("位置") or "—"
        who = o.get("衣服") or ""
        parts.append(("%s %s" % (where, who)).strip())
    if len(names) > limit:
        parts.append("等 %d 人" % len(names))
    return "；".join(parts) if parts else ""
