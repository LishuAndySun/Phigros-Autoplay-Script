import unittest
from types import SimpleNamespace
from unittest.mock import patch

from algo import algo4
from algo.algo_base import TouchAction as A
from block_area import BlockAreas
from note import Note


def plan(*notes, below=(), position=lambda t: (640, 360)):
    line = SimpleNamespace(notes_above=notes, notes_below=below,
                           seconds=lambda t: t / 1000, time=lambda s: s * 1000,
                           pos=position, angle=lambda t: 0,
                           pos_of=lambda n, t=None: position(n.time if t is None else t))
    chart = SimpleNamespace(judge_lines=[line], block_areas=BlockAreas([]))
    return algo4.solve(chart)


def hold(t=1000, duration=100):
    return Note(Note.HOLD, t, 0, duration, 1, 0)


class NativeHoldTests(unittest.TestCase):
    def test_stationary_no_tap_or_drag(self):
        with patch.object(algo4.PointerAllocator, '_tap', side_effect=AssertionError), \
             patch.object(algo4.PointerAllocator, '_drag_pos', side_effect=AssertionError):
            events = plan(hold())
        self.assertEqual(sorted(events), [1000, 1100])
        self.assertEqual(events[1000][0].action, A.DOWN)
        self.assertEqual(events[1100][0].action, A.UP)
        self.assertEqual(events[1000][0].pointer, events[1100][0].pointer)

    def test_exclusive_during_crossing(self):
        events = plan(hold(), Note(Note.DRAG, 1040, 0, 0, 1, 0),
                      Note(Note.TAP, 1060, 0, 0, 1, 0))
        pid = events[1000][0].pointer
        self.assertEqual([(t, e.action) for t in sorted(events) for e in events[t]
                          if e.pointer == pid], [(1000, A.DOWN), (1100, A.UP)])
        for t in (1040, 1060):
            self.assertTrue(any(e.action == A.DOWN and e.pointer != pid for e in events[t]))

    def test_tracks_both_axes_with_one_pointer(self):
        events = plan(hold(), position=lambda t: (640 + t - 1000, 360 + t - 1000))
        head = events[1000][0]
        self.assertEqual({e.pointer for batch in events.values() for e in batch}, {head.pointer})
        self.assertEqual(events[1040][0].action, A.MOVE)
        self.assertEqual(events[1040][0].pos, (head.pos[0] + 40, head.pos[1] + 40))

    def test_opposite_sides_and_exact_tail(self):
        events = plan(hold(duration=31), below=[hold(duration=31)])
        self.assertEqual(sorted(events), [1000, 1031])
        self.assertEqual(len({e.pointer for e in events[1000]}), 2)
        self.assertEqual({e.pos[1] < 360 for e in events[1000]}, {True, False})
        self.assertEqual([e.action for e in events[1031]], [A.UP, A.UP])
