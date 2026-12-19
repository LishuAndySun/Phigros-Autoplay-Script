import json
import math
import unittest
from pathlib import Path

from chart import Chart
from convert_rpe150_to_org import convert
from convert_rpe_to_org import ConversionError

BPM_LIST = [{'bpm': 120.0, 'startTime': [0, 0, 1]}]


def note(kind, start, end, above=1, x=0.0, speed=1.0, fake=False, **extra):
    return dict(type=kind, startTime=start, endTime=end, above=above, positionX=x,
                speed=speed, isFake=1 if fake else 0, **extra)


def layer(**channels):
    return {'moveXEvents': channels.get('moveXEvents', []),
            'moveYEvents': channels.get('moveYEvents', []),
            'rotateEvents': channels.get('rotateEvents', []),
            'alphaEvents': channels.get('alphaEvents', []),
            'speedEvents': channels.get('speedEvents', [])}


def line(notes=(), father=-1, layers=None, **extra):
    return dict(father=father, notes=list(notes), eventLayers=layers or [layer()], **extra)


def chart(lines, version=150, bpm_list=None, time_tags=None, **meta):
    return {'META': dict(RPEVersion=version, offset=0, **meta),
            'BPMList': bpm_list or BPM_LIST,
            'timeTags': time_tags or [],
            'judgeLineList': list(lines)}


def event(start, end, first, last, **extra):
    return dict(startTime=start, endTime=end, start=first, end=last, **extra)


class Rpe150VersionTests(unittest.TestCase):
    def test_version_150_is_accepted(self):
        org, _ = convert(chart([line()]))
        self.assertEqual(org['formatVersion'], 3)

    def test_other_versions_are_rejected(self):
        for version in (159, 160, None):
            with self.assertRaises(ConversionError):
                convert(chart([line()], version=version))


class Rpe150NoteTests(unittest.TestCase):
    def test_fake_notes_are_dropped_and_counted(self):
        notes = [note(1, [0, 0, 1], [0, 1, 1]),
                 note(1, [1, 0, 1], [1, 1, 1], fake=True)]
        org, notices = convert(chart([line(notes)]))
        self.assertEqual(org['numOfNotes'], 1)
        self.assertEqual(len(org['judgeLineList'][0]['notesAbove']), 1)
        self.assertIn('fake_notes_dropped: 1', notices)

    def test_above_zero_is_treated_as_below(self):
        notes = [note(1, [0, 0, 1], [0, 1, 1], above=0)]
        org, notices = convert(chart([line(notes)]))
        entry = org['judgeLineList'][0]
        self.assertEqual((len(entry['notesAbove']), len(entry['notesBelow'])), (0, 1))
        self.assertIn('side_zero_notes_treated_below: 1', notices)

    def test_above_two_stays_below(self):
        org, _ = convert(chart([line([note(1, [0, 0, 1], [0, 1, 1], above=2)])]))
        self.assertEqual(len(org['judgeLineList'][0]['notesBelow']), 1)

    def test_yoffset_is_flattened_by_default(self):
        notes = [note(1, [0, 0, 1], [0, 1, 1], yOffset=40)]
        org, notices = convert(chart([line(notes)]))
        self.assertEqual(org['numOfNotes'], 1)
        self.assertIn('yoffset_notes_flattened: 1', notices)

    def test_yoffset_can_be_dropped(self):
        notes = [note(1, [0, 0, 1], [0, 1, 1], yOffset=40), note(1, [1, 0, 1], [1, 1, 1])]
        org, notices = convert(chart([line(notes)]), drop_yoffset=True)
        self.assertEqual(org['numOfNotes'], 1)
        self.assertIn('yoffset_notes_dropped: 1', notices)

    def test_note_types_map_to_org(self):
        notes = [note(1, [0, 0, 1], [0, 1, 1]), note(2, [1, 0, 1], [1, 1, 1]),
                 note(3, [2, 0, 1], [3, 0, 1]), note(4, [4, 0, 1], [4, 1, 1])]
        org, _ = convert(chart([line(notes)]))
        converted = Chart.from_dict(org)
        self.assertEqual({n.typ for n in converted.judge_lines[0].notes}, {1, 2, 3, 4})


