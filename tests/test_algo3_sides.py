import unittest
from types import SimpleNamespace

from algo import algo3
from algo.algo_base import TouchAction
from block_area import BlockAreas
from note import Note


def line(above, below, angle=0):
    def notes(types):
        return [Note(kind, 1000, 0, 80 if kind == Note.HOLD else 0, 1, 0) for kind in types]

    return SimpleNamespace(notes_above=notes(above), notes_below=notes(below),
                           angle=lambda t: angle, seconds=lambda t: t / 1000,
                           time=lambda s: s * 1000, pos=lambda t: (640, 360),
                           pos_of=lambda n, t=None: (640, 360))


def plan(*lines):
    return algo3.solve(SimpleNamespace(judge_lines=lines, block_areas=BlockAreas([])))


class TwoSidedTests(unittest.TestCase):
    def test_pairs(self):
        for kind in (Note.TAP, Note.DRAG, Note.HOLD, Note.FLICK):
            with self.subTest(kind=kind):
                events = plan(line([kind], [kind]))
                downs = [e for batch in events.values() for e in batch if e.action == TouchAction.DOWN]
                self.assertEqual(len(downs), 2)
                self.assertEqual(len({e.pointer for e in downs}), 2)
                self.assertLess(downs[0].pos[1], 360)
                self.assertGreater(downs[1].pos[1], 360)
                for batch in events.values():
                    for e in batch:
                        if e.action == TouchAction.MOVE:
                            self.assertEqual(e.pos[1] < 360, e.pointer == downs[0].pointer)

    def test_opposed_lines_and_same_side_duplicate(self):
        batch = plan(line([1, 1], [], 90), line([1], [], -90))[1000]
        self.assertEqual(len(batch), 2)
        self.assertLess(min(e.pos[0] for e in batch), 640)
        self.assertGreater(max(e.pos[0] for e in batch), 640)

    def test_drag_and_two_taps(self):
        batch = plan(line([2], [], 180), line([1], [1]))[1000]
        self.assertEqual(len({e.pos for e in batch}), 3)
