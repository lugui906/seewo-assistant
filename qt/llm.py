"""直接调用 DeepSeek（OpenAI 兼容 /chat/completions），不经过 Aaim。

配置来源优先级：设置中心（界面状态.json）> ~/.aaim/config.json > 默认值。
支持纯文本与图片（base64 image_url）；若服务端不支持图片，自动退化为纯文本并报错说明。
"""
import base64
import json
import os
import urllib.error
import urllib.request
import threading
import datetime

# DeepSeek 人民币牌价（按高峰保守计），每百万 token
PRICE_IN = 2.0
PRICE_IN_CACHE = 0.04
PRICE_OUT = 8.0
DEFAULT_BUDGET = 2.0          # 元/周
SPEND_KEY = "LLM_花费本周"
_LOCK = threading.Lock()

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".aaim", "config.json")
DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


def _clean_key(v):
    return str(v or "").strip().strip('"').strip("'")


def config():
    cfg = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        pass
    try:
        import core
        st = core.load_state()
    except Exception:
        st = {}
    return {
        "base_url": str(st.get("LLM_API_BASE") or cfg.get("base_url") or DEFAULT_BASE).rstrip("/"),
        "api_key": _clean_key(st.get("LLM_API_KEY") or cfg.get("api_key")),
        "model": str(st.get("LLM_MODEL") or cfg.get("model") or DEFAULT_MODEL),
    }


def _week_key():
    d = datetime.date.today()
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def spend_info():
    """返回 (本周已花, 预算, 是否过半)。"""
    try:
        import core
        st = core.load_state()
    except Exception:
        st = {}
    data = st.get(SPEND_KEY) or {}
    used = float(data.get(_week_key()) or 0.0) if isinstance(data, dict) else 0.0
    budget = float(st.get("LLM_周预算", DEFAULT_BUDGET) or DEFAULT_BUDGET)
    return used, budget, (used >= budget / 2.0)


def note_usage(usage):
    """把一次调用的 token 用量折成钱记到本周。"""
    if not isinstance(usage, dict):
        return 0.0
    inp = int(usage.get("prompt_tokens") or 0)
    out = int(usage.get("completion_tokens") or 0)
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    cached = min(cached, inp)
    cost = ((inp - cached) * PRICE_IN + cached * PRICE_IN_CACHE + out * PRICE_OUT) / 1e6
    try:
        import core
        with _LOCK:
            st = core.load_state()
            data = dict(st.get(SPEND_KEY) or {})
            # 只保留最近 4 周
            if len(data) > 4:
                for k in sorted(data)[:-4]:
                    data.pop(k, None)
            k = _week_key()
            data[k] = float(data.get(k) or 0.0) + cost
            st[SPEND_KEY] = data
            core.save_state(st)
    except Exception:
        pass
    return cost


def thinking_allowed():
    """是否允许深度思考：用户开关 + 预算过半自动禁用。"""
    try:
        import core
        st = core.load_state()
    except Exception:
        st = {}
    want = bool(st.get("LLM_允许思考", False))     # 默认关闭
    used, budget, half = spend_info()
    return want and not half


def think_hint():
    """非思考模式下追加的加强指令。"""
    return ("\n【直接作答】不要解释、不要思考过程；逐项判断画面中是否出现所要求的行为，"
            "只列出证据明确、把握大的；严格按指定 JSON 输出，字段齐全。")


def _endpoints(base):
    if base.endswith("/chat/completions"):
        return [base]
    root = base[:-3] if base.endswith("/v1") else base
    return [root + "/v1/chat/completions", root + "/chat/completions"]


def chat(text, images=None, timeout=90, max_tokens=None, temperature=0.2, thinking=None):
    """返回 (回答文本, 错误)。images 为本地图片路径列表。"""
    cfg = config()
    if not cfg["api_key"]:
        return None, "没有 API Key（设置中心填写或从 Aaim 配置读取）"
    content = str(text or "")
    if images:
        parts = [{"type": "text", "text": content}]
        for p in images:
            if not p or not os.path.isfile(p):
                continue
            ext = os.path.splitext(p)[1].lower()
            mime = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
            try:
                with open(p, "rb") as f:
                    data = base64.b64encode(f.read()).decode("ascii")
            except Exception:
                continue
            parts.append({"type": "image_url",
                          "image_url": {"url": "data:%s;base64,%s" % (mime, data)}})
        content = parts
    if thinking is None:
        thinking = thinking_allowed()
    if not thinking:
        text = str(text) + think_hint()
        max_tokens = max_tokens or 2000
    else:
        max_tokens = max_tokens or 8000
    last = ""
    for url in _endpoints(cfg["base_url"]):
        for attempt in range(2):
            cur_tokens = max_tokens * (2 if attempt else 1)
            body = json.dumps({
                "model": cfg["model"],
                "messages": [{"role": "user", "content": content}],
                "temperature": temperature,
                "max_tokens": cur_tokens,
                "thinking": {"type": "enabled" if thinking else "disabled"},
            }, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url, data=body,
                headers={"Content-Type": "application/json; charset=utf-8",
                         "Authorization": "Bearer " + cfg["api_key"]})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    obj = json.loads(r.read().decode("utf-8", "replace"))
                choice = (obj.get("choices") or [{}])[0]
                msg = choice.get("message", {}).get("content", "")
                if isinstance(msg, list):
                    msg = "".join(str(p.get("text", "")) for p in msg
                                  if isinstance(p, dict))
                msg = str(msg).strip()
                if not msg and choice.get("finish_reason") == "length":
                    last = "输出被 max_tokens 截断"
                    continue          # 加倍 tokens 重试
                if not msg:
                    # 推理模型：思考内容放 reasoning_content，正文为空时用它兜底
                    msg = str(choice.get("message", {}).get("reasoning_content") or "")
                note_usage(obj.get("usage") or {})
                return msg, None
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                last = "HTTP %s: %s" % (e.code, detail)
                if e.code in (400, 404, 415):
                    break
            except Exception as e:
                last = repr(e)
                break
    # 把服务端错误翻译成人能看懂的提示，别把 401/402 误报成「不支持图片」
    s = str(last or "")
    if "401" in s:
        hint = "API Key 无效（401），请在设置中心更新 Key"
    elif "402" in s or "Insufficient Balance" in s:
        hint = "DeepSeek 账户余额不足（402），请充值或更换有余额的 Key"
    elif "429" in s:
        hint = "请求过于频繁（429），请稍后再试"
    elif "400" in s or "415" in s:
        hint = "请求被拒绝（400/415），可能是模型不支持图片或参数有误"
    else:
        hint = s or "无响应"
    if images:
        return None, "图片调用失败：" + hint
    return None, hint
