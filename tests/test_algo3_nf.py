import json
import unittest
from pathlib import Path
from math import radians

from algo import algo3 as a
from algo.touch_mapping import map_events_to_device, device_nf_hits
from chart import Chart


class NoiseRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / 'Assets/Tracks/DesultorySignals.technoplanet.0/Chart_AT.json'
        if not path.exists():
            raise unittest.SkipTest('需要 DS AT 原谱')
        cls.blocks = Chart.from_dict(json.loads(path.read_bytes())).block_areas
        cls.field = a.DeviceField(cls.blocks, (2400, 1080), 85)

    def test_tap_survives_device_rounding_and_edges(self):
        pos = (766, 574.875)
        line = a.judge_line_ends(pos, 0)
        p, reason = a.find_clear_press(self.field, 74554, pos, 40, line, 80)
        self.assertIsNone(reason)
        self.assertLess(abs(p[0]-766), 100)
        for ms in range(74554, 74595):
            self.assertFalse(self.field.blocked(*p, ms/1000, 30))

    def test_guard_uses_live_angle(self):
        al = a.PointerAllocator()
        al.tags[1000, 84208] = (1, radians(135))
        al.events = {84208: [a.TouchEvent((347,523), a.TouchAction.DOWN, 1000)],
                     85544: [a.TouchEvent((347,523), a.TouchAction.MOVE, 1000)],
                     85552: [a.TouchEvent((616,615), a.TouchAction.UP, 1000)]}
        al.live_notes[1000,85545] = a.SimpleNote(2,85545,(347,523),radians(109.435))
        class Switch:
            def blocked(self, x, y, t, margin):
                return t >= 85.545 and not 615 < x < 663
        al._guard_static(Switch())
        self.assertIn(85545, al.events)
        self.assertEqual(al.guard_failures, 0)

    def test_rising_holds_rejoin_line_after_bottom_edge(self):
        path = Path(__file__).resolve().parents[1] / 'Assets/Tracks/DesultorySignals.technoplanet.0/Chart_AT.json'
        chart = Chart.from_dict(json.loads(path.read_bytes()))
        for line in chart.judge_lines:
            for notes in (line.notes_above, line.notes_below):
                notes[:] = [n for n in notes if n.typ == a.Note.HOLD and
                            round(line.seconds(n.time)*1000) == 4752]
        events = a.solve(chart, device_size=(2400, 1080), edge_px=85)
        for ms, expected in ((6000, 995/1.5), (7000, 635), (10000, 519)):
            points = sorted(e.pos for e in events[ms])
            self.assertEqual(len(points), 2)
            for (x, y), target in zip(points, (435.2, 844.8)):
                self.assertAlmostEqual(x, target, delta=1)
                self.assertAlmostEqual(y, expected, delta=1)
                self.assertFalse(self.field.blocked(x, y, ms/1000, 30))

    def test_two_holds_switch_to_widening_center(self):
        for x in (145, 1135):
            self.assertFalse(self.field.blocked(x, 393, 86.8, 30))
            self.assertTrue(self.field.blocked(x, 393, 87.4, 30))
        self.assertTrue(self.field.blocked(640, 393, 86.0, 30))
        for ms in range(87400, 88515):
            for x in (540, 736):
                self.assertFalse(self.field.blocked(x, 393, ms / 1000, 30))

    def test_no_blackout_after_center_handoff(self):
        for mirror in (False, True):
            events = {88288: [a.TouchEvent((480,392), a.TouchAction.DOWN, 1)],
                      88515: [a.TouchEvent((480,392), a.TouchAction.UP, 1)]}
            mapped, info = map_events_to_device(events, (2400,1080), mirror)
            self.assertEqual(device_nf_hits(mapped, info, self.blocks), [])

    def test_double_flick_finishes_before_center_closes(self):
        allocator = a.PointerAllocator()
        frame = a.Frame(125891, self.field)
        line = a.judge_line_ends((640, 576), 0)
        for note_id, x in ((896, 527.636), (897, 751.948)):
            frame.add(a.Note.FLICK, (x, 576), 0, line, note_id)
        allocator.allocate(frame)
        events = allocator.done()
        self.assertFalse(allocator.skipped)
        fingers = {e.pointer for e in events[125891] if e.action == a.TouchAction.DOWN}
        self.assertEqual(len(fingers), 2)
        for pid in fingers:
            path = [(t, e) for t in sorted(events) for e in events[t] if e.pointer == pid]
            self.assertEqual(path[-1][1].action, a.TouchAction.UP)
            self.assertLess(path[-1][0], 125941)
            self.assertGreaterEqual(path[-1][0] - path[0][0], a.MIN_PRESS_MS)
            self.assertAlmostEqual(abs(path[-2][1].pos[1] - path[0][1].pos[1]), 100)
        self.assertFalse(a.validate_pointer_paths(self.blocks, events))

    def test_sub_five_ms_bar(self):
        class Bar:
            def blocked(self, x, y, t, margin):
                return 137.977 <= t < 137.978
        p, _ = a.find_clear_press(Bar(), 137970, (208,101.33), 40,
                                  nx_dir=1, ny_dir=0, max_relocation=0)
        self.assertIsNone(p)