class Rpe150SpeedTests(unittest.TestCase):
    def test_position_is_rescaled_to_org_units(self):
        org, _ = convert(chart([line([note(1, [0, 0, 1], [0, 1, 1], x=607.5)])]))
        converted = Chart.from_dict(org)
        self.assertAlmostEqual(converted.judge_lines[0].notes[0].x, 607.5 / 75.9375)

    def test_speed_ramp_is_staircased_and_monotonic(self):
        ramp = event([0, 0, 1], [4, 0, 1], 1.0, 5.0)
        org, notices = convert(chart([line(layers=[layer(speedEvents=[ramp])])]))
        speeds = org['judgeLineList'][0]['speedEvents']
        self.assertGreater(len(speeds), 1)
        self.assertIn('speed_ramps_staircased: 1', notices)
        floors = [entry['floorPosition'] for entry in speeds]
        self.assertEqual(floors, sorted(floors))
        self.assertEqual(len(floors), len(set(floors)))

    def test_note_floor_matches_judge_line_floor(self):
        ramp = event([0, 0, 1], [8, 0, 1], 2.0, 6.0)
        notes = [note(1, [index, 0, 2], [index, 0, 2])
                 for index in range(0, 17)]
        org, _ = convert(chart([line(notes, layers=[layer(speedEvents=[ramp])])]))
        converted = Chart.from_dict(org)
        judge_line = converted.judge_lines[0]
        self.assertGreater(len(judge_line.notes), 8)
        for converted_note in judge_line.notes:
            self.assertAlmostEqual(converted_note.floor, judge_line.floor(converted_note.time),
                                   places=9)


class Rpe150MotionTests(unittest.TestCase):
    def test_constant_move_is_kept_linear(self):
        # 4 beats == 128 ticks, the trailing 128..129 span only carries the horizon value.
        move = event([0, 0, 1], [4, 0, 1], 0, 100)
        org, _ = convert(chart([line(layers=[layer(moveXEvents=[move])])]))
        moves = org['judgeLineList'][0]['judgeLineMoveEvents']
        self.assertEqual(len(moves), 2)
        self.assertEqual((moves[0]['startTime'], moves[0]['endTime']), (0.0, 128.0))
        self.assertAlmostEqual(moves[0]['start'], 0.5)
        self.assertAlmostEqual(moves[0]['end'], 100 / 1350 + 0.5)
        converted = Chart.from_dict(org)
        # RPE local x is world centred and normalised by 1350
        self.assertAlmostEqual(converted.judge_lines[0].pos(0)[0], 640.0)
        self.assertAlmostEqual(converted.judge_lines[0].pos(128)[0], (100 / 1350 + 0.5) * 1280)

    def test_eased_move_is_linearised_into_steps(self):
        move = event([0, 0, 1], [16, 0, 1], 0, 100, easingType=2)
        org, notices = convert(chart([line(layers=[layer(moveXEvents=[move])])]))
        moves = org['judgeLineList'][0]['judgeLineMoveEvents']
        self.assertGreater(len(moves), 4)
        self.assertIn('easing_linearised: 1', notices)
        for previous, current in zip(moves, moves[1:]):
            self.assertAlmostEqual(previous['endTime'], current['startTime'])
            self.assertAlmostEqual(previous['end'], current['start'])
        # 16 beats == 512 ticks, chopped into MOTION_STEP_TICKS==4 pieces plus a tail
        self.assertAlmostEqual(moves[0]['start'], 0.5)
        self.assertEqual(moves[0]['endTime'], 4.0)
        self.assertEqual(moves[-2]['endTime'], 512.0)
        self.assertAlmostEqual(moves[-2]['end'], 100 / 1350 + 0.5)

    def test_bezier_move_is_linearised(self):
        move = event([0, 0, 1], [16, 0, 1], 0, 100, bezier=1)
        _, notices = convert(chart([line(layers=[layer(moveXEvents=[move])])]))
        self.assertIn('bezier_linearised: 1', notices)

    def test_alpha_is_scaled_to_unit_range(self):
        alpha = event([0, 0, 1], [4, 0, 1], 0, 255)
        org, _ = convert(chart([line(layers=[layer(alphaEvents=[alpha])])]))
        spans = org['judgeLineList'][0]['judgeLineDisappearEvents']
        self.assertEqual((spans[0]['startTime'], spans[0]['endTime']), (0.0, 128.0))
        self.assertAlmostEqual(spans[0]['start'], 0.0)
        self.assertAlmostEqual(spans[0]['end'], 1.0)

    def test_alpha_out_of_range_is_clamped(self):
        alpha = event([0, 0, 1], [4, 0, 1], -40, 900)
        org, notices = convert(chart([line(layers=[layer(alphaEvents=[alpha])])]))
        span = org['judgeLineList'][0]['judgeLineDisappearEvents'][0]
        self.assertAlmostEqual(span['start'], 0.0)
        self.assertAlmostEqual(span['end'], 1.0)
        self.assertTrue(any(notice.startswith('alpha_values_clamped') for notice in notices))

    def test_rotating_parent_curve_is_subdivided(self):
        parent_rotate = event([0, 0, 1], [32, 0, 1], 0, 90)
        child_move = event([0, 0, 1], [32, 0, 1], 0, 200)
        org, notices = convert(chart([
            line(layers=[layer(rotateEvents=[parent_rotate])]),
            line(father=0, layers=[layer(moveXEvents=[child_move])]),
        ]))
        child = org['judgeLineList'][1]
        self.assertGreater(len(child['judgeLineMoveEvents']), 1)
        self.assertTrue(any(notice.startswith('curve_spans_subdivided') for notice in notices))

    def test_coalescing_never_flattens_a_curve(self):
        # A continuous easing must keep its shape: merging on boundary value alone
        # would collapse the whole eased move back into one straight line.
        move = event([0, 0, 1], [16, 0, 1], 0, 100, easingType=2)
        org, _ = convert(chart([line(layers=[layer(moveXEvents=[move])])]))
        converted = Chart.from_dict(org)
        judge_line = converted.judge_lines[0]
        positions = [judge_line.pos(tick)[0] for tick in range(0, 513, 32)]
        straight = [positions[0] + (positions[-1] - positions[0]) * index / len(positions[:-1])
                    for index in range(len(positions))]
        # a quadratic ease-out sits visibly above the straight line it spans
        self.assertGreater(max(abs(actual - linear)
                               for actual, linear in zip(positions, straight)), 1.0)


