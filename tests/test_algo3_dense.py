import unittest
from types import SimpleNamespace

from algo import algo3
from algo.algo_base import TouchAction
from block_area import BlockAreas
from note import Note


class DenseDragTests(unittest.TestCase):
    def test_hold_keeps_pointer_when_drag_is_closer(self):
        frames = algo3.Frames(BlockAreas([]))
        frames[1000].add(Note.TAP, (400, 360), 0, note_id=1)
        frames[1000].unallocated[0][-1].press_ms = 0
        frames[1001].add(Note.DRAG, (400, 360), 0, note_id=2)
        frames[1001].add(Note.DRAG, (420, 360), 0, note_id=1, continuation=True)
        alloc = algo3.PointerAllocator()
        alloc.allocate(frames[1000])
        original = alloc.events[1000][0].pointer
        alloc.allocate(frames[1001])
        self.assertEqual(alloc.live_notes[original, 1001].note_id, 1)

    def test_paired_drag_tails_move_without_new_down(self):
        frames = algo3.Frames(BlockAreas([]))
        for x, line in [(400, object()), (900, object())]:
            for t, offset in [(1000, 0), (1046, -130)]:
                frames[t].add(Note.DRAG, (x + offset, 360), 0)
                drag = frames[t].unallocated[Note.DRAG - 1][-1]
                drag.standalone_drag = True
                drag.drag_line = line
        alloc = algo3.PointerAllocator()
        for frame in frames:
            alloc.allocate(frame)
        events = alloc.done()
        self.assertEqual([e.action for e in events[1046]], [TouchAction.MOVE] * 2)
        self.assertEqual({e.pointer for e in events[1000]}, {e.pointer for e in events[1046]})

    def test_fast_single_drag_chain_before_tap(self):
        frames = algo3.Frames(BlockAreas([]))
        line = object()
        for t, x in [(1000, 472), (1019, 346), (1037, 220)]:
            frames[t].add(Note.DRAG, (x, 576), 0)
            drag = frames[t].unallocated[Note.DRAG - 1][-1]
            drag.standalone_drag = True
            drag.drag_line = line
        frames[1279].add(Note.TAP, (142, 576), 0)
        alloc = algo3.PointerAllocator()
        for frame in frames:
            alloc.allocate(frame)
        events = alloc.done()
        for t in (1019, 1037):
            self.assertEqual([(e.action, e.pointer) for e in events[t]],
                             [(TouchAction.MOVE, events[1000][0].pointer)])
        self.assertTrue(any(e.action == TouchAction.UP for e in events[1054]))
        self.assertTrue(any(e.action == TouchAction.DOWN for e in events[1279]))

    def test_drag_down_avoids_crossing_future_tap(self):
        import math
        alloc = algo3.PointerAllocator()
        alloc.now = 1000
        line = SimpleNamespace(time=lambda t: t, angle=lambda t: 0,
                               pos_of=lambda n, t: (400, 300))
        alloc.tap_times = [1242]
        alloc.tap_targets = [(line, SimpleNamespace(typ=Note.TAP))]
        drag = algo3.SimpleNote(Note.DRAG, 1000, (480, 360), math.pi / 2)
        drag.standalone_drag = True
        pos = alloc._avoid_early_tap(drag, drag.pos, BlockAreas([]))
        self.assertGreater(pos[0] - 400, 144)
        self.assertAlmostEqual(pos[1], 360)
        alloc.tap_times = [1297]
        self.assertEqual(alloc._avoid_early_tap(drag, drag.pos, BlockAreas([])), drag.pos)

    def test_drag_avoids_vertical_hold_head_148ms_later(self):
        import math
        def line(kind, t, pos, angle):
            return SimpleNamespace(
                notes_above=[Note(kind, t, 0, 150 if kind == Note.HOLD else 0, 1, 0)],
                notes_below=[], angle=lambda _: angle, seconds=lambda v: v / 1000,
                time=lambda v: v * 1000, pos=lambda _: pos, pos_of=lambda *_: pos)

        chart = SimpleNamespace(block_areas=BlockAreas([]), judge_lines=[
            line(Note.DRAG, 1000, (704, 569), -23),
            line(Note.HOLD, 1148, (125, 568), -90)])
        events = algo3.solve(chart)
        x, y = events[1000][0].pos
        self.assertGreater(abs(y - 568), 144)
        angle = math.radians(23)
        self.assertAlmostEqual((x-704)*math.cos(angle) + (y-569)*math.sin(angle), 0)
        self.assertTrue(any(e.action == TouchAction.DOWN for e in events[1148]))

    def test_two_sided_drag_clears_overlapping_tap_and_hold(self):
        import math
        alloc = algo3.PointerAllocator()
        alloc.now = 1000
        line = SimpleNamespace(time=lambda t: t, angle=lambda t: 0,
                               pos_of=lambda n, t: (n.x, 576))
        for side in (-1, 1):
            alloc.tap_times = [1156, 1156]
            alloc.tap_targets = [(line, SimpleNamespace(typ=Note.TAP, x=640)),
                                 (line, SimpleNamespace(typ=Note.HOLD, x=640 + side * 210))]
            drag = algo3.SimpleNote(Note.DRAG, 1000, (640 + side * 116, 353), -math.pi / 2)
            drag.side = side
            drag.standalone_drag = True
            x, y = alloc._avoid_early_tap(drag, drag.pos, BlockAreas([]))
            self.assertGreater(side * (x - 640), 210 + 144)
            self.assertAlmostEqual(y, 353)

    def test_parallel_drag_uses_previous_line_before_tap(self):
        frames = algo3.Frames(BlockAreas([]))
        for t, x in [(1094, 1033), (1188, 788)]:
            frames[t].add(Note.DRAG, (x, 570), 0)
            drag = frames[t].unallocated[Note.DRAG - 1][-1]
            drag.standalone_drag = True
            drag.drag_line = object()
        alloc = self.with_future_tap(1375, 727)
        for frame in frames:
            alloc.allocate(frame)
        events = alloc.done()
        self.assertEqual([(e.action, e.pointer) for e in events[1188]],
                         [(TouchAction.MOVE, events[1094][0].pointer)])

    @staticmethod
    def with_future_tap(ms, x):
        alloc = algo3.PointerAllocator()
        line = SimpleNamespace(time=lambda t: t, angle=lambda t: 0,
                               pos_of=lambda n, t: (x, 576))
        alloc.tap_times = [ms]
        alloc.tap_targets = [(line, SimpleNamespace(typ=Note.TAP))]
        return alloc

    def test_only_same_side_hold_covers_risky_stacked_drag(self):
        for side, count in [(0, 1), (1, 2)]:
            frames = algo3.Frames(BlockAreas([]))
            frame = frames[1000]
            frame.add(Note.TAP, (523, 400), 0, note_id=1, side=-side)
            frame.unallocated[0][-1].press_ms = 0
            frame.add(Note.DRAG, (523, 400), 0, note_id=2, side=side)
            frame.unallocated[Note.DRAG - 1][-1].standalone_drag = True
            alloc = self.with_future_tap(1187, 635)
            alloc.allocate(frame)
            self.assertEqual(len(alloc.events[1000]), count)

    def test_risky_drag_reuses_finished_tap_before_hold(self):
        frames = algo3.Frames(BlockAreas([]))
        frames[1000].add(Note.TAP, (470, 360), 0)
        frames[1094].add(Note.DRAG, (880, 360), 0)
        drag = frames[1094].unallocated[Note.DRAG - 1][-1]
        drag.standalone_drag = True
        drag.drag_line = object()
        alloc = self.with_future_tap(1177, 880)
        alloc.tap_targets[0][1].typ = Note.HOLD
        for frame in frames:
            alloc.allocate(frame)
        events = alloc.done()
        self.assertEqual([(e.action, e.pointer, e.pos) for e in events[1094]],
                         [(TouchAction.MOVE, events[1000][0].pointer, (880, 360))])

    def test_parallel_drag_without_pointer_stays_inside_bar(self):
        alloc = self.with_future_tap(1166, 492)
        alloc.now = 1000
        drag = algo3.SimpleNote(Note.DRAG, 1000, (591, 576), 0)
        drag.standalone_drag = True
        x, y = alloc._avoid_early_tap(drag, drag.pos, BlockAreas([]))
        self.assertGreater(x - 492, 144)
        self.assertLessEqual(x - 591, 64)
        self.assertEqual(y, 576)

    def plan(self, gap=149):
        line = SimpleNamespace(
            notes_above=[Note(kind, t, x, 0, 1, 0) for kind, t, x in
                         [(1, 1000, 0), (1, 1050, -4), (1, 1148, 4), (2, 1148, 0), (1, 1148 + gap, 0)]],
            notes_below=[], angle=lambda t: 0, seconds=lambda t: t / 1000,
            pos=lambda t: (640, 360), pos_of=lambda n: (640 + 72 * n.x, 360))
        return algo3.solve(SimpleNamespace(judge_lines=[line], block_areas=BlockAreas([])))

    def test_continue_previous_tap(self):
        events = self.plan()
        first = events[1000][0].pointer
        self.assertEqual([(e.action, e.pointer == first) for e in events[1148]],
                         [(TouchAction.DOWN, False), (TouchAction.MOVE, True)])
        self.assertTrue(any(e.action == TouchAction.UP and e.pointer == first
                            for t in events if 1148 < t < 1297 for e in events[t]))
        self.assertEqual(events[1297][0].action, TouchAction.DOWN)

    def test_distant_tap_keeps_original_plan(self):
        self.assertEqual(sum(e.action == TouchAction.DOWN for e in self.plan(301)[1148]), 2)


