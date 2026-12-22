import unittest
from types import SimpleNamespace
from unittest.mock import patch

from algo import algo3, algo4
from algo.algo_base import TouchAction
from block_area import BlockAreas
from note import Note


class HoldBoundaryTests(unittest.TestCase):
    def test_fractional_noise_end_preserves_hold_tail(self):
        # Message AT: the block expires between the rounded onset and the next ms.
        line = SimpleNamespace(
            notes_above=[Note(Note.HOLD, 115636.364, 0, 681.818, 1, 0)], notes_below=[],
            seconds=lambda t: t / 1000, time=lambda s: s * 1000,
            pos=lambda t: (1088, 612), pos_of=lambda n, t=None: (1088, 612),
            angle=lambda t: 0)
        chart = SimpleNamespace(judge_lines=[line], block_areas=BlockAreas([]))
        for planner in (algo3, algo4):
            for cutoff, onset in [(115.63637, 115637), (115.636, 115636)]:
                with self.subTest(planner=planner.__name__, cutoff=cutoff), patch.object(
                        chart.block_areas, 'blocked', lambda x, y, t, margin: t < cutoff):
                    skipped = []
                    events = planner.solve(chart, stats=skipped)
                    self.assertFalse(skipped)
                    edges = [(t, e.action, e.pointer) for t in sorted(events) for e in events[t]
                             if e.action != TouchAction.MOVE]
                    end = 116318 if planner is algo4 else 116319
                    self.assertEqual(edges, [(onset, TouchAction.DOWN, edges[0][2]),
                                             (end, TouchAction.UP, edges[0][2])])