class Rpe150IgnoredFeatureTests(unittest.TestCase):
    def test_visual_only_fields_are_reported_not_fatal(self):
        lines = [line([note(1, [0, 0, 1], [0, 1, 1])], attachUI='Bottom',
                      extended={'scaleXEvents': [event([0, 0, 1], [4, 0, 1], 1, 2)],
                                'colorEvents': [dict(startTime=[0, 0, 1], endTime=[4, 0, 1],
                                                     start=[255, 0, 0], end=[0, 0, 255])],
                                'inclineEvents': []})]
        org, notices = convert(chart(lines, time_tags=[dict(time=0, tag='x')]))
        self.assertIn('attach_ui_lines_ignored: 1', notices)
        self.assertIn('ignored_scaleXEvents: 1', notices)
        self.assertIn('ignored_colorEvents: 1', notices)
        self.assertIn('top_level_time_tags_ignored: 1', notices)
        self.assertEqual(org['numOfNotes'], 1)

    def test_neutral_visual_fields_are_silent(self):
        lines = [line([note(1, [0, 0, 1], [0, 1, 1])],
                      extended={'scaleXEvents': [event([0, 0, 1], [4, 0, 1], 1, 1)]})]
        _, notices = convert(chart(lines))
        self.assertFalse(any('ignored_' in notice for notice in notices))

    def test_non_unit_bpmfactor_is_still_a_hard_error(self):
        with self.assertRaises(ConversionError):
            convert(chart([line(bpmfactor=2)]))

    def test_nondefault_anchor_is_still_a_hard_error(self):
        with self.assertRaises(ConversionError):
            convert(chart([line(anchor=[0.4, 0.5])]))

    def test_invalid_parent_index_is_rejected(self):
        with self.assertRaises(ConversionError):
            convert(chart([line(father=5)]))


