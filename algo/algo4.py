"""Algo4: each Hold owns one pointer from its head to its tail."""
import math
from dataclasses import dataclass

from algo import algo3 as base
from algo.algo_base import TouchAction, TouchEvent
from block_area import MIN_DIST
from note import Note
from utils import recalc_pos


@dataclass
class Hold:
    head: base.SimpleNote
    line: object
    source: Note
    end: int
    offset: float = 0.0

    def follow(self, ms):
        t = self.line.time(ms / 1000)
        angle = -math.radians(self.line.angle(t))
        x, y = self.line.pos_of(self.source, t)
        sa, ca = math.sin(angle), math.cos(angle)
        offset = self.head.side * (MIN_DIST + 4)
        self.head.pos = recalc_pos((x - offset * sa, y + offset * ca), sa, ca)
        self.head.angle = angle


class PointerAllocator(base.PointerAllocator):
    def __init__(self, max_pointers=base.MAX_POINTERS):
        super().__init__(max_pointers=max_pointers)
        self.holds = {}
        self.active = {}

    def add_hold(self, frames, ms, line, note, pos, alpha, ends, note_id, side, hold_ms):
        frame = frames[ms]
        frame.add(Note.HOLD, pos, alpha, ends, note_id, side)
        head = frame.unallocated[Note.HOLD - 1][-1]
        end = ms + max(1, hold_ms)
        self.holds[note_id] = Hold(head, line, note, end)
        # Only schedule clock ticks. No synthetic Tap or Drag notes.
        for tick in range(ms + base.drag_step, end, base.drag_step):
            frames[tick]
        frames[end]

    def _press_heads(self, frame):
        covered = set()
        for head in frame.unallocated[Note.HOLD - 1]:
            hold = self.holds[head.note_id]
            blocks = frame.blocks
            head.edge_hold = (isinstance(blocks, base.DeviceField) and
                              min(head.pos[1] * blocks.scale,
                                  blocks.height - head.pos[1] * blocks.scale) < blocks.edge)
            pos, reason = base.find_clear_press(
                blocks, self.now, head.pos, 0, head.line, MIN_DIST,
                -math.sin(head.angle), math.cos(head.angle))
            if pos is None:
                self._skip(head, reason or base.PlacementFailure.NO_VALID_POSITION)
                continue
            pointer = self.alloc(head)
            if pointer is None:
                self._skip(head, base.AllocFailure.POINTER_LIMIT_EXCEEDED)
                continue
            hold.offset = ((pos[1] - head.pos[1]) * math.cos(head.angle)
                           - (pos[0] - head.pos[0]) * math.sin(head.angle))
            self._down(pointer, head, pos)
            # Both match() and alloc() exclude a pointer with negative age.
            pointer.age = self.now - hold.end
            self.active[pointer.id] = (pointer, hold)
            if not head.side:
                covered.add((head.pos, head.angle))
        return covered | super()._press_heads(frame)

    def allocate(self, frame):
        ms = frame.timestamp
        self.now = ms
        for pid, (pointer, hold) in list(self.active.items()):
            last = self.last_pos[pid]
            if ms == hold.end:
                self._insert(ms, TouchEvent(last[1:], TouchAction.UP, pid))
                pointer.note = None
                del self.active[pid]
            elif (ms - hold.head.timestamp) % base.drag_step == 0:
                hold.follow(ms)
                # Carry the initial normal offset with the moving judge line.
                head = hold.head
                pos = (head.pos[0] - hold.offset * math.sin(head.angle),
                       head.pos[1] + hold.offset * math.cos(head.angle))
                if head.edge_hold or not base._point_clear(frame.blocks, ms, *pos):
                    pos = self._drag_pos(head, frame.blocks, last)
                if pos is not None and math.dist(pos, last[1:]) >= 0.5:
                    self._insert(ms, TouchEvent(pos, TouchAction.MOVE, pid))
                    self.last_pos[pid] = (ms, *pos)
                    pointer.sent_at = ms
        super().allocate(frame)


def solve(chart, stats=None, violations_out=None, drag_out=None, *, device_size=None, edge_px=0):
    return base._solve(chart, PointerAllocator(), stats, violations_out, drag_out,
                       device_size, edge_px)
