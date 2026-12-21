"""Read-only PhiAPS clock for the verified ARM64 ProgressControl layout."""
import os
import re
import struct
import subprocess
import time
from dataclasses import dataclass

PACKAGE = 'com.PigeonGames.Phigros'


def ptr(data, offset):
    return struct.unpack_from('<Q', data, offset)[0]


@dataclass(frozen=True)
class Sample:
    address: int
    seconds: float
    playing: bool
    stamp: float


class Reader:
    """One root shell, one outstanding request. Only read Phigros mappings."""
    def __init__(self):
        self.pid = int(subprocess.check_output(
            ['adb', 'shell', 'pidof', PACKAGE], timeout=5).strip() or 0)
        if not self.pid:
            raise RuntimeError('请先打开 Phigros')
        self.proc = subprocess.Popen(['adb', 'shell', '-T', 'su', '0', 'sh'],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.marker = os.urandom(12).hex().encode()
        self.page = self.address = self.klass = 0
        self.object_header = None
        try:
            if self.command('id -u').strip() != b'0':
                raise RuntimeError('需要 su 0 Root 权限')
        except Exception:
            self.close()
            raise

    def close(self):
        self.proc.terminate()
        self.proc.wait(timeout=2)
        self.proc.stdin.close()
        self.proc.stdout.close()

    def command(self, cmd):
        self.proc.stdin.write(cmd.encode() + b'; printf ' + self.marker + b'\n')
        self.proc.stdin.flush()
        buf = bytearray()
        while not buf.endswith(self.marker):
            block = os.read(self.proc.stdout.fileno(), 65536)
            if not block:
                raise ConnectionError('ADB 连接中断，请检查 su 0')
            buf.extend(block)
        del buf[-len(self.marker):]
        return buf

    def read(self, addr, size):
        off = addr % 4096
        count = (off + size + 4095) // 4096
        data = self.command(f'dd if=/proc/{self.pid}/mem bs=4096 '
                            f'skip={addr // 4096} count={count} 2>/dev/null')
        return data[off:off + size]

    def named(self, klass, name):
        field = self.read(klass + 16, 8)
        return len(field) == 8 and self.read(ptr(field, 0), len(name)+1) == name+b'\0'

    def locate(self, stopped):
        maps = self.command(f'cat /proc/{self.pid}/maps').splitlines()
        ranges = []
        for line in maps:
            a = line.split()
            if len(a) == 5 and a[1] == b'rw-p':
                x, y = (int(t, 16) for t in a[0].split(b'-'))
                if 65536 <= y-x <= 2097152:
                    ranges.append((x, y-x))
        if not ranges:
            raise RuntimeError('游戏已退出或无法读取进程映射')
        ranges.sort(key=lambda p: (p[0] != self.page, p[1] != 262144, -p[0]))
        for base, size in ranges:
            if stopped():
                return
            data = self.read(base, size)
            if self.klass:
                candidates = (m.start() for m in re.finditer(
                    re.escape(struct.pack('<Q', self.klass)), data))
            else:
                # Three adjacent managed references, followed by the audio source.
                candidates = (m.start()-36 for m in re.finditer(
                    rb'(?=(?:[\x01-\x7f]\0\0\0.{4}){3}[\x01-\x7f]\0\0\0)', data, re.S))
            for j in candidates:
                if j < 0 or j % 8 or j+192 > len(data):
                    continue
                klass, judge = ptr(data, j), ptr(data, j+48)
                if not klass or not judge or not data[j+16:j+24].strip(b'\0'):
                    continue
                if not self.klass:
                    if any(v > 1 for v in data[j+136:j+141]):
                        continue
                    duration = struct.unpack_from('<f', data, j+148)[0]
                    if not 1 < duration < 3600:
                        continue
                obj = self.read(judge, 80)
                if len(obj)!=80 or ptr(obj,64)!=base+j:
                    continue
                if not self.named(klass, b'ProgressControl') or not self.named(ptr(obj,0), b'JudgeControl'):
                    continue
                self.page, self.address, self.klass = base, base+j, klass
                self.object_header = (ptr(data,j+16), judge)
                return

    def sample(self):
        t = time.perf_counter()
        b = self.read(self.address, 192)
        end = time.perf_counter()
        if (len(b)!=192 or ptr(b,0)!=self.klass or
                (ptr(b,16),ptr(b,48)) != self.object_header):
            self.address = 0
            return None
        now, duration, offset = struct.unpack_from('<fff', b,144)
        audio = struct.unpack_from('<f', b,184)[0]
        if not (1 < duration < 3600 and -5 < offset < 5 and 0 <= now <= duration+5):
            self.address = 0
            return None
        active = b[138:141] == b'\1\1\1' and abs(now-max(.00001,audio-offset)) < .001
        return Sample(self.address, now, active and end-t < .04, (t+end)/2)


class Sampler:
    def __init__(self):
        import threading
        self.stop = threading.Event()
        self.latest = None
        self.error = None
        self.reader = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        try:
            self.reader = Reader()
            while not self.stop.is_set():
                if not self.reader.address:
                    self.latest = None
                    self.reader.locate(self.stop.is_set)
                    if not self.reader.address:
                        self.stop.wait(.12)
                        continue
                self.latest = self.reader.sample()
                if not self.latest or not self.latest.playing:
                    self.stop.wait(.015)
        except Exception as exc:
            self.error = exc
        finally:
            self.latest = None
            if self.reader:
                self.reader.close()

    def close(self):
        self.stop.set()
        self.thread.join(.3)
        if self.thread.is_alive() and self.reader:
            self.reader.proc.terminate()
            self.thread.join(1)


class Playback:
    """Single owner of the touch stream. Never queue events across pauses."""
    def __init__(self, ctl, events):
        self.ctl = ctl
        self.items = sorted(events.items())
        self.held = {}
        self.last = None
        self.anchor = None
        self.index = 0

    def release(self):
        self.anchor = None
        for pointer, pos in self.held.items():
            self.ctl.touch_up(*pos, pointer_id=pointer)
        self.held.clear()

    def seek(self, ms):
        from algo.algo_base import TouchAction
        self.index = 0
        pending = {}
        while self.index < len(self.items) and self.items[self.index][0] < ms-25:
            for ev in self.items[self.index][1]:
                if ev.action == TouchAction.UP:
                    pending.pop(ev.pointer, None)
                else:
                    pending[ev.pointer] = ev._replace(action=TouchAction.DOWN)
            self.index += 1
        if pending:
            self.send(list(pending.values()))

    def send(self, events):
        self.ctl.touch_batch(events)
        for ev in events:
            if ev.action.name == 'UP':
                self.held.pop(ev.pointer, None)
            else:
                self.held[ev.pointer] = ev.pos

    def tick(self, s, t):
        if not s or not s.playing or t-s.stamp > .05:
            self.release()
            self.last = None
            return '等待定位' if not s else '暂停或准备中'
        if self.last and (s.address != self.last.address or s.seconds < self.last.seconds
                          or s.seconds-self.last.seconds > .1):
            self.release()
            self.last = None
        if self.last and self.anchor is None and self.last.seconds == s.seconds:
            return '时钟停滞'
        if not self.last or s.seconds != self.last.seconds:
            if self.anchor is None:
                self.seek(s.seconds*1000)
            self.anchor = s
        self.last = s
        if t-self.anchor.stamp > .065:
            self.release()
            return '时钟停滞'
        ms = (s.seconds + min(.020, t-self.anchor.stamp))*1000
        while self.index < len(self.items) and self.items[self.index][0] <= ms:
            self.send(self.items[self.index][1])
            self.index += 1
        return '同步中' if self.index < len(self.items) else '谱面结束，等待重开'
