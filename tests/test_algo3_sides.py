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


class OpposedChordsTests(unittest.TestCase):
    def test_repeated_columns_keep_three_separate_drag_pointers(self):
        from algo import algo4

        lines = []
        for t, x in [(1000, 256), (1234, 640), (1469, 1024)]:
            for angle, kinds in [(90, [2, 2, 2]), (-90, [3, 1, 3])]:
                column = line(kinds, [], angle)
                for n, y in zip(column.notes_above, (150, 360, 570)):
                    n.time = t
                    n.x = y
                    n.hold = 900 if n.typ == Note.HOLD else 0
                column.pos = lambda t, x=x: (x, 360)
                column.pos_of = lambda n, t=None, x=x: (x, n.x)
                lines.append(column)
        chart = SimpleNamespace(judge_lines=lines, block_areas=BlockAreas([]))
        for planner in (algo3, algo4):
            events = planner.solve(chart)
            ids = {e.pointer for e in events[1000] if e.pos[0] < 256}
            self.assertEqual(len(ids), 3)
            for t, x in [(1234, 640), (1469, 1024)]:
                downs = [e for e in events[t] if e.action == TouchAction.DOWN]
                self.assertEqual(len(downs), 3)
                self.assertTrue(all(e.pos[0] > x for e in downs))
                self.assertEqual({e.pointer for e in events[t]
                                  if e.action == TouchAction.MOVE and e.pos[0] == x - 116}, ids)
