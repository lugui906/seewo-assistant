"""Aaim 本地服务调用、DeepSeek 语音识别、积分存储、U 盘弹出。"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

import core

AAIM_BASE = "http://127.0.0.1:8731"
_aaim_exe_candidates = [
    os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\Aaim\Aaim.exe"),
]


# ---------------- Aaim ----------------

def aaim_alive(timeout=1.5):
    try:
        req = urllib.request.Request(AAIM_BASE + "/health")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace").strip() == "ok"
    except Exception:
        return False


def aaim_exe():
    for p in _aaim_exe_candidates:
        if p and os.path.isfile(p):
            return p
    return None


def aaim_ensure(progress=None):
    """确保 Aaim 在跑。返回 (ok, 说明)。"""
    if aaim_alive():
        return True, "已连接 Aaim"
    exe = aaim_exe()
    if not exe:
        return False, "找不到 Aaim 程序"
    try:
        subprocess.Popen([exe, "--no-browser"], close_fds=True,
                         creationflags=0x00000008)  # DETACHED_PROCESS
    except Exception as e:
        return False, "启动 Aaim 失败：%s" % e
    for _ in range(60):
        time.sleep(0.5)
        if aaim_alive():
            return True, "已连接 Aaim"
        if progress:
            progress()
    return False, "Aaim 启动了但没响应"


def _chat_once(text, on_delta, timeout, files, idle=90, better=False):
    """单次请求。返回 (全文, 错误)。

    idle：连续多少秒没有任何事件（含心跳）就认为 Aaim 卡住了，主动断开。
    urllib 的 timeout 只管单次 socket 读，Aaim 只要不停发心跳，
    连接就能挂满 30 分钟 —— 所以要自己算空闲时间。
    """
    body_obj = {"messages": [{"role": "user", "content": text}],
                "save_history": False}
    if better:
        body_obj["mode"] = "chat"          # Aaim 的 betterChat 对话模式
    if files:
        body_obj["files"] = list(files)
    body = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(AAIM_BASE + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    chunks = []
    think = []
    last = time.time()
    t_start = last
    read_to = max(5, min(15, idle))
    try:
        with urllib.request.urlopen(req, timeout=read_to) as r:
            while True:
                try:
                    raw = r.readline()
                except Exception:
                    # 单次读超时：只要没超过 idle 就接着等
                    if time.time() - last >= idle:
                        return None, "AI 超过 %d 秒没有输出，请重试" % idle
                    continue
                if not raw:
                    break
                last = time.time()
                line = raw.decode("utf-8", "replace")
                s = line.strip()
                if not s:
                    continue
                if s.startswith('{"aim_'):
                    # 协议事件（思考/工具/心跳）。顺手留一点思考内容，
                    # 万一模型只思考不输出正文，可以用它说明情况。
                    if '"aim_think"' in s and len(think) < 40:
                        try:
                            o = json.loads(s)
                            t = o.get("aim_think")
                            if isinstance(t, str) and t:
                                think.append(t)
                        except Exception:
                            pass
                    continue
                if time.time() - t_start >= timeout:
                    return None, "AI 回答超时（%d 秒），请重试" % timeout
                chunks.append(line)
                if on_delta:
                    try:
                        on_delta(line)
                    except Exception:
                        pass
        out = "".join(chunks).strip()
        if not out:
            hint = "".join(think).strip()
            return None, ("Aaim 只思考没有输出正文" +
                          ("：" + hint[:120] if hint else ""))
        return out, None
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return None, "Aaim 返回 HTTP %s：%s" % (e.code, detail)
    except Exception as e:
        return None, "连接 Aaim 失败：%s" % e


def aaim_chat(text, on_delta=None, timeout=1800, files=None, retry_on_empty=True, idle=90,
              on_retry=None, better=False):
    """把用户原话发给 Aaim（不附加任何系统提示词），流式回调正文。返回 (全文, 错误)。

    files: 附带的文件路径（图片也能传，Aaim 会交给模型看图）。
    retry_on_empty: 模型偶尔只输出思考、没有正文（表现为"Aaim 没有返回内容"）。
        只读类请求（看图识别、问答）重试一次基本就能出结果；
        **有副作用的请求必须传 False**（比如让 AI 去发 QQ 消息，
        重试可能导致重复发送）。
    idle: 连续多少秒没有任何输出（连心跳都没有）就断开，避免界面一直「正在回答」。
    on_retry: 准备重试时回调 on_retry(第几次)，界面可以提示"正在重试"，别让人干等。
    """
    out, err = _chat_once(text, on_delta, timeout, files, idle, better)
    if out is not None:
        return out, None
    # 只在"空正文"时重试；HTTP 错误、连不上重试也没用。
    # 实测这种"只思考不输出"是偶发的模型行为，重试一次常常不够，给到 3 次。
    if retry_on_empty and err and err.startswith("Aaim 只思考"):
        import core as _core
        for attempt in range(2, 4):
            _core.log("Aaim", "第 %d 次没有正文，重试（%s）" % (attempt, err[:60]))
            if on_retry:
                try:
                    on_retry(attempt)
                except Exception:
                    pass
            out2, err2 = _chat_once(text, on_delta, timeout, files, idle, better)
            if out2 is not None:
                return out2, None
            if not (err2 and err2.startswith("Aaim 只思考")):
                return None, err2 or err
            err = err2
        return None, err
    return None, err


def aaim_chat_with_files(text, files, on_delta=None, timeout=600, retry_on_empty=True,
                         better=False):
    return aaim_chat(text, on_delta=on_delta, timeout=timeout, files=files,
                     retry_on_empty=retry_on_empty, better=better)


# ---------------- DeepSeek 语音识别 ----------------

def _cfg_path():
    return os.path.join(os.path.expanduser("~"), ".aaim", "config.json")


def _read_cfg():
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def asr_base():
    cfg = _read_cfg()
    b = (cfg.get("web_api_base") or cfg.get("base_url") or "https://api.deepseek.com").strip()
    b = b.rstrip("/")
    if b.endswith("/v1"):
        b = b[:-3]
    return b


def asr_key():
    cfg = _read_cfg()
    k = (cfg.get("web_api_key") or cfg.get("api_key") or "").strip()
    if k:
        return k
    accts = cfg.get("model_accounts") or []
    active = cfg.get("active_account_id")
    for a in accts:
        if a.get("id") == active and a.get("api_key"):
            return a["api_key"].strip()
    if accts:
        return (accts[-1].get("api_key") or "").strip()
    return ""


def asr(wav_bytes, timeout=45, retry=1):
    """语音识别。失败会自动重试一次（网络抖动很常见）。

    timeout 默认 45 秒：16k 单声道 60 秒音频正常 1~5 秒就出结果，
    等 3 分钟不动才是真正的「卡死」观感。
    """
    key = asr_key()
    if not key:
        return None, "没找到 DeepSeek API Key（先配置 Aaim）"
    url = asr_base() + "/v1/tools/asr"
    boundary = "----SeewoQtBoundary"
    head = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n" % boundary).encode("utf-8")
    tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    data = head + wav_bytes + tail
    last = None
    for attempt in range(max(1, retry + 1)):
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "multipart/form-data; boundary=" + boundary,
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                obj = json.loads(r.read().decode("utf-8", "replace"))
            text = (obj.get("text") or "").strip()
            if not text:
                return None, "没有识别到语音内容"
            return text, None
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            # 4xx 是我们这边的问题（key/额度/格式），重试没意义
            return None, "语音识别 HTTP %s：%s" % (e.code, detail)
        except Exception as e:
            last = e
            if attempt == 0:
                core.log("语音", "识别失败，重试一次：%s" % e)
                time.sleep(0.6)
    return None, "语音识别失败：%s" % last


# ---------------- 行政积分 ----------------

class Points:
    path = os.path.join(core.ROOT, "行政积分.json")

    def __init__(self):
        self.students = []   # [{"name": str, "score": int}]
        self.logs = []       # [{"time","name","delta","reason"}]
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                o = json.load(f)
            self.students = o.get("students") or []
            self.logs = o.get("logs") or []
        except Exception:
            self.students = self.students or []
            self.logs = self.logs or []

    def save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"students": self.students, "logs": self.logs[-2000:]}, f, ensure_ascii=False, indent=1)
            if os.path.exists(self.path):
                os.remove(self.path)
            os.rename(tmp, self.path)
        except Exception:
            core.log_exception("积分保存")

    def find(self, name):
        for s in self.students:
            if s.get("name") == name:
                return s
        return None

    def add(self, name):
        if not name or self.find(name):
            return False
        self.students.append({"name": name, "score": 0})
        self.save()
        return True

    def remove(self, name):
        s = self.find(name)
        if not s:
            return False
        self.students.remove(s)
        self.save()
        return True

    def adjust(self, name, delta, reason=""):
        s = self.find(name)
        if not s or delta == 0:
            return None
        s["score"] = int(s.get("score", 0)) + int(delta)
        self.logs.append({
            "time": time.strftime("%m-%d %H:%M"),
            "name": name, "delta": int(delta), "reason": reason or "",
        })
        self.save()
        return s["score"]


# ---------------- U 盘 ----------------

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 1
FILE_SHARE_WRITE = 2
OPEN_EXISTING = 3
FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_DISMOUNT_VOLUME = 0x00090020
IOCTL_STORAGE_MEDIA_REMOVAL = 0x002D4804
IOCTL_STORAGE_EJECT_MEDIA = 0x002D4808
IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
INVALID_HANDLE = ctypes.c_void_p(-1).value

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = ctypes.c_void_p
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
k32.CloseHandle.argtypes = [ctypes.c_void_p]


class PREVENT_MEDIA_REMOVAL(ctypes.Structure):
    _fields_ = [("PreventMediaRemoval", ctypes.c_ubyte)]


def _ioctl(handle, code, in_buf=None, out_size=0):
    ret = wt.DWORD(0)
    in_ptr = ctypes.cast(in_buf, ctypes.c_void_p) if in_buf is not None else None
    in_size = ctypes.sizeof(in_buf) if in_buf is not None else 0
    out = ctypes.create_string_buffer(out_size) if out_size else None
    ok = k32.DeviceIoControl(ctypes.c_void_p(handle), code, in_ptr, in_size,
                             ctypes.cast(out, ctypes.c_void_p) if out else None,
                             out_size, ctypes.byref(ret), None)
    return bool(ok), out.bytes if out is not None else b"", ctypes.get_last_error()


def removable_drives():
    """返回 [(盘符, 卷标, 总容量, 剩余)]。"""
    out = []
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = "%c:\\" % (65 + i)
        if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) != 2:  # DRIVE_REMOVABLE
            continue
        label = ctypes.create_unicode_buffer(261)
        total = ctypes.c_ulonglong(0)
        free = ctypes.c_ulonglong(0)
        k32.GetVolumeInformationW(ctypes.c_wchar_p(root), label, 261, None, None, None, None, 0)
        k32.GetDiskFreeSpaceExW(ctypes.c_wchar_p(root), ctypes.byref(free), ctypes.byref(total), None)
        out.append((root, label.value or "可移动磁盘", total.value, free.value))
    return out


def _disk_number(volume_handle):
    ok, buf, _ = _ioctl(volume_handle, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, None, 64)
    if not ok or len(buf) < 12:
        return -1
    return int.from_bytes(buf[8:12], "little", signed=True)


def eject(root):
    """安全弹出。返回 (ok, 说明)。"""
    letter = root.rstrip("\\")
    dev = ctypes.c_wchar_p("\\\\.\\" + letter)
    vol = k32.CreateFileW(dev, GENERIC_READ | GENERIC_WRITE,
                          FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
    if vol is None or int(vol) == INVALID_HANDLE or int(vol) == -1:
        err = ctypes.get_last_error()
        hint = {5: "需要管理员权限", 32: "设备正在被程序使用", 33: "设备正在被程序使用"}.get(err, "错误码 %d" % err)
        return False, "无法打开 %s（%s）" % (letter, hint)
    disk = None
    try:
        locked = False
        for _ in range(10):
            ok, _, _ = _ioctl(vol, FSCTL_LOCK_VOLUME)
            if ok:
                locked = True
                break
            time.sleep(0.12)
        if not locked:
            return False, "设备正在被程序使用（卷被锁定）"

        _ioctl(vol, FSCTL_DISMOUNT_VOLUME)
        pmr = PREVENT_MEDIA_REMOVAL(0)
        _ioctl(vol, IOCTL_STORAGE_MEDIA_REMOVAL, pmr)

        no = _disk_number(vol)
        if no >= 0:
            disk = k32.CreateFileW(ctypes.c_wchar_p("\\\\.\\PhysicalDrive%d" % no),
                                   GENERIC_READ | GENERIC_WRITE,
                                   FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
            if disk and int(disk) not in (INVALID_HANDLE, -1):
                _ioctl(disk, IOCTL_STORAGE_MEDIA_REMOVAL, pmr)
                ok, _, err = _ioctl(disk, IOCTL_STORAGE_EJECT_MEDIA)
                if not ok:
                    core.log("U盘", "硬件弹出返回失败（错误 %d），卷已卸载" % err)
        return True, "已安全弹出，可以移除 %s" % letter
    finally:
        if disk and int(disk) not in (INVALID_HANDLE, -1):
            k32.CloseHandle(ctypes.c_void_p(disk))
        k32.CloseHandle(ctypes.c_void_p(vol))


# ---- 占用检测（重启管理器） ----

class RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", wt.DWORD), ("ProcessStartTime", wt.FILETIME)]


class RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [("Process", RM_UNIQUE_PROCESS),
                ("strAppName", wt.WCHAR * 256),
                ("strServiceShortName", wt.WCHAR * 64),
                ("ApplicationType", wt.DWORD),
                ("AppStatus", wt.DWORD),
                ("TSSessionId", wt.DWORD),
                ("bRestartable", wt.BOOL)]


def find_blockers(root, limit=40):
    """哪些进程锁着这个盘里的文件。"""
    files = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            if len(files) >= limit:
                break
            dirnames[:] = [d for d in dirnames if d not in ("System Volume Information", "$RECYCLE.BIN")]
            for fn in filenames:
                files.append(os.path.join(dirpath, fn))
                if len(files) >= limit:
                    break
    except Exception:
        pass
    if not files:
        return []

    rstrtmgr = ctypes.WinDLL("rstrtmgr")
    handle = wt.DWORD(0)
    key = ctypes.create_unicode_buffer(256)
    if rstrtmgr.RmStartSession(ctypes.byref(handle), 0, key) != 0:
        return []
    names = []
    try:
        arr = (wt.LPCWSTR * len(files))(*files)
        if rstrtmgr.RmRegisterResources(handle, len(files), arr, 0, None, 0, None) != 0:
            return names
        needed = wt.DWORD(0)
        count = wt.DWORD(0)
        reasons = wt.DWORD(0)
        rc = rstrtmgr.RmGetList(handle, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons))
        if rc == 234 and needed.value > 0:
            infos = (RM_PROCESS_INFO * needed.value)()
            count = wt.DWORD(needed.value)
            rc = rstrtmgr.RmGetList(handle, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons))
            if rc == 0:
                for i in range(count.value):
                    pid = infos[i].Process.dwProcessId
                    pretty = None
                    try:
                        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                                             capture_output=True, text=True, timeout=5,
                                             creationflags=0x08000000)
                        line = (out.stdout or "").strip().splitlines()
                        if line:
                            pretty = line[0].split(",")[0].strip('"')
                    except Exception:
                        pass
                    if not pretty:
                        pretty = "PID %d" % pid
                    if pretty not in names:
                        names.append(pretty)
    finally:
        try:
            rstrtmgr.RmEndSession(handle)
        except Exception:
            pass
    return names
