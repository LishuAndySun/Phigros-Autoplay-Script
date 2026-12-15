import os
import tempfile
import unittest
from pathlib import Path

import main


class RunLogLifecycleTests(unittest.TestCase):
    '''保证每轮点击开始时同步截断 sender.log / performance.log，本轮内只追加。'''

    def setUp(self):
        self._previous = Path.cwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.sender = Path('sender.log')
        self.performance = Path('performance.log')
        self.sender.write_text('OLD-SENDER\n', encoding='utf-8')
        self.performance.write_text('OLD-PERF\n', encoding='utf-8')

    def tearDown(self):
        os.chdir(self._previous)
        self._tmp.cleanup()

    def _simulate_round(self, tag):
        main.init_run_logs()
        self.assertTrue(self.sender.exists())
        self.assertTrue(self.performance.exists())

        main._log(f'坐标映射: {tag}')
        main._performance.record('submit', run=tag, ms=0, second=0, queue_len=1)
        main._performance.flush()
        self.assertTrue(self.sender.exists())
        self.assertTrue(self.performance.exists())

    def test_first_round_truncates_both_logs(self):
        self._simulate_round('round1')

        sender = self.sender.read_text(encoding='utf-8')
        performance = self.performance.read_text(encoding='utf-8')
        self.assertNotIn('OLD-SENDER', sender)
        self.assertNotIn('OLD-PERF', performance)
        self.assertIn('坐标映射: round1', sender)
        self.assertIn('"run":"round1"', performance)

    def test_second_round_replaces_previous_round_only(self):
        self._simulate_round('round1')
        self._simulate_round('round2')

        sender = self.sender.read_text(encoding='utf-8')
        performance = self.performance.read_text(encoding='utf-8')
        self.assertNotIn('round1', sender)
        self.assertNotIn('round1', performance)
        self.assertIn('坐标映射: round2', sender)
        self.assertIn('"run":"round2"', performance)

    def test_appending_does_not_drop_this_round_records(self):
        main.init_run_logs()
        main._log('first')
        main._log('second')
        main._performance.record('submit', run='r', ms=0, second=0, queue_len=1)
        main._performance.flush()

        sender = self.sender.read_text(encoding='utf-8')
        self.assertIn('first', sender)
        self.assertIn('second', sender)
        self.assertTrue(self.performance.read_text(encoding='utf-8').strip())

    def test_format_is_preserved(self):
        main.init_run_logs()
        main._log('格式检查')
        main._performance.record('submit', run='r', ms=0, second=0, queue_len=1)
        main._performance.flush()

        line = self.sender.read_text(encoding='utf-8').rstrip('\n')
        self.assertRegex(line, r'^\d{2}:\d{2}:\d{2} 格式检查$')
        self.assertTrue(self.performance.read_text(encoding='utf-8').strip())


if __name__ == '__main__':
    unittest.main()