class Rpe150OutputTests(unittest.TestCase):
    def test_output_is_loadable_and_finite(self):
        move = event([0, 0, 1], [8, 0, 1], -100, 100, easingType=3)
        ramp = event([0, 0, 1], [8, 0, 1], 1.0, 4.0)
        notes = [note(1, [i, 0, 2], [i, 0, 2], x=i * 10.0, above=1 if i % 2 else 2)
                 for i in range(16)]
        org, _ = convert(chart([line(notes, layers=[layer(moveXEvents=[move],
                                                         speedEvents=[ramp])])]))
        payload = json.dumps(org, allow_nan=False)
        self.assertEqual(json.loads(payload)['formatVersion'], 3)
        converted = Chart.from_dict(org)
        judge_line = converted.judge_lines[0]
        for converted_note in judge_line.notes:
            values = (judge_line.floor(converted_note.time), *judge_line.pos(converted_note.time),
                      judge_line.angle(converted_note.time), *judge_line.pos_of(converted_note))
            self.assertTrue(all(math.isfinite(value) for value in values))

    def test_counts_stay_consistent(self):
        notes = [note(1, [i, 0, 2], [i, 0, 2], above=1 if i % 2 else 2) for i in range(10)]
        org, _ = convert(chart([line(notes)]))
        entry = org['judgeLineList'][0]
        self.assertEqual(org['numOfNotes'], 10)
        self.assertEqual(entry['numOfNotes'], 10)
        self.assertEqual(entry['numOfNotesAbove'] + entry['numOfNotesBelow'], 10)
        self.assertEqual(len(entry['notesAbove']) + len(entry['notesBelow']), 10)


class MegamixMotionTests(unittest.TestCase):
    def test_rpe_cubic_out_maps_to_signed_rotation(self):
        from convert_rpe150_to_org import _eased_steps
        spans = list(_eased_steps(0, 128, 0, -45, 8))
        self.assertAlmostEqual(spans[15].last, -39.375)
        self.assertEqual(spans[-1].last, -45)
        self.assertTrue(all(s.start < s.end for s in spans))

    def test_symmetric_motion_keeps_quarter_points(self):
        from convert_rpe150_to_org import _eased_steps
        spans = list(_eased_steps(0, 128, 100, 300, 7))
        self.assertAlmostEqual(spans[7].last, 125)
        self.assertAlmostEqual(spans[23].last, 275)


class Rpe150PlaybackTests(unittest.TestCase):
    def test_parent_rotates_position_but_angle_is_opt_in(self):
        parent = line(layers=[layer(rotateEvents=[event([0,0,1], [4,0,1], 90, 90)])])
        layers = [layer(moveXEvents=[event([0,0,1], [4,0,1], 100, 100)])]
        org, _ = convert(chart([parent, line(father=0, layers=layers),
                                line(father=0, layers=layers, rotateWithFather=True)]))
        _, child, rotating = Chart.from_dict(org).judge_lines
        self.assertAlmostEqual(child.angle(32), 0)
        self.assertAlmostEqual(rotating.angle(32), -90)
        self.assertAlmostEqual(child.pos(32)[1], 440)
        self.assertEqual(child.pos(32), rotating.pos(32))

    def rotation(self, *events):
        org, _ = convert(chart([line(layers=[layer(rotateEvents=list(events))])]))
        return Chart.from_dict(org).judge_lines[0]

    def test_clamped_quadratic(self):
        l = self.rotation(event([0,0,1], [4,0,1], 0, 120, easingType=5,
                                easingLeft=0.5, easingRight=1))
        self.assertAlmostEqual(l.angle(64), -50)

    def test_bezier_inverts_time(self):
        l = self.rotation(event([0,0,1], [4,0,1], 0, 100, bezier=1,
                                bezierPoints=[0, 0, 0, 1]))
        self.assertAlmostEqual(l.angle(16), -50, places=5)

    def test_overlap_keeps_elapsed_progress(self):
        l = self.rotation(event([0,0,1], [4,0,1], 0, 40),
                          event([2,0,1], [6,0,1], 0, 100, easingType=5))
        self.assertAlmostEqual(l.angle(96), -30)
        self.assertAlmostEqual(l.angle(128), -25)
        self.assertAlmostEqual(l.angle(160), -56.25)


if __name__ == '__main__':
    unittest.main()