class ChordTests(unittest.TestCase):
    def test_double_tap_to_triple_flick(self):
        frames = algo3.Frames(BlockAreas([]))
        for x in (480, 800):
            frames[1000].add(Note.TAP, (x, 360), 0)
        for x in (320, 640, 960):
            frames[1029].add(Note.FLICK, (x, 360), 0)
        algo3._separate_flick_chords(frames)
        alloc = algo3.PointerAllocator()
        for frame in frames:
            alloc.allocate(frame)
        events = alloc.done()
        self.assertEqual([e.action for e in events[1040]], [TouchAction.UP] * 2)
        self.assertEqual([e.action for e in events[1049]], [TouchAction.DOWN] * 3)
        self.assertEqual([e.action for e in events[1129]], [TouchAction.MOVE] * 3)

    def test_batch_preserves_single_touch_wire_format(self):
        from control import DeviceController
        from unittest.mock import Mock
        ctl = object.__new__(DeviceController)
        ctl.control_socket = Mock()
        ctl.device_size = (2400, 1080)
        events = [algo3.TouchEvent((x, 984), TouchAction.DOWN, i)
                  for i, x in enumerate((758, 1200, 1651), 1000)]
        for e in events:
            ctl.touch(*e.pos, e.action.value, pointer_id=e.pointer)
        send = ctl.control_socket.sendall
        expected = b''.join(call.args[0] for call in send.call_args_list)
        send.reset_mock()
        ctl.touch_batch(events)
        send.assert_called_once_with(expected)
