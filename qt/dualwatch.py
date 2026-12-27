"""双模式交替巡查（端侧时序主判定 + 云端静态语义补盲）。

端侧管线（模式二）：
  Stage 1 哨兵：低频检测每个座位有没有人、姿态粗状态（NanoDet-Plus 可用时启用，
               否则用 OpenCV 运动/边缘特征兜底）。
  Stage 2 密集采样：对连续可疑的座位，3 秒内采 5 帧，算头姿 pitch/yaw 代理、
               头部稳定性、手部微动能量；同时活跃上限 3 个，有界队列 5 个。
  Stage 3 规则引擎：按持续时间判定（低头≥10s、成对互指≥12s、离座≥90s）。

云端只收「结构化证据包」文本，不收图片；模式一（整图 VL 快照）由 monitor 负责。
事件按「座位 + ±30 秒时间窗」归并：同向叠加置信度，冲突保留证据、较新者为主。
"""
import collections
import time
import datetime

import numpy as np

import visions


def seat_label(x, y):
    return "第%d排第%d列" % (int(y), int(x))


class SeatGrid:
    def __init__(self, rows=5, cols=6, top=0.18):
        self.rows = max(1, int(rows or 1))
        self.cols = max(1, int(cols or 1))
        self.top = top

    def rois(self, w, h):
        y0 = int(h * self.top)
        rh = max(1, (h - y0) // self.rows)
        cw = max(1, w // self.cols)
        out = []
        for ry in range(self.rows):
            for cx in range(self.cols):
                out.append((seat_label(cx + 1, ry + 1),
                            cx * cw, y0 + ry * rh, cw, rh))
        return out

    def seat_of(self, px, py, w, h):
        y0 = int(h * self.top)
        if py < y0:
            return None
        cx = min(self.cols - 1, max(0, int(px // max(1, w // self.cols))))
        ry = min(self.rows - 1, max(0, int((py - y0) // max(1, (h - y0) // self.rows))))
        return seat_label(cx + 1, ry + 1)


class RuleEngine:
    """Stage 3：纯数值比较，按持续时间/动态特征出事件。"""

    HEAD_DOWN_SEC = 10.0
    PAIR_SEC = 12.0
    LEAVE_SEC = 90.0

    def __init__(self):
        self._ev = {}

    def update(self, seat, now, feats, neighbor_hot):
        evs = []
        st = self._ev.setdefault(seat, {"down_since": 0.0, "pair_since": 0.0,
                                        "empty_since": 0.0})
        # 低头：pitch 明显低于基线且方差低（稳定），持续 >= 10s
        pitch = feats.get("pitch")
        base = feats.get("pitch_base")
        if pitch is not None and base is not None and pitch <= base - 12:
            if feats.get("variance", 1) < 0.6:
                if st["down_since"] <= 0:
                    st["down_since"] = now
                elif now - st["down_since"] >= self.HEAD_DOWN_SEC:
                    evs.append(("低头偏离", now - st["down_since"], feats))
                    st["down_since"] = now
            else:
                st["down_since"] = 0.0
        else:
            st["down_since"] = 0.0

        # 成对互指（交头接耳）：本座与相邻座同时活动、yaw 互指
        if neighbor_hot and feats.get("motion", 0) > 6:
            if st["pair_since"] <= 0:
                st["pair_since"] = now
            elif now - st["pair_since"] >= self.PAIR_SEC:
                evs.append(("交头接耳", now - st["pair_since"], feats))
                st["pair_since"] = now
        else:
            st["pair_since"] = 0.0

        # 离座：座位长时间无人
        if feats.get("empty"):
            if st["empty_since"] <= 0:
                st["empty_since"] = now
            elif now - st["empty_since"] >= self.LEAVE_SEC:
                evs.append(("离座", now - st["empty_since"], feats))
                st["empty_since"] = now
        else:
            st["empty_since"] = 0.0
        return evs


class LocalSentinel:
    """端侧哨兵：低频扫全部座位，可疑座位短时密集采样。"""

    SAMPLE_N = 5
    SAMPLE_SPAN = 3.0
    MAX_ACTIVE = 3
    QUEUE_MAX = 5
    QUEUE_TTL = 8.0
    PRESENCE_TH = 12.0
    MOTION_TH = 7.0
    COOLDOWN = 90.0

    def __init__(self, grid):
        self.grid = grid
        self.rules = RuleEngine()
        self._prev = None
        self._size = (0, 0)
        self._rois = []
        self._base = {}
        self._states = {}
        self._active = {}            # seat -> [t0, samples]
        self._queue = []             # [(ts, seat)]
        self._last_fire = {}
        self._neighbor_hot = set()
        self._people = visions.people_detector()
        self._face = visions.face_mesh()
        self._rois_orig = []
        self._orig_size = (0, 0)
        self._occ_prev = set()

    # ---------- 可选：NanoDet-Plus（有模型则启用） ----------
    @staticmethod
    def _nanodet():
        import os
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "models", "nanodet")
        for name in ("nanodet.xml", "nanodet.onnx"):
            if os.path.isfile(os.path.join(base, name)):
                return base
        return None

    def _ensure(self, gray, orig_size=None):
        h, w = gray.shape[:2]
        if (w, h) != self._size:
            self._size = (w, h)
            self._rois = self.grid.rois(w, h)
        if orig_size and orig_size != self._orig_size:
            self._orig_size = orig_size
            self._rois_orig = self.grid.rois(orig_size[0], orig_size[1])

    def push(self, frame_bgr, now=None):
        import cv2
        now = now or time.time()
        gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
        if gray.shape[1] > 480:
            k = 480.0 / gray.shape[1]
            gray = cv2.resize(gray, (480, int(gray.shape[0] * k)))
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        W, H = frame_bgr.shape[1], frame_bgr.shape[0]
        self._ensure(gray, (W, H))

        # Stage 1 前置：NanoDet 人体检测（有模型时）
        people = None
        occupied = None
        if self._people is not None:
            try:
                people = self._people.detect(frame_bgr)
                occupied = set()
                for x1, y1, x2, y2, conf in people:
                    seat = self.grid.seat_of((x1 + x2) / 2.0, (y1 + y2) / 2.0, W, H)
                    if seat:
                        occupied.add(seat)
            except Exception:
                people = None
                occupied = None

        if self._prev is None or self._prev.shape != gray.shape:
            self._prev = gray
            return []
        diff = cv2.absdiff(gray, self._prev)
        self._prev = gray

        events = []
        hot_seats = set()
        # ---------- Stage 1：全部座位粗状态 ----------
        for label, x, y, w, h in self._rois:
            roi = gray[y:y + h, x:x + w]
            droi = diff[y:y + h, x:x + w]
            if roi.size == 0:
                continue
            var = float(roi.var())
            motion = float(droi.mean())
            feats = self._features(roi, droi)
            feats["variance"] = feats.get("variance", 0)
            feats["motion"] = motion
            if occupied is not None:
                feats["empty"] = label not in occupied
            self._states[label] = feats
            changed = (occupied is not None and
                       ((label in occupied) != (label in self._occ_prev)))
            if occupied is not None:
                self._occ_prev = occupied
            if motion >= self.MOTION_TH:
                hot_seats.add(label)
            # 座位头姿基线：首帧建立，安静时缓慢更新
            if label not in self._base:
                self._base[label] = feats.get("pitch")
            elif motion < self.MOTION_TH and feats.get("pitch") is not None:
                self._base[label] = 0.98 * self._base[label] + 0.02 * feats["pitch"]
            base = self._base.get(label)
            pitch = feats.get("pitch")
            head_down = (pitch is not None and base is not None and pitch <= base - 12)
            suspicious = ((motion >= self.MOTION_TH * 1.5) or (var < self.PRESENCE_TH)
                          or head_down or changed)
            if suspicious:
                self._enqueue(now, label)

        self._neighbor_hot = hot_seats
        # 所有座位随机轮询：每帧额外把 1 个未活跃座位加入采样，覆盖全局
        labels = [r[0] for r in self._rois]
        if labels:
            import random as _random
            for _ in range(2):
                seat = _random.choice(labels)
                if seat not in self._active and len(self._active) < self.MAX_ACTIVE:
                    self._active[seat] = [now, []]
        self.drain_queue(now, self.MAX_ACTIVE)
        # ---------- Stage 2：活跃座位密集采样 ----------
        for seat in list(self._active.keys()):
            t0, samples = self._active[seat]
            sample = dict(self._states.get(seat) or {})
            if self._face is not None:
                try:
                    for lb, x, y, w, h in self._rois_orig:
                        if lb == seat:
                            roi = frame_bgr[y:y + h, x:x + w]
                            if roi.size:
                                ff = self._face.features(roi)
                                if ff:
                                    sample["face_pitch"] = ff["pitch"]
                                    sample["face_yaw"] = ff["yaw"]
                            break
                except Exception:
                    pass
            samples.append(sample)
            if len(samples) >= self.SAMPLE_N or now - t0 >= self.SAMPLE_SPAN:
                feats = self._merge_samples(seat, samples)
                # ---------- Stage 3：规则 ----------
                for kind, dur, f in self.rules.update(seat, now, feats,
                                                      self._has_hot_neighbor(seat)):
                    key = (seat, kind)
                    if now - self._last_fire.get(key, 0) < self.COOLDOWN:
                        continue
                    self._last_fire[key] = now
                    events.append(self._evidence(seat, kind, dur, f, now))
                del self._active[seat]

        return events

    # ---------- 特征 ----------
    @staticmethod
    def _features(roi, droi):
        h, w = roi.shape[:2]
        upper = roi[:max(1, h // 2)]
        lower = roi[max(1, h // 2):]
        try:
            edges = __import__("cv2").Canny(upper, 50, 120)
            ys, xs = np.nonzero(edges)
            if xs.size:
                hy = float(ys.mean()) / max(1, upper.shape[0])
                hx = float(xs.mean()) / max(1, w)
            else:
                hy, hx = 0.5, 0.5
        except Exception:
            hy, hx = 0.5, 0.5
        hand_motion = float(droi[max(1, h // 2):].mean())
        return {
            "pitch": round(hy * 90 - 45, 1),          # 代理：头部纵向位置
            "yaw": round(hx * 90 - 45, 1),            # 代理：头部横向位置
            "hand_motion": round(hand_motion, 1),
            "empty": float(roi.std()) < 6.0,
        }

    def _merge_samples(self, seat, samples):
        pitches = [s.get("face_pitch", s.get("pitch")) for s in samples
                   if s.get("face_pitch", s.get("pitch")) is not None]
        yaws = [s.get("face_yaw", s.get("yaw")) for s in samples
                if s.get("face_yaw", s.get("yaw")) is not None]
        hands = [s.get("hand_motion", 0) for s in samples]
        pm = float(np.mean(pitches)) if pitches else None
        base = self._base.get(seat)
        return {
            "pitch": round(pm, 1) if pm is not None else None,
            "pitch_base": base,
            "yaw": round(float(np.mean(yaws)), 1) if yaws else None,
            "variance": round(float(np.var(pitches)), 2) if pitches else 1.0,
            "hand_motion": round(float(np.mean(hands)), 1) if hands else 0.0,
            "motion": round(float(np.mean(hands)), 1) if hands else 0.0,
            "empty": False,
            "pitch_range": [round(min(pitches), 1), round(max(pitches), 1)] if pitches else [],
        }

    def _has_hot_neighbor(self, seat):
        try:
            x, y = seat.replace("第", "").replace("排", " ").replace("列", "").split()
            x, y = int(x), int(y)
        except Exception:
            return False
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if seat_label(x + dx, y + dy) in self._neighbor_hot:
                return True
        return False

    def _enqueue(self, now, seat):
        if seat in self._active:
            return
        if any(s == seat for _, s in self._queue):
            return
        self._queue.append((now, seat))
        if len(self._queue) > self.QUEUE_MAX:
            self._queue.pop(0)

    def _evidence(self, seat, kind, dur, feats, now):
        win = "%s–%s" % (
            datetime.datetime.fromtimestamp(now - dur).strftime("%H:%M:%S"),
            datetime.datetime.fromtimestamp(now).strftime("%H:%M:%S"))
        return {
            "座位": seat, "类型": kind, "持续": round(dur, 1),
            "窗口": win,
            "head_pitch_range": feats.get("pitch_range") or [],
            "window_variance": "low" if feats.get("variance", 1) < 0.6 else "high",
            "hand_motion": ("periodic" if feats.get("hand_motion", 0) > 8 else "non_periodic"),
            "动作能量": feats.get("hand_motion", 0),
            "方差": feats.get("variance", 0),
            "来源": "本地", "ts": now,
        }

    def drain_queue(self, now, max_active=3):
        """把有界队列里等待最久的可疑座位转成活跃采样（上限 max_active）。"""
        while self._queue and len(self._active) < max_active:
            ts, seat = self._queue.pop(0)
            if now - ts > self.QUEUE_TTL:
                continue
            self._active[seat] = [now, []]


class EventLog:
    """按「座位 + ±30 秒时间窗」归并；不覆盖，证据叠加。"""

    WINDOW = 30.0

    def __init__(self):
        self._items = []

    def add(self, ev, source):
        seat = str(ev.get("座位") or "—")
        kind = str(ev.get("类型") or "")
        now = float(ev.get("ts") or time.time())
        rec = None
        for it in self._items:
            if it["座位"] == seat and abs(now - it["last"]) <= self.WINDOW:
                rec = it
                break
        if rec is None:
            rec = {"座位": seat, "类型": kind, "来源": [source],
                   "置信度": 0.6 if source == "本地" else 0.7,
                   "信号": [{ "来源": source, "类型": kind, "ts": now }],
                   "首个": now, "last": now,
                   "持续": ev.get("持续"), "证据": []}
            self._items.append(rec)
        else:
            rec["last"] = now
            rec["信号"].append({"来源": source, "类型": kind, "ts": now})
            if source not in rec["来源"]:
                rec["来源"].append(source)
            same = [s for s in rec["信号"] if s["类型"] == kind]
            if len(same) >= 2:
                rec["置信度"] = min(1.0, rec["置信度"] + 0.25)  # 双模同向叠加
            elif kind and kind != rec["类型"]:
                # 结论相反：较新者为主，旧结论保留为证据（影子）
                rec["证据"].append("影子：%s→%s" % (rec["类型"], kind))
                rec["类型"] = kind
            if ev.get("持续"):
                rec["持续"] = max(rec.get("持续") or 0, float(ev.get("持续")))
        for k in ("head_pitch_range", "window_variance", "hand_motion", "动作能量", "窗口"):
            if ev.get(k) is not None:
                rec[k] = ev[k]
        return rec

    def covered(self, window=300.0, now=None):
        """最近一段时间本地已覆盖的座位（模式一定向补盲用）。"""
        now = now or time.time()
        return sorted({it["座位"] for it in self._items
                       if "本地" in it.get("来源", []) and now - it["last"] <= window})

    def summary(self, rec):
        src = "+".join(rec.get("来源") or [])
        extra = "；".join((rec.get("证据") or [])[-2:])
        return "%s · %s（%s，置信 %.0f%%）%s" % (
            rec.get("座位"), rec.get("类型"), src,
            int(round(float(rec.get("置信度", 0.6)) * 100)),
            (" · " + extra) if extra else "")


def semantic_prompt(evidences):
    """结构化证据包（纯文本，不含图片）→ 云端语义归纳提示词。"""
    lines = []
    for e in evidences:
        lines.append(
            "seat=%s, window=%s (%ss)\n"
            "  head_pitch_range=%s, window_variance=%s, hand_motion=%s energy=%s\n"
            "  neighbor_events=%s, prior=%s" % (
                e.get("座位"), e.get("窗口"), e.get("持续"),
                e.get("head_pitch_range"), e.get("window_variance"),
                e.get("hand_motion"), e.get("动作能量"),
                e.get("neighbor_events", "none"), e.get("prior", "none")))
    return ("下面是教室本地视觉哨兵的结构化证据（没有上传图片，只有数字）。\n"
            "请做跨窗口归纳：哪些座位可能存在问题行为、类型与可信度如何；"
            "只根据证据说，不要编造画面细节。\n\n" + "\n".join(lines))


def analyze_clip(video_path, grid=None, n_frames=75, seconds=10.0,
                 seats_per_frame=6, seed=None):
    """把一段视频（默认前 10 秒）随机抽 n_frames 帧，做本地连续动作分析。

    - NanoDet 每帧检测人，映射到座位；
    - 每帧随机轮询若干座位，做 ROI 特征 + FaceMesh 头姿；
    - 汇总每个座位的在场率、动作能量、头姿，输出事件。
    返回 {"frames": 实际采样数, "seats": {...}, "events": [...]}。
    """
    import cv2
    import random as _random
    grid = grid or SeatGrid(5, 6)
    rng = _random.Random(seed)
    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    if not total or not W:
        cap.release()
        return {"frames": 0, "seats": {}, "events": [], "error": "读不到视频"}
    limit = min(total, int(seconds * fps)) if seconds else total
    n = min(n_frames, limit)
    picks = sorted(rng.sample(range(limit), n))
    rois = {lb: (x, y, w, h) for lb, x, y, w, h in grid.rois(W, H)}
    labels = list(rois.keys())
    cycle = labels[:]
    rng.shuffle(cycle)
    ci = 0
    people_det = visions.people_detector()
    face = visions.face_mesh()
    stats = {lb: {"样本": 0, "在场": 0, "动作": [], "pitch": [], "yaw": [],
                  "seq": []}
             for lb in labels}
    prev_gray = None
    global_motion = []
    got = 0
    for idx in picks:
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ok, frame = cap.read()
        if not ok:
            continue
        got += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        occupied = set()
        if people_det is not None:
            try:
                for x1, y1, x2, y2, conf in people_det.detect(frame):
                    seat = grid.seat_of((x1 + x2) / 2.0, (y1 + y2) / 2.0, W, H)
                    if seat:
                        occupied.add(seat)
            except Exception:
                pass
        diff = None if prev_gray is None or prev_gray.shape != gray.shape else \
            cv2.absdiff(gray, prev_gray)
        prev_gray = gray
        if diff is not None:
            global_motion.append(float(diff.mean()))
        # 每帧轮询 3 个座位（循环洗牌，保证覆盖所有座位）
        for k in range(seats_per_frame):
            if not cycle:
                break
            seat = cycle[ci % len(cycle)]
            ci += 1
            x, y, w, h = rois[seat]
            roi = frame[y:y + h, x:x + w]
            groi = gray[y:y + h, x:x + w]
            if roi.size == 0:
                continue
            st = stats[seat]
            st["样本"] += 1
            here = 1 if seat in occupied else 0
            st["在场"] += here
            st["seq"].append(here)
            if diff is not None:
                st["动作"].append(float(diff[y:y + h, x:x + w].mean()))
            if face is not None and k == 0:
                try:
                    ff = face.features(roi)
                    if ff:
                        st["pitch"].append(ff["pitch"])
                        st["yaw"].append(ff["yaw"])
                except Exception:
                    pass
    cap.release()
    import numpy as np
    events = []
    gm = float(np.mean(global_motion)) if global_motion else 0.0
    for lb, st in stats.items():
        if st["样本"] < 3:
            continue
        ever = st["在场"] > 0          # 从没出现过人的格子（过道/墙）不报离座
        present = st["在场"] / float(st["样本"])
        motion = float(np.mean(st["动作"])) if st["动作"] else 0.0
        rel = max(0.0, motion - gm)    # 扣掉全局镜头晃动
        pitch = float(np.mean(st["pitch"])) if st["pitch"] else None
        pstd = float(np.std(st["pitch"])) if len(st["pitch"]) > 1 else 0.0
        yaw = float(np.mean(st["yaw"])) if st["yaw"] else 0.0
        seq = st.get("seq") or []
        half = len(seq) // 2
        early = (sum(seq[:half]) / float(half)) if half else 0.0
        late = (sum(seq[half:]) / float(len(seq) - half)) if seq[half:] else 0.0
        # 只有「前半段在、后半段持续不在」才算离座，避免单帧漏检误报
        if (ever and len(seq) >= 10 and early >= 0.85 and late <= 0.1):
            events.append({"座位": lb, "类型": "离座", "在场率": round(present, 2),
                           "前半": round(early, 2), "后半": round(late, 2),
                           "动作": round(rel, 1), "样本": st["样本"]})
        elif ever and pitch is not None and pstd < 6 and pitch < -15:
            events.append({"座位": lb, "类型": "低头偏离", "pitch": round(pitch, 1),
                           "方差": round(pstd, 1), "样本": st["样本"]})
        elif ever and rel > 12 and abs(yaw) > 15:
            events.append({"座位": lb, "类型": "回头", "yaw": round(yaw, 1),
                           "动作": round(rel, 1), "样本": st["样本"]})
        elif ever and rel > 14:
            events.append({"座位": lb, "类型": "交头接耳", "动作": round(rel, 1),
                           "样本": st["样本"]})
    return {"frames": got, "seats": stats, "events": events,
            "global_motion": round(gm, 1)}


def _analyze_frames(frames, grid, seed=None, cancel=None):
    """对一组连续帧做本地深度分析，返回 (events, seats_stats)。"""
    import cv2
    import random as _random
    import numpy as np
    rng = _random.Random(seed)
    if not frames:
        return [], {}
    H, W = frames[0].shape[:2]
    rois = {lb: (x, y, w, h) for lb, x, y, w, h in grid.rois(W, H)}
    labels = list(rois.keys())
    stats = {lb: {"样本": 0, "在场": 0, "动作": [], "pitch": [], "yaw": [],
                  "seq": []} for lb in labels}
    people_det = visions.people_detector()
    face = visions.face_mesh()
    # 每组只挑 3 帧、每帧 1 个座位做 FaceMesh，控制耗时
    face_jobs = set()
    if face is not None and labels:
        for _ in range(min(3, len(frames))):
            face_jobs.add((rng.randrange(len(frames)), rng.choice(labels)))
    import time as _time
    prev = None
    for fi, frame in enumerate(frames):
        _time.sleep(0)      # 让出 GIL，别把界面卡住
        if cancel and cancel():
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        occupied = set()
        if people_det is not None:
            try:
                for x1, y1, x2, y2, conf in people_det.detect(frame):
                    seat = grid.seat_of((x1 + x2) / 2.0, (y1 + y2) / 2.0, W, H)
                    if seat:
                        occupied.add(seat)
            except Exception:
                pass
        diff = None if prev is None or prev.shape != gray.shape else cv2.absdiff(gray, prev)
        prev = gray
        for lb, (x, y, w, h) in rois.items():
            st = stats[lb]
            st["样本"] += 1
            here = 1 if lb in occupied else 0
            st["在场"] += here
            st["seq"].append(here)
            if diff is not None:
                st["动作"].append(float(diff[y:y + h, x:x + w].mean()))
            if (fi, lb) in face_jobs:
                try:
                    ff = face.features(frame[y:y + h, x:x + w])
                    if ff:
                        st["pitch"].append(ff["pitch"])
                        st["yaw"].append(ff["yaw"])
                except Exception:
                    pass
    gm = float(np.mean([float(m) for st in stats.values() for m in st["动作"]])) if stats else 0.0
    rel_map = {}
    for lb, st in stats.items():
        motion = float(np.mean(st["动作"])) if st["动作"] else 0.0
        rel_map[lb] = max(0.0, motion - gm)
    hot = {lb for lb, v in rel_map.items() if v > 12}
    events = []
    for lb, st in stats.items():
        if st["样本"] < 8:
            continue
        ever = st["在场"] > 0
        present = st["在场"] / float(st["样本"])
        rel = rel_map.get(lb, 0.0)
        seq = st["seq"]
        half = len(seq) // 2
        early = (sum(seq[:half]) / float(half)) if half else 0.0
        late = (sum(seq[half:]) / float(len(seq) - half)) if seq[half:] else 0.0
        pitch = float(np.mean(st["pitch"])) if st["pitch"] else None
        pstd = float(np.std(st["pitch"])) if len(st["pitch"]) > 1 else 0.0
        yaw = float(np.mean(st["yaw"])) if st["yaw"] else 0.0
        if ever and early >= 0.85 and late <= 0.1:
            events.append({"座位": lb, "类型": "离座", "在场率": round(present, 2),
                           "动作": round(rel, 1), "样本": st["样本"]})
        elif ever and pitch is not None and pstd < 6 and pitch < -15:
            events.append({"座位": lb, "类型": "低头偏离", "pitch": round(pitch, 1),
                           "方差": round(pstd, 1), "样本": st["样本"]})
        elif ever and rel > 12 and abs(yaw) > 15:
            events.append({"座位": lb, "类型": "回头", "yaw": round(yaw, 1),
                           "动作": round(rel, 1), "样本": st["样本"]})
        elif ever and rel > 14 and _neighbor_hot(lb, hot):
            events.append({"座位": lb, "类型": "交头接耳", "动作": round(rel, 1),
                           "样本": st["样本"]})
    return events, stats


def _neighbor_hot(seat, hot):
    try:
        x, y = seat.replace("第", "").replace("排", " ").replace("列", "").split()
        x, y = int(x), int(y)
    except Exception:
        return False
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        if seat_label(x + dx, y + dy) in hot:
            return True
    return False


def analyze_deep(video_path, grid=None, total_frames=300, groups=20,
                 step_sec=0.3, parallel=2, seed=None, progress=None, cancel=None):
    """300 帧分 20 组，每组 15 帧顺序取（0.3s 一帧），起点随机，2 组并行。

    返回 {"groups": [...], "frames": N, "summary_text": "..."}；
    云端文本归纳由调用方（monitor）完成。
    """
    import concurrent.futures as cf
    import cv2
    import os as _os
    import random as _random
    import shutil
    import tempfile
    grid = grid or SeatGrid(5, 6)
    rng = _random.Random(seed)
    # 网络盘/共享盘读帧极慢：先复制到本地临时目录再分析
    src = video_path
    tmp_copy = None
    try:
        drive = _os.path.splitdrive(_os.path.abspath(video_path))[0].upper()
        if drive and drive != "C:":
            tmp_copy = _os.path.join(
                tempfile.gettempdir(),
                "seewo_vid_%d.mp4" % int(__import__("time").time() * 1000))
            shutil.copy2(video_path, tmp_copy)
            src = tmp_copy
    except Exception:
        tmp_copy = None
        src = video_path
    cap = cv2.VideoCapture(src)
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if not total:
        cap.release()
        if tmp_copy:
            try:
                _os.remove(tmp_copy)
            except Exception:
                pass
        return {"groups": [], "frames": 0, "summary_text": "", "error": "读不到视频"}
    per_group = max(2, total_frames // groups)
    step = max(1, int(round(fps * step_sec)))
    span = per_group * step
    max_start = max(0, total - span - 1)
    starts = [rng.randint(0, max_start) for _ in range(groups)]

    # 顺序读一遍视频，只保留需要的 300 帧（缩到 640 宽，省内存）
    needed = {}
    for g in range(groups):
        for i in range(per_group):
            needed.setdefault(starts[g] + i * step, []).append((g, i))
    groups_frames = [[None] * per_group for _ in range(groups)]
    max_idx = max(needed) if needed else 0
    idx = 0
    while idx <= max_idx:
        if cancel and cancel():
            break
        # grab 只解码、不转 BGR；只有需要的帧才 retrieve（保持原分辨率）
        ok = cap.grab()
        if not ok:
            break
        if idx in needed:
            ok2, f = cap.retrieve()
            if ok2:
                for g, i in needed[idx]:
                    groups_frames[g][i] = f
        idx += 1
    cap.release()
    raw = [(g, starts[g], [fr for fr in groups_frames[g] if fr is not None])
           for g in range(groups)]

    def work(item):
        g, s, frames = item
        if cancel and cancel():
            return g, s, [], {}
        ev, st = _analyze_frames(frames, grid, seed=(seed or 0) + g,
                                 cancel=cancel)
        return g, s, ev, st

    results = []
    with cf.ThreadPoolExecutor(max_workers=max(1, int(parallel))) as ex:
        for r in ex.map(work, raw):
            results.append(r)
            if progress:
                try:
                    progress(len(results), groups)
                except Exception:
                    pass
    results.sort(key=lambda x: x[0])

    lines = []
    total_ev = 0
    groups_out = []
    for g, s, ev, st in results:
        t0 = s / fps
        t1 = (s + span) / fps
        window = "%02d:%04.1f-%02d:%04.1f" % (
            int(t0 // 60), t0 % 60, int(t1 // 60), t1 % 60)
        total_ev += len(ev)
        desc = []
        for e in ev:
            desc.append("%s %s(动作%s,pitch%s,yaw%s)" % (
                e.get("座位"), e.get("类型"), e.get("动作"),
                e.get("pitch"), e.get("yaw")))
        line = "组%02d 窗口%s：%s" % (g + 1, window,
                                       "；".join(desc) if desc else "无明显异常")
        lines.append(line)
        groups_out.append({"组": g + 1, "窗口": window, "events": ev})
    summary = "\n".join(lines)
    if tmp_copy:
        try:
            _os.remove(tmp_copy)
        except Exception:
            pass
    return {"groups": groups_out, "frames": per_group * groups,
            "summary_text": summary, "events": total_ev,
            "per_group": per_group, "step_sec": step_sec}


def audio_peaks(video_path, top=2, win=0.5, min_gap=1.0):
    """扫描视频音轨，返回最响的 top 个时刻 [(秒, dBFS), ...]。

    没有音轨/解码失败时返回 []。用 PyAV（faster-whisper 已带）。
    """
    try:
        import av
        import numpy as np
    except Exception:
        return []
    try:
        container = av.open(video_path)
    except Exception:
        return []
    if not container.streams.audio:
        container.close()
        return []
    stream = container.streams.audio[0]
    rate = int(getattr(stream, "rate", 0) or 44100)
    chunks = []
    try:
        for frame in container.decode(stream):
            arr = frame.to_ndarray()
            x = np.asarray(arr)
            if x.ndim > 1:
                x = x.mean(axis=0)
            x = x.astype(np.float32)
            if x.size and float(np.abs(x).max()) > 1.5:
                x = x / 32768.0
            chunks.append(x)
    except Exception:
        pass
    finally:
        try:
            container.close()
        except Exception:
            pass
    if not chunks:
        return []
    data = np.concatenate(chunks)
    win_n = max(1, int(rate * win))
    n = data.size // win_n
    if n < 1:
        return []
    peaks = []
    for i in range(n):
        seg = data[i * win_n:(i + 1) * win_n]
        rms = float(np.sqrt(np.mean(seg * seg) + 1e-12))
        dbfs = 20.0 * np.log10(max(rms, 1e-6))
        peaks.append((dbfs, (i + 0.5) * win))
    peaks.sort(reverse=True)
    picked = []
    for dbfs, sec in peaks:
        if all(abs(sec - s) >= min_gap for _, s in picked):
            picked.append((dbfs, sec))
        if len(picked) >= top:
            break
    return [(round(sec, 1), round(float(dbfs), 1)) for dbfs, sec in picked]


def frame_at(video_path, seconds):
    """取视频某时刻的一帧（BGR），失败返回 None。"""
    import cv2
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return None
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(max(0, seconds) * fps))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None
