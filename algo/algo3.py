"""按音符规划多指触控，按毫秒校验动态噪域和设备边界。"""
import math
from bisect import bisect_left, bisect_right
from itertools import chain
from enum import Enum
from sys import stdout
from typing import Optional, Iterator, Union

from block_area import (BlockAreas, MIN_DIST, MAX_RELOCATION_DISTANCE, PlacementFailure,
                        judge_line_ends, margin_at, point_line_distance)
from chart import Chart
from note import Note
from utils import recalc_pos
from .algo_base import TouchAction, TouchEvent


class SimpleNote:
    note_type: int
    timestamp: int
    pos: tuple[float, float]
    angle: float
    line: Optional[tuple[tuple[float, float], tuple[float, float]]]  # 判定线两端点
    note_id: int  # 谱面音符序号，用于报告无解原因

    def __init__(self, note_type: int, timestamp: int, pos: tuple[float, float], angle: float,
                 line: Optional[tuple[tuple[float, float], tuple[float, float]]] = None, note_id: int = -1):
        self.note_type = note_type
        self.timestamp = timestamp
        self.pos = pos
        self.angle = angle
        self.line = line
        self.note_id = note_id
        self.press_ms = MIN_PRESS_MS
        self.planned = None
        self.edge_hold = False
        self.side = 0
        self.flick_delay = 0
        self.next_drag = None
        self.standalone_drag = False
        self.drag_line = None
        self.drag_dwell_ms = 1
        self.continuation = False


class Frame:
    timestamp: int

    unallocated: list[list[SimpleNote]]
    allocated: list[list[SimpleNote]]

    def __init__(self, timestamp: int, blocks: BlockAreas):
        self.timestamp = timestamp
        self.blocks = blocks

        self.unallocated = [[] for _ in range(4)]
        self.allocated = [[] for _ in range(4)]

    def add(self, note_type: int, pos: tuple[float, float], angle: float,
            line: Optional[tuple[tuple[float, float], tuple[float, float]]] = None, note_id: int = -1,
            side: int = 0, *, continuation: bool = False):
        if side:
            # 沿当前判定线法线分离双面触点，保留沿线投影。
            # 同侧还有 Tap/Hold 时，独立 Drag 使用更外侧的轨道。
            distance = side * (MIN_DIST + 4 + (32 if note_type == Note.DRAG and not continuation else 0))
            pos = pos[0] - distance * math.sin(angle), pos[1] + distance * math.cos(angle)
        pos = recalc_pos(pos, math.sin(angle), math.cos(angle))
        # 避让统一交给分配器。
        # TAP/FLICK 的位置避也让 PointerAllocator 在知道按压时长后再做，
        # 这里只负责把角度换算后的目标位置交出去。
        self.unallocated[note_type - 1].append(
            SimpleNote(note_type, self.timestamp, pos, angle, line, note_id))
        self.unallocated[note_type - 1][-1].side = side
        self.unallocated[note_type - 1][-1].continuation = continuation

    def taps(self) -> Iterator[SimpleNote]:
        taps = self.unallocated[Note.TAP - 1]
        while taps:
            yield taps.pop(0)

    def drags(self) -> Iterator[SimpleNote]:
        drags = self.unallocated[Note.DRAG - 1]
        while drags:
            yield drags.pop(0)

    def flicks(self) -> Iterator[SimpleNote]:
        flicks = self.unallocated[Note.FLICK - 1]
        while flicks:
            yield flicks.pop(0)


class Frames:
    frames: dict[int, Frame]

    def __init__(self, blocks: BlockAreas):
        self.frames = {}
        self.blocks = blocks

    def __getitem__(self, timestamp: int) -> Frame:
        if timestamp not in self.frames:
            self.frames[timestamp] = Frame(timestamp, self.blocks)
        return self.frames[timestamp]


    def __iter__(self) -> Iterator[Frame]:
        return iter(sorted(self.frames.values(), key=lambda f: f.timestamp))

    def __len__(self) -> int:
        return len(self.frames)


class Pointer:
    id: int
    note: Optional[SimpleNote]
    age: int  # 距离最后一次事件的时间(ms)，为负表示仍在执行flick
    sent_at: int  # 最后一次发送MOVE的时间(ms)
    pressed_at: int  # 最近一次按下的时间(ms)

    def __init__(self, pid: int, note: Optional[SimpleNote] = None, age: int = 0):
        self.id = pid
        self.note = note
        self.age = age
        self.sent_at = -10 ** 9
        self.pressed_at = -10 ** 9
        self.used = False  # 是否曾被分配过音符，用于统计复用次数


def distance_of(note1: Optional[SimpleNote], note2: SimpleNote) -> float:
    if note1 is None:
        return math.inf
    x1, y1 = note1.pos
    x2, y2 = note2.pos
    return (x2 - x1) ** 2 + (y2 - y1) ** 2


flick_start = -50
flick_end = 50
flick_scale_factor = 100
flick_step = 5  # flick滑动时每隔多少ms发送一次MOVE
flick_check_step = 1  # 轨迹校验步长(ms)，比发送步长细，避免采样漏检
drag_step = 8  # hold延续时每隔多少ms发送一次MOVE，过密会导致游戏卡顿
release_ms = 300  # 指针空闲超过该时长即抬起
MIN_PRESS_MS = 40  # 单次按压的最短持续时间，过短的按压游戏可能无法识别
PREFERRED_REUSE_GAP_MS = 80  # 从计划 UP 起算，池内无替代时允许缩短
MAX_POINTERS = 25  # Algo3 规划与发送共用的指针上限


class AllocFailure(Enum):
    """指针分配失败的原因（与 PlacementFailure 区分：这里是资源耗尽而非落点无解）"""
    POINTER_LIMIT_EXCEEDED = 'POINTER_LIMIT_EXCEEDED'  # 已达 max_pointers 且无可复用指针


def flick_path_clear(blocks: BlockAreas, t_ms: int, x0: float, y0: float, dx: float, dy: float,
                     line: Optional[tuple[tuple[float, float], tuple[float, float]]] = None,
                     min_dist: float = 0.0, *,
                     duration: int = flick_end - flick_start) -> bool:
    """滑动轨迹的每个采样点都不在噪域(含动态边距)内，且满足判定线垂直距离约束"""
    for t in range(t_ms, t_ms + duration + 1, flick_check_step):
        k = (t - t_ms) / duration
        px, py = x0 + dx * k, y0 + dy * k
        if not (0 <= px <= 1280 and 0 <= py <= 720):
            return False
        if blocks.blocked(px, py, t / 1000, margin_at(t / 1000)):
            return False
        if line is not None and min_dist > 0:
            try:
                if point_line_distance((px, py), line) < min_dist:
                    return False
            except ValueError:
                return False
    return True


