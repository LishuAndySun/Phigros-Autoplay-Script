import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chart import Chart
from convert_ds_at_to_rpe import OUTPUT, local_source
from main import App


class ChartImportTests(unittest.TestCase):
    def test_library_loads_rpe_and_pec(self):
        root = Path.cwd()
        rpe = local_source(OUTPUT / 'DS_AT.rpe.json')
        pec = '0\nbp 0 120\ncv 0 0 5.85\nn1 0 1 0 1 0\n'
        with tempfile.TemporaryDirectory(dir=root) as directory:
            tracks = Path(directory) / 'Assets' / 'Tracks' / 'test-song'
            tracks.mkdir(parents=True)
            (tracks / 'Chart_AT_IC.json').write_bytes(rpe)
            (tracks / 'Chart_IN.pec').write_text(pec, encoding='utf-8')
            (tracks / 'Chart_HD_IC.json').write_text(pec, encoding='utf-8')
            app = type('Library', (), {})()
            app.songs_select = {}
            previous = Path.cwd()
            try:
                os.chdir(directory)
                with patch('main.messagebox.showerror') as error:
                    App.load_songs(app, offer_extraction=False)
                    error.assert_not_called()
                    self.assertEqual(app.songs_select['values'], ['test-song'])
                    self.assertEqual(App.song_difficulties('test-song'), ['AT', 'HD', 'IN'])
                    charts = [Chart.from_dict(json.loads((tracks / f'Chart_{difficulty}.json').read_text()))
                              for difficulty in ('AT', 'HD', 'IN')]
                    self.assertEqual([chart.notes_count for chart in charts], [2026, 1, 1])
                    output = tracks / 'Chart_IN.json'
                    original = output.read_bytes()
                    (tracks / 'Chart_IN.pec').write_text('invalid', encoding='utf-8')
                    App.load_songs(app, offer_extraction=False)
                    error.assert_not_called()
                    self.assertEqual(output.read_bytes(), original)
            finally:
                os.chdir(previous)

    def test_real_pec_sample_with_json_extension(self):
        from chart_import import convert_chart_file

        root = Path.cwd()
        source = root / 'PECSupportResearch' / '43290741.json'
        with tempfile.TemporaryDirectory(dir=root) as directory:
            output = Path(directory) / 'Chart_IN.json'
            convert_chart_file(source, output)
            chart = Chart.from_dict(json.loads(output.read_text()))
            self.assertEqual(chart.notes_count, 740)

    def test_rpe150_is_routed_to_the_lenient_converter(self):
        from chart_import import convert_chart_file

        root = Path.cwd()
        source = root / 'Assets' / 'Tracks' / '[Phira]Megamix.Plum.0' / 'Chart_SP_IC.json'
        if not source.exists():
            self.skipTest('RPE 150 sample is not present')
        with tempfile.TemporaryDirectory(dir=root) as directory:
            output = Path(directory) / 'Chart_SP.json'
            notices = convert_chart_file(source, output)
            chart = Chart.from_dict(json.loads(output.read_text()))
            self.assertEqual(len(chart.judge_lines), 154)
            self.assertEqual(chart.notes_count, 5238)
            self.assertTrue(any(notice.startswith('easing_linearised') for notice in notices))
            self.assertFalse(any('UnsupportedVersion' in notice for notice in notices))

    def test_rpe160_with_time_tags_and_eased_motion(self):
        from chart_import import convert_chart_file

        event = dict(startTime=[0, 0, 1], endTime=[1, 0, 1], start=0, end=100, easingType=2)
        data = dict(META=dict(RPEVersion=160, offset=0), timeTags=[dict(name='p1', time=[0, 0, 1])],
                    BPMList=[dict(bpm=126, startTime=[0, 0, 1])],
                    judgeLineList=[dict(eventLayers=[dict(moveXEvents=[event])], notes=[])])
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            source = Path(directory) / 'Chart_IN_IC.json'
            source.write_text(json.dumps(data))
            output = source.with_name('Chart_IN.json')
            notices = convert_chart_file(source, output)
            self.assertIn('easing_linearised: 1', notices)
            self.assertEqual(json.loads(output.read_text())['formatVersion'], 3)

    def test_rpe160_still_uses_the_strict_converter(self):
        from chart_import import _rpe_version

        rpe = local_source(OUTPUT / 'DS_AT.rpe.json').decode('utf-8-sig')
        self.assertEqual(_rpe_version(rpe), 160)

    def test_non_rpe_payloads_report_no_version(self):
        from chart_import import _rpe_version

        self.assertIsNone(_rpe_version('0\nbp 0 120\n'))
        self.assertIsNone(_rpe_version('[1, 2, 3]'))
        self.assertIsNone(_rpe_version('{"META": 5}'))


if __name__ == '__main__':
    unittest.main()