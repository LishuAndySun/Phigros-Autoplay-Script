import unittest
from types import SimpleNamespace
from unittest.mock import patch

from algo import algo1
from algo.algo_base import TouchAction
from block_area import BlockAreas, PlacementFailure
from note import Note


class Algo1PlacementTests(unittest.TestCase):
    def setUp(self):
        self.blocks = BlockAreas([])
        self.line = SimpleNamespace(
            notes_above=[], notes_below=[], seconds=lambda t: t / 1000,
            time=lambda t: t * 1000, angle=lambda t: 0, pos=lambda t: (640, 360),
            pos_of=lambda n, t: (640, 360))
        self.chart = SimpleNamespace(block_areas=self.blocks, judge_lines=[self.line])

    def test_relocates_blocked_tap(self):
        self.line.notes_above = [Note(Note.TAP, 1000, 0, 0, 1, 0)]
        with patch.object(self.blocks, 'blocked', side_effect=lambda x, y, t, m: y == 360):
            event = algo1.solve(self.chart)[1000][0]
        self.assertEqual(event.action, TouchAction.DOWN)
        self.assertNotEqual(event.pos[1], 360)

    def test_failed_hold_sample_does_not_leave_partial_gesture(self):
        self.line.notes_above = [Note(Note.HOLD, 1000, 0, 80, 1, 0),
                                 Note(Note.TAP, 1200, 0, 0, 1, 0)]
        def search(pos, t, nx, ny):
            return (None, PlacementFailure.NO_VALID_POSITION) if t == 1.04 else (pos, None)

        with patch.object(self.blocks, 'search_point', side_effect=search):
            events = algo1.solve(self.chart)
        self.assertEqual(min(events), 1200)
        self.assertEqual(events[1200][0].action, TouchAction.DOWN)