# ---- 实验分支：指针路径 NF 校验（只记录，不改变事件） ----
NF_CHECK_STEP_MS = 1  # 路径校验步长(ms)


def path_nf_violations(blocks: BlockAreas, t_start_ms: int, t_end_ms: int,
                       path_at, step_ms: int = NF_CHECK_STEP_MS) -> list[tuple[int, float, float]]:
    """对 [t_start_ms, t_end_ms] 区间内的指针路径逐 step_ms 采样，返回所有落在噪域内的采样点。

    path_at(t_ms) -> (x, y) 给出 t 时刻的指针真实位置（像素，y 向下）。
    返回 [(t_ms, x, y), ...]；为空表示该区间无 NF 冲突。
    """
    hits: list[tuple[int, float, float]] = []
    for t in range(t_start_ms, t_end_ms + 1, step_ms):
        x, y = path_at(t)
        if blocks.blocked(x, y, t / 1000, margin_at(t / 1000)):
            hits.append((t, x, y))
    return hits


class DeviceField:
    """同时检查逻辑点及最终设备像素，避免取整和 VNF 二次移动破坏避让。"""
    def __init__(self, blocks, size, edge):
        self.blocks = blocks
        self.width, self.height = size
        self.scale = self.height / 720
        self.offset = (self.width - self.height * 16 // 9) // 2
        self.edge = edge

    def blocked(self, x, y, t, margin):
        px = self.offset + round(x * self.scale)
        py = round(y * self.scale)
        if not (0 <= px < self.width and self.edge <= py <= min(self.height-1, self.height-self.edge)):
            return True
        return (self.blocks.blocked(x, y, t, margin) or
                self.blocks.blocked((px-self.offset)/self.scale, py/self.scale, t, margin))


# 沿用 match 的 100px 切向容差，留出设备取整空间。
def _strip(pos, nx, ny, limit, step=4):
    x, y = pos
    for tangent in [0] + [sign*d for d in range(8, 193, 8) for sign in (1, -1)]:
        if abs(tangent) > limit:
            continue
        radius = math.sqrt(limit**2 - tangent**2)
        yield from _normal_candidates(x + tangent*ny, y - tangent*nx, nx, ny, 1, radius, step)


def find_clear_press(blocks, t_ms, pos, duration, line=None, min_dist=0.0,
                     nx_dir=0.0, ny_dir=1.0, max_relocation=MAX_RELOCATION_DISTANCE):
    for x, y in _strip(pos, nx_dir, ny_dir, max_relocation):
        if not (0 <= x <= 1280 and 0 <= y <= 720):
            continue
        if line and point_line_distance((x, y), line) < min_dist:
            continue
        if all(_point_clear(blocks, tt, x, y) for tt in range(t_ms, t_ms + duration + 1)):
            return (x, y), None
    return None, PlacementFailure.NO_VALID_POSITION


def find_clear_flick(blocks, t_ms, note, min_dist=0.0, max_relocation=MAX_RELOCATION_DISTANCE,
                     *, duration=flick_end - flick_start):
    nx, ny = -math.sin(note.angle), math.cos(note.angle)
    for x, y in _strip(note.pos, nx, ny, max_relocation):
        for sign in (1, -1):
            dx, dy = sign * nx * flick_scale_factor, sign * ny * flick_scale_factor
            if flick_path_clear(blocks, t_ms, x, y, dx, dy, note.line, min_dist, duration=duration):
                return (x, y, dx, dy), None
    return None, PlacementFailure.NO_VALID_POSITION


class PointerAllocator:
    pointers: list[Pointer]
    events: dict[int, list[TouchEvent]]
    last_timestamp: Optional[int]
    now: int
    reserved: set[int]
    skipped: list[tuple[int, int, float, float, Union[PlacementFailure, AllocFailure]]]  # (时间ms, 音符类型, 原始x, 原始y, 原因)

    def __init__(self, max_pointers_count: int = MAX_POINTERS, begin_at: int = 1000,
                 max_pointers: Optional[int] = MAX_POINTERS):
        if max_pointers is not None and max_pointers_count > max_pointers:
            raise ValueError(f'初始指针数 {max_pointers_count} 超过上限 {max_pointers}')
        self.tap_times = []
        self.tap_targets = []
        self.pointers = [Pointer(i + begin_at) for i in range(max_pointers_count)]
        self.max_pointers = max_pointers
        self._next_id = begin_at + max_pointers_count  # 新建指针ID单调递增，不与已有ID冲突
        self.events = {}
        self.last_timestamp = None
        self.reserved = set()
        self.skipped = []
        self.tags: dict[tuple[int, int], tuple[int, float]] = {}  # (pointer, DOWN ms) -> (note type, normal angle)
        self.last_pos: dict[int, tuple[int, float, float]] = {}  # pointer id -> (ms, x, y) of last sent event
        self.drag_failures: list[tuple[int, int, float, float, int]] = []  # (ms, note type, x, y, pointer id)
        self.live_notes = {}
        self.guard_moves = 0
        self.guard_failures = 0
        self.created_count = 0
        self.reuse_count = 0
        self.allocation_failures = 0
        self.peak_active = 0

    def stats(self) -> dict[str, int]:
        return {'created': self.created_count, 'pool_size': len(self.pointers),
                'peak_active': self.peak_active, 'reuse': self.reuse_count,
                'alloc_failures': self.allocation_failures}

    def _mark_used(self, pointer: Pointer):
        if pointer.used:
            self.reuse_count += 1
        pointer.used = True

    def _release_at(self, pointer: Pointer) -> int:
        return min(max(self.now - pointer.age + pointer.note.drag_dwell_ms, pointer.pressed_at + MIN_PRESS_MS), self.now)

    def alloc(self, note: SimpleNote) -> Optional[Pointer]:
        """取得一个用于按下 note 的指针。

        策略（MIN_PRESS_MS）：只复用已满足最短按压时长的闲置指针；若没有，则新建。
        不复用仍处于按压锁定期内的指针，因为那样会迫使其在 MIN_PRESS_MS 内抬起，
        违反按压时长约束。已达 max_pointers 且无可用指针时返回 None，由调用方记录跳过。
        """
        free = [p for p in self.pointers
                if p.id not in self.reserved and (p.note is None or p.age > 0)]
        ready = [p for p in free if p.note is None or p.pressed_at + MIN_PRESS_MS <= self.now]
        if ready:
            return min(ready, key=lambda p: distance_of(p.note, note))
        if self.max_pointers is not None and len(self.pointers) >= self.max_pointers:
            return None
        pointer = Pointer(self._next_id)
        self._next_id += 1
        self.pointers.append(pointer)
        self.created_count += 1
        return pointer

    def _skip(self, note: SimpleNote, reason: Union[PlacementFailure, AllocFailure]):
        """记录被跳过的音符；资源耗尽类原因同时计入 allocation_failures"""
        if isinstance(reason, AllocFailure):
            self.allocation_failures += 1
        self.skipped.append((self.now, note.note_type, note.pos[0], note.pos[1], reason))

    def check(self, note: SimpleNote) -> Optional[Pointer]:
        ox, oy = note.pos
        ca, sa = math.cos(note.angle), math.sin(note.angle)
        for pointer in self.pointers:
            if pointer.note is None or pointer.age < 0:  # 闲置指针或正在执行flick的指针
                continue
            # TODO: 考虑flick在移动时的影响
            px, py = pointer.note.pos
            if abs((px - ox) * ca + (py - oy) * sa) < 100:
                return pointer
        return None

    def match(self, notes: list[SimpleNote]) -> list[Optional[Pointer]]:
        """为每个 drag 音符分配一个不重复的指针：按距离从近到远贪心匹配，同一指针只能对应一个音符"""
        candidates = []  # (距离平方, 音符序号, 指针)
        for i, note in enumerate(notes):
            ox, oy = note.pos
            ca, sa = math.cos(note.angle), math.sin(note.angle)
            for pointer in self.pointers:
                if pointer.note is None or pointer.age < 0:
                    continue
                # 先锁定长按原指针，防止交叉时被更近的独立 Drag 抢走。
                if note.continuation and note.note_id >= 0 and pointer.note.note_id == note.note_id:
                    candidates.append((-3, i, pointer))
                    continue
                if pointer.note.next_drag is not None:
                    if pointer.note.next_drag is note:
                        candidates.append((-2, i, pointer))
                    continue
                if note.side and pointer.note.note_id != note.note_id:
                    # 双面 Drag 单独起按，长按续帧只沿用自己的指针。
                    continue
                px, py = pointer.note.pos
                if note.side or abs((px - ox) * ca + (py - oy) * sa) < 100:
                    distance = (px - ox) ** 2 + (py - oy) ** 2
                    candidates.append((-1 if note.side else distance, i, pointer))
        result: list[Optional[Pointer]] = [None] * len(notes)
        used: set[int] = set()
        for _, i, pointer in sorted(candidates, key=lambda c: c[0]):
            if result[i] is None and pointer.id not in used:
                result[i] = pointer
                used.add(pointer.id)
        # 相邻双黄条和短间隔单黄条沿各自判定线接续，避免在后续 Tap 附近再次 DOWN。
        pending = [i for i, n in enumerate(notes) if result[i] is None
                   and n.standalone_drag and not n.side and n.drag_line is not None]
        if pending:
            fast_single = len(pending) == 1
            min_gap, max_gap = (drag_step, MIN_PRESS_MS - 1) if fast_single else (MIN_PRESS_MS, 80)
            for i in pending:
                target = notes[i]
                options = []
                bridge = fast_single and self._parallel_tap_risk(target)
                for p in self.pointers:
                    prev = p.note
                    if (p.id in used or p.age < 0 or not prev or not prev.standalone_drag or prev.side
                            or prev.next_drag):
                        continue
                    gap = self.now - prev.timestamp
                    if not (prev.drag_line is target.drag_line and min_gap <= gap <= max_gap
                            or bridge and MIN_PRESS_MS <= gap <= 200
                            and math.cos(prev.angle - target.angle) > 0.98):
                        continue
                    last = self.last_pos.get(p.id)
                    if not last or self.now - last[0] < drag_step:
                        continue
                    distance = math.dist(prev.pos, target.pos)
                    if distance > (256 if bridge and gap <= 100 else 160):
                        continue
                    pos = self._drag_pos(target, self.blocks, last)
                    if pos and _segment_clear(self.blocks, last[0], last[1:], self.now, pos):
                        options.append((distance, p.id, p))
                if options:
                    if fast_single:
                        # 最后一段 MOVE 后保留约一帧，避免随即抬手。
                        target.drag_dwell_ms = 17
                    result[i] = min(options)[2]
                    used.add(result[i].id)
        # 常规匹配失败时，优先延续已经完成击打的触点。
        # 仅处理近乎平行的冲突，保留其他音符及双面按压的分配。
        for i in pending:
            target = notes[i]
            if result[i] is not None or not self._parallel_tap_risk(target, include_hold=True):
                continue
            options = []
            for p in self.pointers:
                prev = p.note
                if (p.id in used or not prev or prev.side or prev.next_drag
                        or not MIN_PRESS_MS <= p.age < release_ms
                        or not (prev.standalone_drag or
                                (prev.note_type == Note.TAP and prev.press_ms == MIN_PRESS_MS))):
                    continue
                last = self.last_pos.get(p.id)
                if not last or self.now - last[0] < MIN_PRESS_MS:
                    continue
                distance = math.dist(last[1:], target.pos)
                if (distance <= min(1000, 12 * (self.now - last[0]))
                        and _segment_clear(self.blocks, last[0], last[1:], self.now, target.pos)):
                    options.append((distance, p.id, p))
            if options:
                result[i] = min(options)[2]
                used.add(result[i].id)
                target.drag_dwell_ms = 17
                target.planned = target.pos
        return result

    def _insert(self, timestamp: int, event: TouchEvent):
        if timestamp not in self.events:
            self.events[timestamp] = []
        self.events[timestamp].append(event)

    def _last_xy(self, pointer: Pointer) -> tuple[float, float]:
        last = self.last_pos.get(pointer.id)
        return (last[1], last[2]) if last is not None else pointer.note.pos

    def _down(self, pointer: Pointer, note: SimpleNote, pos: tuple[float, float]):
        # 复用指针前，先在其上一次事件之后释放它（alloc保证 age > 0，因此释放时间 <= now）
        if pointer.note is not None:
            self._insert(self._release_at(pointer), TouchEvent(self._last_xy(pointer), TouchAction.UP, pointer.id))
        self._mark_used(pointer)
        pointer.note = note
        pointer.age = 0
        pointer.sent_at = self.now
        pointer.pressed_at = self.now
        self._insert(self.now, TouchEvent(pos, TouchAction.DOWN, pointer.id))
        self.last_pos[pointer.id] = (self.now, pos[0], pos[1])
        self.tags[(pointer.id, self.now)] = (note.note_type, note.angle)

    def _tap(self, note: SimpleNote, blocks: BlockAreas) -> bool:
        """按下 TAP。先验证落点，合法后才取得指针，避免无效音符产生多余指针；
        无合法点或指针上限耗尽时记录到 skipped，返回 False 且不发送任何事件"""
        original = note.pos
        found, reason = (note.planned, None) if note.planned else find_clear_press(
            blocks, self.now, original, note.press_ms, note.line, MIN_DIST,
            -math.sin(note.angle), math.cos(note.angle))
        if found is None:
            self._skip(note, reason or PlacementFailure.NO_VALID_POSITION)
            return False
        pointer = self.alloc(note)  # 指针选择仍基于原始位置，与落点修正前保持一致
        if pointer is None:
            self._skip(note, AllocFailure.POINTER_LIMIT_EXCEEDED)
            return False
        note.pos = found
        self._down(pointer, note, found)
        return True

    def _flick(self, note: SimpleNote, blocks: BlockAreas) -> bool:
        """执行 FLICK。先验证轨迹，合法后才取得指针；失败时记录到 skipped 且不发送任何事件"""
        duration = flick_end - flick_start - note.flick_delay
        alpha = note.angle
        dx, dy = -math.sin(alpha) * flick_scale_factor, math.cos(alpha) * flick_scale_factor
        if note.side:
            dx, dy = dx * note.side, dy * note.side
        x0, y0 = note.pos
        if not flick_path_clear(blocks, self.now, x0, y0, dx, dy, note.line, MIN_DIST, duration=duration):
            found, reason = find_clear_flick(blocks, self.now, note, MIN_DIST, duration=duration)
            if found is None:
                # NF 在判定时展开时，保留起滑时间与位移，优先在展开前完成滑动。
                # 持续时间按 MOVE 间隔对齐，最后一次 MOVE 后 1 ms 可抬指。
                duration = math.ceil(MIN_PRESS_MS / flick_step) * flick_step
                found, reason = find_clear_flick(blocks, self.now, note, MIN_DIST, duration=duration)
            if found is None:
                self._skip(note, reason or PlacementFailure.NO_VALID_POSITION)
                return False
            x0, y0, dx, dy = found
        pointer = self.alloc(note)
        if pointer is None:
            self._skip(note, AllocFailure.POINTER_LIMIT_EXCEEDED)
            return False
        if pointer.note is not None:
            self._insert(self._release_at(pointer), TouchEvent(self._last_xy(pointer), TouchAction.UP, pointer.id))
        self._mark_used(pointer)
        pointer.pressed_at = self.now
        self._insert(self.now, TouchEvent((x0, y0), TouchAction.DOWN, pointer.id))
        self.tags[(pointer.id, self.now)] = (note.note_type, note.angle)
        for t in range(self.now + flick_step, self.now + duration + 1, flick_step):
            k = (t - self.now) / duration
            self._insert(t, TouchEvent((x0 + dx * k, y0 + dy * k), TouchAction.MOVE, pointer.id))
        self.last_pos[pointer.id] = (self.now + duration, x0 + dx, y0 + dy)
        # 滑动结束点，供后续 check() 与 UP 使用
        note.pos = (x0 + dx, y0 + dy)
        pointer.note = note
        pointer.age = -duration  # 负值：滑动期间该指针不可被分配
        return True

    def _parallel_tap_risk(self, drag, *, include_hold=False):
        """近乎平行时，沿 Drag 法线平移很难避开下一颗 Tap。"""
        start = bisect_left(self.tap_times, self.now + 80)
        end = bisect_right(self.tap_times, self.now + 260)
        for i in range(start, end):
            line, tap = self.tap_targets[i]
            if tap.typ != Note.TAP and (not include_hold or self.tap_times[i] - self.now > 180):
                continue
            t = line.time(self.now / 1000)
            angle = -math.radians(line.angle(t))
            if abs(math.sin(angle - drag.angle)) > 0.12:
                continue
            x, y = line.pos_of(tap, t)
            if abs((drag.pos[0] - x) * math.cos(angle)
                   + (drag.pos[1] - y) * math.sin(angle)) <= 135:
                return True
        return False

    def _avoid_early_tap(self, note, pos, blocks):
        """仅调整新起按的 Drag，沿法线避开后续 Tap 和 Hold 头的投影范围。"""
        if not note.standalone_drag or not self.tap_times:
            return pos
        projections = []
        start = bisect_left(self.tap_times, self.now + 80)
        end = bisect_right(self.tap_times, self.now + 260)
        for i in range(start, end):
            line, tap = self.tap_targets[i]
            # Hold 头只防提前 Good，避免扩大到 Tap 的 Bad 预警区间。
            if tap.typ == Note.HOLD and self.tap_times[i] - self.now > 180:
                continue
            t = line.time(self.now / 1000)
            x, y = line.pos_of(tap, t)
            angle = -math.radians(line.angle(t))
            projections.append((x, y, math.cos(angle), math.sin(angle)))

        def clear(px, py, radius):
            return all(abs((px-x)*ca + (py-y)*sa) > radius for x, y, ca, sa in projections)

        if clear(*pos, 135):
            return pos
        nx, ny = -math.sin(note.angle), math.cos(note.angle)
        # 双面 Drag 可能需要越过同拍 Tap 和 Hold 的重叠判定区。
        limit = 320 if note.side else 192
        for step in range(8, limit + 1, 8):
            for offset in (step, -step):
                x, y = pos[0] + offset * nx, pos[1] + offset * ny
                if note.side and note.side * ((x-note.pos[0])*nx + (y-note.pos[1])*ny) < -32:
                    continue
                if clear(x, y, 144) and all(_point_clear(blocks, ms, x, y)
                                           for ms in range(self.now, self.now + MIN_PRESS_MS + 1)):
                    return x, y
        # 无空闲触点可用时，在黄条中心附近沿线小幅偏移。
        if not note.side:
            for step in range(8, 65, 8):
                for offset in (step, -step):
                    x, y = pos[0] + offset * ny, pos[1] - offset * nx
                    if clear(x, y, 144) and all(_point_clear(blocks, ms, x, y)
                                               for ms in range(self.now, self.now + MIN_PRESS_MS + 1)):
                        return x, y
        return pos

    def _drag(self, pointer: Pointer, note: SimpleNote, blocks: BlockAreas) -> bool:
        """Start a DRAG only when a safe initial position exists."""
        pos = self._drag_pos(note, blocks, None)
        if pos is None:
            self._skip(note, PlacementFailure.NO_VALID_POSITION)
            return False
        self._down(pointer, note, self._avoid_early_tap(note, pos, blocks))
        return True

    def _drag_pos(self, note: SimpleNote, blocks: BlockAreas,
                  prev: Optional[tuple[int, float, float]]) -> Optional[tuple[float, float]]:
        """Find a safe target on the current judge-line normal."""
        tx, ty = note.pos
        previous = (prev[1], prev[2]) if prev is not None else None
        nx, ny = -math.sin(note.angle), math.cos(note.angle)
        # 长按起点受判定线距离和屏幕边距限制。沿法线逐步消除小偏差，
        # 大幅避让仍由原通道策略接管，避免直接跳到另一侧。
        if note.edge_hold and previous is not None:
            offset = (previous[0] - tx) * nx + (previous[1] - ty) * ny
            if abs(offset) <= MIN_DIST + DRAG_SEARCH_STEP:
                remaining = math.copysign(max(0, abs(offset) - DRAG_SEARCH_STEP), offset)
                if isinstance(blocks, DeviceField) and abs(ny) > 1e-8:
                    # 沿法线截到设备可用带，避免最后不足一步时仍停在旧位置。
                    low = blocks.edge / blocks.scale
                    high = min(blocks.height - 1, blocks.height - blocks.edge) / blocks.scale
                    target_y = ty + remaining * ny
                    if not low <= target_y <= high:
                        remaining = (min(high, max(low, target_y)) - ty) / ny
                candidate = tx + remaining * nx, ty + remaining * ny
                if (abs(remaining) <= abs(offset) and _point_clear(blocks, self.now, *candidate)
                        and _segment_clear(blocks, prev[0], previous, self.now, candidate)):
                    return candidate
        edge_fallback = None
        for x, y in _follow_candidates(tx, ty, nx, ny, previous):
            if not _point_clear(blocks, self.now, x, y):
                continue
            # 两侧通道收窄时，优先迁入已有余量的内侧通道，保留边缘作兜底。
            if previous is None or margin_at(self.now / 1000) <= x <= 1280 - margin_at(self.now / 1000):
                return x, y
            if edge_fallback is None:
                edge_fallback = x, y
        if edge_fallback is not None:
            return edge_fallback
        self.drag_failures.append((self.now, note.note_type, tx, ty, -1))
        return None

    def _guard_static(self, blocks: BlockAreas):
        """Guard only intervals that remain pressed in the final event sequence."""
        sequences: dict[int, list[tuple[int, TouchEvent]]] = {}
        for timestamp, events in sorted(self.events.items()):
            for event in events:
                sequences.setdefault(event.pointer, []).append((timestamp, event))
        for pointer_id, sequence in sequences.items():
            angle = 0.0
            note_type = None
            for index, (timestamp, event) in enumerate(sequence):
                if event.action == TouchAction.DOWN:
                    note_type, angle = self.tags[(pointer_id, timestamp)]
                if event.action == TouchAction.UP:
                    note_type = None
                    continue
                if note_type is None or index + 1 == len(sequence):
                    continue
                next_time, next_event = sequence[index + 1]
                if note_type == Note.FLICK and timestamp < next_time and next_time - timestamp <= flick_step:
                    continue
                x, y = event.pos
                last_move = timestamp
                for scan_time in range(timestamp + 1, next_time):
                    if _point_clear(blocks, scan_time, x, y):
                        continue
                    hold_end = min(next_time - 1, scan_time + GUARD_HOLD_MS)
                    live = self.live_notes.get((pointer_id, scan_time))
                    current_angle = live.angle if live else angle
                    nx, ny = -math.sin(current_angle), math.cos(current_angle)
                    origin = live.pos if live else event.pos
                    candidates = _follow_candidates(*origin, nx, ny, (x, y)) if live else _normal_candidates(
                        *origin, nx, ny, 1, GUARD_MAX_RELOCATION, DRAG_SEARCH_STEP)
                    # 横向扫过整条法线时，允许在匹配容差内沿切向小幅移动。
                    tangent = ((origin[0] + d * ny, origin[1] - d * nx)
                               for r in range(8, 193, 8) for d in (r, -r))
                    # 若没有能撑完整段的点，先走安全时间最长的点，下一毫秒继续扫描。
                    best, best_end = None, scan_time - 1
                    for candidate in chain(candidates, tangent):
                        until = scan_time
                        while until <= hold_end and _point_clear(blocks, until, *candidate):
                            until += 1
                        if until - 1 > best_end:
                            best, best_end = candidate, until - 1
                            if best_end == hold_end:
                                break
                    if best is None:
                        self.guard_failures += 1
                        continue
                    # 明确最后一个仍安全的位置，避免提前插值穿过横向扫动的噪域。
                    if (scan_time > last_move + 1 and
                            _point_clear(blocks, scan_time - 1, x, y) and
                            not _segment_clear(blocks, last_move, (x, y), scan_time, best)):
                        self._insert(scan_time - 1, TouchEvent((x, y), TouchAction.MOVE, pointer_id))
                        self.guard_moves += 1
                    last_move = scan_time
                    x, y = best
                    self._insert(scan_time, TouchEvent(best, TouchAction.MOVE, pointer_id))
                    self.guard_moves += 1
                # 两个分离通道之间没有连续安全路径。标明旧位置保持到切换前一毫秒。
                if (next_event.action == TouchAction.MOVE and next_time > last_move + 1
                        and not _segment_clear(blocks, last_move, (x, y), next_time, next_event.pos)):
                    self._insert(next_time - 1, TouchEvent((x, y), TouchAction.MOVE, pointer_id))
                    self.guard_moves += 1
                if next_event.action == TouchAction.UP:
                    self.events[next_time] = [
                        TouchEvent((x, y), item.action, item.pointer) if item is next_event else item
                        for item in self.events[next_time]]

    def add_hold(self, frames, ms, line, note, pos, alpha, ends, note_id, side, hold_ms):
        blocks = frames.blocks
        frames[ms].add(Note.TAP, pos, alpha, ends, note_id, side)
        # 首帧之后按实时长按目标补位，不能要求起点固定到下次周期 MOVE。
        frames[ms].unallocated[0][-1].press_ms = 0
        # 仅回正从设备保护带起按的长按，保留普通长按的通道选择。
        edge_hold = (isinstance(blocks, DeviceField) and blocks.edge > 0 and
                     min(pos[1] * blocks.scale, blocks.height - pos[1] * blocks.scale) < blocks.edge)
        for offset in range(1, hold_ms + 1):
            alpha = - line.angle(line.time((ms + offset) / 1000)) * math.pi / 180
            ends_h = judge_line_ends(line.pos(line.time((ms + offset) / 1000)),
                                     line.angle(line.time((ms + offset) / 1000)))
            frames[ms + offset].add(Note.DRAG,
                                    line.pos_of(note, line.time((ms + offset) / 1000)),
                                    alpha, ends_h, note_id, side, continuation=True)
            frames[ms + offset].unallocated[Note.DRAG - 1][-1].edge_hold = edge_hold

    def _press_heads(self, frame):
        hold_heads = set()
        for note in frame.taps():
            original = note.pos
            if self._tap(note, frame.blocks) and not note.side and note.press_ms == 0:
                hold_heads.add((original, note.angle))
        return hold_heads

    def allocate(self, frame: Frame):
        # 更新pointer age
        self.blocks = frame.blocks
        self.now = frame.timestamp
        if self.last_timestamp is not None:
            for pointer in self.pointers:
                pointer.age += self.now - self.last_timestamp

        # 本帧仍在按住(hold)的指针不可被 tap/flick 复用
        drag_notes = frame.unallocated[Note.DRAG - 1]
        matched = self.match(drag_notes)
        self.reserved = {p.id for p in matched if p is not None}
        self.reserved.update(p.id for p in self.pointers if p.note and p.note.next_drag
                             and p.note.next_drag.timestamp > self.now)

        # 步骤1：分配tap（无解时不发送DOWN）
        hold_heads = self._press_heads(frame)

        # 步骤2: 分配flick（无解时不发送DOWN）
        for note in frame.flicks():
            self._flick(note, frame.blocks)

        # 步骤3：分配drag（沿用步骤0的一对一匹配结果；预留指针未被tap/flick占用）
        for note, pointer in zip(drag_notes, matched):
            # 同向同点的长按起点已覆盖黄条，避免额外按下抢判后续 Tap。
            if (pointer is None and note.standalone_drag and not note.side
                    and (note.pos, note.angle) in hold_heads and self._parallel_tap_risk(note)):
                continue
            if pointer is not None:
                self.live_notes[pointer.id, self.now] = note
                pointer.note = note
                pointer.age = 0
                if self.now - pointer.sent_at >= drag_step:
                    pos = note.planned or self._drag_pos(note, frame.blocks, self.last_pos.get(pointer.id))
                    if pos is not None:
                        self._insert(self.now, TouchEvent(pos, TouchAction.MOVE, pointer.id))
                        pointer.sent_at = self.now
                        self.last_pos[pointer.id] = (self.now, pos[0], pos[1])
                continue
            pointer = self.alloc(note)
            if pointer is None:
                self._skip(note, AllocFailure.POINTER_LIMIT_EXCEEDED)
                continue
            self._drag(pointer, note, frame.blocks)
        frame.unallocated[Note.DRAG - 1] = []
        self.reserved = set()

        # 步骤4：抬起长时间空闲的指针
        for pointer in self.pointers:
            if pointer.note is not None and pointer.age >= release_ms:
                self._insert(self._release_at(pointer), TouchEvent(self._last_xy(pointer), TouchAction.UP, pointer.id))
                pointer.note = None

        self.peak_active = max(self.peak_active, sum(1 for p in self.pointers if p.note is not None))
        self.last_timestamp = frame.timestamp

    def done(self):
        # 释放仍按住的指针，避免结束后残留按下状态
        for pointer in self.pointers:
            if pointer.note is not None:
                release_at = max(self.now - pointer.age + pointer.note.drag_dwell_ms, pointer.pressed_at + MIN_PRESS_MS)
                self._insert(release_at, TouchEvent(self._last_xy(pointer), TouchAction.UP, pointer.id))
                pointer.note = None
        if self.last_timestamp is not None:
            self._guard_static(self.blocks)
        return self.events


DRAG_SEARCH_STEP = 8  # Candidate spacing along the judge-line normal (px)
DRAG_MAX_RELOCATION = 800.0  # Max normal-direction offset from the judge-line target (px)
GUARD_SCAN_STEP_MS = 2  # Static-position NF scan step between events
GUARD_HOLD_MS = 30  # A guard move must stay clear this long
GUARD_MAX_RELOCATION = 800.0  # Guard may move farther: holding inside NF is worse than a long hop


def _normal_candidates(x: float, y: float, nx: float, ny: float, side: int,
                       max_relocation: float, step: float):
    """Yield (x, y) offsets along the normal by increasing distance; side wins ties."""
    yield x, y
    for i in range(1, int(max_relocation // step) + 1):
        for s in (side, -side):
            yield x + s * i * step * nx, y + s * i * step * ny


def _follow_candidates(x, y, nx, ny, previous):
    """从上一触点在当前法线上的投影开始，优先沿用同一侧的安全区。"""
    if previous is None:
        yield from _normal_candidates(x, y, nx, ny, 1, DRAG_MAX_RELOCATION, DRAG_SEARCH_STEP)
        return
    projection = (previous[0] - x) * nx + (previous[1] - y) * ny
    if projection == 0:
        yield from _normal_candidates(x, y, nx, ny, 1, DRAG_MAX_RELOCATION, DRAG_SEARCH_STEP)
        return
    if abs(projection) <= DRAG_MAX_RELOCATION:
        yield x + projection * nx, y + projection * ny
    limit = int(DRAG_MAX_RELOCATION // DRAG_SEARCH_STEP)
    center = max(-limit, min(limit, round(projection / DRAG_SEARCH_STEP)))
    for radius in range(limit + abs(center) + 1):
        for index in ((center,) if radius == 0 else (center - radius, center + radius)):
            if abs(index) <= limit:
                offset = index * DRAG_SEARCH_STEP
                yield x + nx * offset, y + ny * offset


def _point_clear(blocks: BlockAreas, t_ms: int, x: float, y: float) -> bool:
    if not (0 <= x <= 1280 and 0 <= y <= 720):
        return False
    return not blocks.blocked(x, y, t_ms / 1000, margin_at(t_ms / 1000))


def _segment_clear(blocks: BlockAreas, t0: int, p0: tuple[float, float],
                   t1: int, p1: tuple[float, float]) -> bool:
    """逐 1 ms 检查两发送点之间的线性插值路径是否穿过 NF"""
    if t1 <= t0:
        return _point_clear(blocks, t1, p1[0], p1[1])
    for tt in range(t0 + 1, t1 + 1):
        k = (tt - t0) / (t1 - t0)
        if not _point_clear(blocks, tt, p0[0] + (p1[0] - p0[0]) * k, p0[1] + (p1[1] - p0[1]) * k):
            return False
    return True


def validate_pointer_paths(blocks: BlockAreas, events: dict[int, list[TouchEvent]]) -> list[dict]:
    """对每个指针的事件序列，在相邻事件之间按 NF_CHECK_STEP_MS 采样真实路径，
    记录所有落入噪域的采样点（包括 DOWN 位置、MOVE 位置、UP 位置及中间插值轨迹）。
    违规记录仅用于报告；不修改、不删除任何事件。"""
    per_pointer: dict[int, list[tuple[int, TouchAction, tuple[float, float]]]] = {}
    for t in sorted(events):
        for ev in events[t]:
            per_pointer.setdefault(ev.pointer, []).append((t, ev.action, ev.pos))

    records: list[dict] = []
    for pid, seq in per_pointer.items():
        seq.sort(key=lambda e: e[0])
        down_t = None
        for i, (t, action, pos) in enumerate(seq):
            if action == TouchAction.DOWN:
                down_t = t
            if action == TouchAction.UP:
                down_t = None
            # 事件点本身在其时刻校验
            if blocks.blocked(pos[0], pos[1], t / 1000, margin_at(t / 1000)):
                records.append({'pointer': pid, 'kind': action.name, 'time_ms': t,
                                'x': pos[0], 'y': pos[1], 'segment': 'event'})
            # 与下一事件之间的插值路径（仅对仍按住的同一指针）
            if i + 1 < len(seq) and seq[i + 1][1] != TouchAction.DOWN and down_t is not None:
                t2, _, pos2 = seq[i + 1]
                if t2 <= t:
                    continue

                def path_at(tt, t0=t, p0=pos, t1=t2, p1=pos2):
                    k = (tt - t0) / (t1 - t0)
                    return p0[0] + (p1[0] - p0[0]) * k, p0[1] + (p1[1] - p0[1]) * k

                for tt, x, y in path_nf_violations(blocks, t + NF_CHECK_STEP_MS, t2 - NF_CHECK_STEP_MS,
                                                   path_at, NF_CHECK_STEP_MS):
                    records.append({'pointer': pid, 'kind': 'SEGMENT', 'time_ms': tt,
                                    'x': x, 'y': y, 'segment': f'{t}->{t2}'})
    return records


def _rotate_pointer_ids(events, pool_size=MAX_POINTERS, begin_at=1000):
    """按完整 DOWN → UP 生命周期轮换发送 ID，不影响规划阶段的 Drag 匹配。"""
    active = {}
    released = {i: -math.inf for i in range(begin_at, begin_at + pool_size)}
    for ms in sorted(events):
        batch = events[ms]
        for index, event in enumerate(batch):
            source = event.pointer
            if event.action == TouchAction.DOWN:
                # 自定义小池可按需扩充，但发送 ID 不超过全局上限。
                if not released:
                    if len(active) >= MAX_POINTERS:
                        raise ValueError("并发触点超过 Algo3 指针上限")
                    target = begin_at + len(active)
                elif released.get(source, math.inf) <= ms - PREFERRED_REUSE_GAP_MS:
                    target = source
                else:
                    target = min(released, key=released.get)
                released.pop(target, None)
                active[source] = target
            target = active[source]
            batch[index] = event._replace(pointer=target)
            if event.action == TouchAction.UP:
                del active[source]
                released[target] = ms


def _separate_flick_chords(frames: Frames):
    """双押后接多指滑动时，尽量留出一帧抬指空档，保持滑动结束时间。"""
    last_chord = None
    for frame in frames:
        taps = frame.unallocated[Note.TAP - 1]
        flicks = frame.unallocated[Note.FLICK - 1]
        if taps:
            last_chord = frame.timestamp if len(taps) >= 2 and all(
                tap.press_ms == MIN_PRESS_MS and not tap.next_drag for tap in taps) else None
        if last_chord is None or len(flicks) < 2 or taps:
            continue
        overlap = last_chord + MIN_PRESS_MS - frame.timestamp
        if overlap <= 0:
            continue
        # 预留约 8 ms，至少提前 25 ms 起滑，按 MOVE 步长对齐。
        delay = math.ceil((overlap + 8) / flick_step) * flick_step
        target = frame.timestamp + delay
        if delay > -flick_start - 25 or target in frames.frames:
            continue
        duration = flick_end - flick_start - delay
        if any(find_clear_flick(frame.blocks, target, note, MIN_DIST,
                                duration=duration)[0] is None for note in flicks):
            continue
        for note in flicks:
            note.timestamp = target
            note.flick_delay = delay
        frames[target].unallocated[Note.FLICK - 1].extend(flicks)
        flicks.clear()


def _link_opposed_chords(frames):
    """连续双面和弦沿各自黄条轨道移动，另一面的 Tap/Hold 仍独立按下。"""
    previous = []
    for frame in frames:
        drags = [d for d in frame.unallocated[Note.DRAG - 1] if d.side and d.standalone_drag]
        if len(drags) < 2:
            continue
        heads = frame.unallocated[Note.TAP - 1] + frame.unallocated[Note.HOLD - 1]
        # 两面法线相反，抵消分离距离后必须是同一个谱面位置。
        def origin(n, distance):
            return (n.pos[0] + n.side * distance * math.sin(n.angle),
                    n.pos[1] - n.side * distance * math.cos(n.angle))

        paired = [d for d in drags if any(
            h.side and h.side * d.side * math.cos(h.angle - d.angle) < -0.999
            and math.dist(origin(h, MIN_DIST + 4), origin(d, MIN_DIST + 36)) < 1
            for h in heads)]
        if len(paired) == len(previous) and len(paired) >= 2:
            for target in paired:
                ca, sa = math.cos(target.angle), math.sin(target.angle)
                for source in previous:
                    gap = target.timestamp - source.timestamp
                    if (source.next_drag or source.side != target.side
                            or not MIN_PRESS_MS <= gap <= min(260, release_ms - 1)
                            or math.cos(source.angle - target.angle) < 0.999):
                        continue
                    dx, dy = target.pos[0] - source.pos[0], target.pos[1] - source.pos[1]
                    if abs(dx * ca + dy * sa) > 8 or math.hypot(dx, dy) > 480:
                        continue
                    if (_segment_clear(frame.blocks, source.timestamp, source.pos,
                                       target.timestamp, target.pos)
                            and all(_point_clear(frame.blocks, t, *source.pos)
                                    for t in range(source.timestamp, target.timestamp))):
                        source.next_drag = target
                        target.planned = target.pos
                        target.drag_dwell_ms = 17
                        break
        previous = paired


def _link_dense_drags(frames: Frames):
    """同列 Tap → Drag → Tap 时延续第一次按压，避免为黄条重新按下。"""
    taps = [n for f in frames for n in f.unallocated[Note.TAP - 1] if not n.side and n.press_ms == MIN_PRESS_MS]
    left = 0
    for frame in frames:
        t = frame.timestamp
        if not frame.unallocated[Note.DRAG - 1] or not frame.unallocated[Note.TAP - 1]:
            continue
        while left < len(taps) and taps[left].timestamp < t - 200:
            left += 1
        for drag in frame.unallocated[Note.DRAG - 1]:
            if drag.side or not drag.standalone_drag:
                continue
            ca, sa = math.cos(drag.angle), math.sin(drag.angle)

            def aligned(pos):
                return abs((pos[0] - drag.pos[0]) * ca + (pos[1] - drag.pos[1]) * sa) <= 8

            before, after = [], []
            for i in range(left, len(taps)):
                tap = taps[i]
                dt = tap.timestamp - t
                if dt > 200:
                    break
                if aligned(tap.pos):
                    if dt < 0:
                        before.append(tap)
                    elif dt > 0:
                        after.append(tap)
            if not before or not after:
                continue
            source = before[-1]
            if source.next_drag or min(t - source.timestamp, after[0].timestamp - t) < 80:
                continue
            pos = source.planned
            if pos is None:
                pos, _ = find_clear_press(frame.blocks, source.timestamp, source.pos,
                                          source.press_ms, source.line, MIN_DIST,
                                          -math.sin(source.angle), math.cos(source.angle))
            if pos and aligned(pos) and all(_point_clear(frame.blocks, ms, *pos)
                                            for ms in range(source.timestamp, t + 2)):
                source.next_drag = drag


def solve(chart: Chart, stats: Optional[list] = None,
          violations_out: Optional[list] = None, drag_out: Optional[list] = None, *,
          device_size=None, edge_px=0) -> dict[int, list[TouchEvent]]:
    return _solve(chart, PointerAllocator(max_pointers=MAX_POINTERS), stats,
                  violations_out, drag_out, device_size, edge_px)


def _solve(chart, allocator, stats, violations_out, drag_out, device_size, edge_px):
    blocks = chart.block_areas
    if device_size and (blocks.add or blocks.sub):
        blocks = DeviceField(blocks, device_size, edge_px)
    frames = Frames(blocks)

    print('正在统计帧...', end='')
    stdout.flush()
    # 统计frames
    # 同点音符可能来自反面或旋转后的另一条线。用屏幕方向区分，保留谱面顺序。
    starts = []
    directions = {}
    for line in chart.judge_lines:
        for note, side in chain(((n, -1) for n in line.notes_above),
                                ((n, 1) for n in line.notes_below)):
            ms = round(line.seconds(note.time) * 1000)
            alpha = -math.radians(line.angle(note.time))
            pos = line.pos_of(note)
            key = (ms, round(pos[0], 1), round(pos[1], 1))
            direction = (round(-side * math.sin(alpha), 6), round(side * math.cos(alpha), 6))
            directions.setdefault(key, set()).add(direction)
            starts.append((line, note, side, ms, alpha, pos, key, direction))

    seen = set()
    for note_id, (line, note, side, ms, alpha, pos, key, direction) in enumerate(starts, 1):
        identity = (key, note.typ, direction)
        if identity in seen:
            continue
        seen.add(identity)
        if len(directions[key]) == 1:
            side = 0
        # 判定线两端点，用于触点垂直距离约束
        ends = judge_line_ends(line.pos(note.time), line.angle(note.time))
        if note.typ == Note.HOLD:
            hold_ms = math.ceil(line.seconds(note.hold) * 1000)
            # 毫秒取整可能把长按起点放到噪域解除前一帧。仅在下一毫秒
            # 原位解封且存在合法起按点时推迟起点，保留原定尾端。
            if (hold_ms > 1 and ms < line.seconds(note.time) * 1000
                    and not _point_clear(blocks, ms, *pos)
                    and _point_clear(blocks, ms + 1, *pos)):
                t = line.time((ms + 1) / 1000)
                shifted = line.pos_of(note, t)
                angle = -math.radians(line.angle(t))
                shifted_ends = judge_line_ends(line.pos(t), line.angle(t))
                candidate, _ = find_clear_press(blocks, ms + 1, shifted, 0, shifted_ends,
                                                MIN_DIST, -math.sin(angle), math.cos(angle))
                if candidate is not None:
                    ms += 1
                    hold_ms -= 1
                    pos, alpha, ends = shifted, angle, shifted_ends
            allocator.add_hold(frames, ms, line, note, pos, alpha, ends, note_id, side, hold_ms)
        elif note.typ == Note.FLICK:
            frames[ms + flick_start].add(Note.FLICK, pos, alpha, ends, note_id, side)
        else:
            frames[ms].add(note.typ, pos, alpha, ends, note_id, side)
            if note.typ == Note.DRAG:
                drag = frames[ms].unallocated[Note.DRAG - 1][-1]
                drag.standalone_drag = True
                drag.drag_line = line
    print(f'统计完毕，当前谱面共计{len(frames)}帧')

    if chart.block_areas.add or chart.block_areas.sub:
        # 在分配指针之前调整独立 TAP，保持事件按时间排序。长按起点不移动。
        for frame in list(frames):
            for tap in list(frame.unallocated[0]):
                if tap.press_ms != MIN_PRESS_MS:
                    continue
                for delta in (0, 8, -8, 16, -16, 24, -24, 32, -32):
                    ms = frame.timestamp + delta
                    if ms < 0:
                        continue
                    tap.planned, _ = find_clear_press(
                        frame.blocks, ms, tap.pos, MIN_PRESS_MS, tap.line, MIN_DIST,
                        -math.sin(tap.angle), math.cos(tap.angle))
                    if tap.planned:
                        if delta:
                            frame.unallocated[0].remove(tap)
                            tap.timestamp = ms
                            frames[ms].unallocated[0].append(tap)
                        break

    _link_dense_drags(frames)
    _link_opposed_chords(frames)
    _separate_flick_chords(frames)
    for line, note, _, ms, *_ in sorted(starts, key=lambda item: item[3]):
        if note.typ in (Note.TAP, Note.HOLD) and hasattr(line, 'time'):
            allocator.tap_times.append(ms)
            allocator.tap_targets.append((line, note))

    print('正在规划触控事件...', end='')
    stdout.flush()

    for frame in frames:
        allocator.allocate(frame)

    print('规划完毕.')
    if stats is not None:
        stats.extend(allocator.skipped)
    events = allocator.done()
    _rotate_pointer_ids(events, len(allocator.pointers) - allocator.created_count)
    if drag_out is not None:
        drag_out.extend(allocator.drag_failures)
    violations = validate_pointer_paths(chart.block_areas, events)
    if violations_out is not None:
        violations_out.extend(violations)
    return events
