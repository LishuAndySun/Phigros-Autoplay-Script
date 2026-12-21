from unittest.mock import Mock
from algo.algo_base import TouchAction, TouchEvent
from auto_sync import Playback, Sample


def test_pause_restart():
    ctl = Mock()
    down = TouchEvent((1,2), TouchAction.DOWN, 7)
    up = down._replace(action=TouchAction.UP)
    p = Playback(ctl, {10:[down], 80:[up]})
    p.tick(Sample(1,.01,True,1),1)
    p.tick(Sample(1,.02,False,2),2)
    ctl.touch_up.assert_called_once_with(1,2,pointer_id=7)
    p.tick(None,3)
    p.tick(Sample(2,.001,True,4),4)
    assert p.index == 0
    p.tick(Sample(2,.012,True,4.01),4.01)
    assert ctl.touch_batch.call_count == 2


def test_late_attach_and_stale():
    ctl = Mock()
    down = TouchEvent((1,2), TouchAction.DOWN, 4)
    up = down._replace(action=TouchAction.UP)
    p = Playback(ctl, {10:[down],20:[up],100:[down],300:[up]})
    s = Sample(1,.2,True,1)
    p.tick(s,1)
    ctl.touch_batch.assert_called_once_with([down])
    p.tick(s,1.1)
    ctl.touch_up.assert_called_once()
    p.tick(Sample(1,.01,True,2),2)
    assert p.index == 1


def test_frozen_clock_does_not_retrigger():
    ctl = Mock()
    down = TouchEvent((1,2), TouchAction.DOWN, 7)
    p = Playback(ctl, {10:[down]})
    for i in range(30):
        t = 1 + .01*i
        p.tick(Sample(1,.01,True,t),t)
    ctl.touch_batch.assert_called_once()
    ctl.touch_up.assert_called_once()


def test_relocate_after_destroy():
    import struct
    from auto_sync import Reader
    reader = Reader.__new__(Reader)
    reader.address = reader.page = reader.klass = 0
    page = bytearray(262144)
    judge = bytearray(80)
    reader.command = lambda _: b'100000-140000 rw-p 00000000 00:00 0'
    reader.pid = 42
    reader.named = lambda addr, name: True

    def read(addr, size):
        if addr == 0x7300250000:
            return judge
        return page[addr-0x100000:addr-0x100000+size]

    reader.read = read
    for j in [256,512,256]:
        struct.pack_into('<Q',page,j,0x112233)
        struct.pack_into('<Q',page,j+16,1234)
        struct.pack_into('<4Q',page,j+32,0x7300000000,0x7300000100,0x7300250000,0x7300000200)
        struct.pack_into('<Q',judge,64,0x100000+j)
        struct.pack_into('<fff',page,j+144,1,178,.05)
        struct.pack_into('<f',page,j+184,1.05)
        page[j+138:j+141] = bytes([1,1,1])
        reader.locate(lambda:False)
        assert reader.address == 0x100000+j
        assert reader.sample().playing
        page[j:j+192] = bytes(192)
        assert reader.sample() is None
