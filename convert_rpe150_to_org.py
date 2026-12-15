"""Convert RPE 150 charts into ORG v3 for the autoplay pipeline.

RPE 150 and RPE 160 share note/event layouts but differ in a few points that the
strict :mod:`convert_rpe_to_org` converter refuses on purpose:

* ``META.RPEVersion`` is 150 instead of 160;
* top level ``timeTags`` and per-line ``attachUI`` fields exist;
* notes may carry ``above: 0`` and per-note ``alpha``/``size``/``visibleTime``;
* motion events are frequently eased (``easingType`` != 1) or use bezier curves;
* speed events may ramp linearly instead of stepping;
* a note's ``yOffset`` can be non zero.

ORG cannot express any of the geometry/curve features above, so this converter
degrades them deterministically and reports every degradation as a notice
instead of rejecting the chart:

* eased/bezier motion -> dense piecewise-linear segments;
* linear speed ramps -> constant "staircase" segments (ORG floors are linear);
* ``isFake`` notes -> dropped (ORG autoplay has no fake notes);
* ``yOffset`` -> ignored, or the note is dropped with ``--drop-yoffset``;
* ``above: 0`` -> treated as ``above`` (above the judge line);
* ``colorEvents``/``textEvents``/``scaleXEvents``/``scaleYEvents``/``inclineEvents``
  and the ``*Control`` chains -> ignored (visual only, already neutral here).

Layout of the produced chart is identical to ``convert_rpe_to_org``: ORG format
version 3, one ``judgeLineList`` entry per RPE judge line, notes split into
``notesAbove``/``notesBelow``.
"""

import argparse
import json
import math
import os
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from convert_ds_at_to_rpe import NOTE_X_SCALE, SPEED_SCALE, local_source
from convert_pec_to_org import easing
from convert_rpe_to_org import (CHANNELS, DEFAULTS, ORG_TYPES, ChartIR, ConversionError,
                                LineIR, NoteIR, Segment, TempoMap, Track, ancestry,
                                beat, endpoints, inclusive_spans, number, require,
                                require_resident_directory, span, transform)

RPE_VERSION = 150

# Resolution knobs for the lossy approximations, expressed in ORG ticks (32/beat).
MOTION_STEP_TICKS = 4      # fallback cap on eased-motion segments per event
MOTION_STEP_LIMIT = 128    # hard cap per eased event
SPEED_STEP_TICKS = 4       # speed ramp: one constant segment per 4 ticks
SPEED_STEP_LIMIT = 256     # hard cap per ramp
CURVE_EPSILON = 2e-4       # max world-space deviation before a move/rotate is split
CURVE_DEPTH = 7            # rotation-safe subdivision depth
EASING_EPSILON = 2e-3      # max deviation of a linearised easing, relative to its range
EASING_DEPTH = 9           # max bisection depth when linearising one easing curve
BOUND_EPSILON = 1e-9       # tick tolerance when collapsing near-duplicate boundaries


def snapped(values):
    """Sort bounds and collapse values that differ by rounding noise only.

    Subdividing one event into many segments and mixing it with an unrelated event
    that ends on the same beat can leave boundaries one float apart. ``inclusive_spans``
    requires strictly increasing bounds, so those near-duplicates are merged here.
    """
    ordered = sorted(values)
    collapsed = []
    for value in ordered:
        if not collapsed or value - collapsed[-1] > BOUND_EPSILON:
            collapsed.append(value)
    return collapsed


_CURVE_BREAKS = {}


def curve_breaks(kind):
    """Normalised breakpoints approximating easing ``kind`` with straight lines.

    The result only depends on the easing id, so every event with the same id shares
    one precomputed table instead of being resampled at a fixed tick rate.
    """
    breaks = _CURVE_BREAKS.get(kind)
    if breaks is None:
        curve = lambda x: easing(kind, min(1.0, max(0.0, x)))
        breaks = (1.0,) + tuple(_bisect_curve(curve, 0.0, 1.0, 0.0, 1.0, EASING_DEPTH))
        _CURVE_BREAKS[kind] = breaks
    return breaks


def _bisect_curve(curve, left, right, first, last, depth):
    if depth <= 0:
        return ()
    middle = (left + right) / 2
    actual = curve(middle)
    if abs(actual - (first + last) / 2) <= EASING_EPSILON * max(1e-12, abs(last - first)):
        return ()
    return (_bisect_curve(curve, left, middle, first, actual, depth - 1) + (middle,) +
            _bisect_curve(curve, middle, right, actual, last, depth - 1))


def linearise(stats, kind, bezier):
    """Return the easing id used to approximate an event, or ``None`` if it is linear.

    ``None`` matters: a linear event becomes a single ORG span instead of being chopped
    into ``MOTION_STEP_TICKS`` pieces, which keeps the output close to the source size.
    A bezier curve cannot be represented at all, so it degrades to a straight line.
    """
    if bezier:
        stats['bezier_linearised'] += 1
        return None
    if kind in (0, 1):
        return None
    if not 2 <= kind <= 31:
        stats['unknown_easing_linearised'] += 1
        return None
    stats['easing_linearised'] += 1
    return kind


def parse_track(events, tempo, channel, address, stats):
    """Build a :class:`Track` from RPE 150 events, degrading unsupported shapes."""
    segments = []
    previous_end = None
    for index, event in enumerate(events or ()):
        path = f'{address}/{index}'
        start = tempo.tick(beat(event['startTime'], path))
        end = tempo.tick(beat(event['endTime'], path))
        first, last = (number(event[key], path) for key in ('start', 'end'))
        if previous_end is not None and start < previous_end:
            stats['overlapping_events_clipped'] += 1
            start = previous_end
        previous_end = max(end, previous_end or end)
        if channel == 4:
            if start >= end:
                stats['zero_duration_speed_dropped'] += 1
                continue
            segments.extend(_speed_steps(start, end, first, last, stats))
            continue
        if start >= end or first == last:
            segments.append(Segment(start, end, last, last))
            continue
        kind = linearise(stats, event.get('easingType', 1), event.get('bezier', 0))
        if kind is None:
            segments.append(Segment(start, end, first, last))
        else:
            segments.extend(_eased_steps(start, end, first, last, kind))
    default = segments[0].first if segments else DEFAULTS[channel]
    return Track(tuple(segments), tuple(segment.start for segment in segments), default)


def _eased_steps(start, end, first, last, kind):
    """Emit linear spans along an easing curve using its shared breakpoint table."""
    breaks = curve_breaks(kind)
    curve = lambda x: easing(kind, min(1.0, max(0.0, x)))
    span_length = end - start
    limit = min(MOTION_STEP_LIMIT, max(1, math.ceil(span_length / MOTION_STEP_TICKS)))
    if len(breaks) - 1 > limit:
        # Extremely long event: fall back to an even split to bound the output size.
        fractions = [index / limit for index in range(limit + 1)]
    else:
        fractions = (0.0,) + breaks
    steps = []
    for left, right in zip(fractions, fractions[1:]):
        head = start + span_length * left
        tail = start + span_length * right
        steps.append(Segment(head, tail, curve(left), curve(right)))
    steps[0] = Segment(steps[0].start, steps[0].end, first, steps[0].last)
    steps[-1] = Segment(steps[-1].start, steps[-1].end, steps[-1].first, last)
    for index in range(1, len(steps)):
        steps[index] = Segment(steps[index].start, steps[index].end,
                               steps[index - 1].last, steps[index].last)
    return steps


def _speed_steps(start, end, first, last, stats):
    """Approximate a linear speed ramp with constant segments (ORG floors are linear)."""
    if first == last:
        return [Segment(start, end, first, last)]
    stats['speed_ramps_staircased'] += 1
    count = max(1, min(SPEED_STEP_LIMIT, math.ceil((end - start) / SPEED_STEP_TICKS)))
    steps = []
    for index in range(count):
        left = start + (end - start) * index / count
        right = start + (end - start) * (index + 1) / count
        middle = first + (last - first) * ((index + 0.5) / count)
        steps.append(Segment(left, right, middle, middle))
    return steps


def parse_note(note, tempo, path, stats, drop_yoffset):
    kind = note.get('type')
    require(type(kind) is int and kind in ORG_TYPES, path, f'unsupported note type {kind!r}')
    if note.get('isFake', 0) != 0:
        stats['fake_notes_dropped'] += 1
        return None
    side = note.get('above')
    if side not in (1, 2):
        stats['side_zero_notes_treated_above'] += 1
        side = 1
    if note.get('yOffset', 0) != 0:
        if drop_yoffset:
            stats['yoffset_notes_dropped'] += 1
            return None
        stats['yoffset_notes_flattened'] += 1
    start = tempo.tick(beat(note['startTime'], path))
    end = tempo.tick(beat(note['endTime'], path))
    return NoteIR(ORG_TYPES[kind], side == 1, start, max(start, end),
                  number(note['positionX'], path), number(note['speed'], path), {})


def parse_chart(chart, stats, drop_yoffset):
    meta = chart.get('META') or {}
    version = meta.get('RPEVersion')
    if version != RPE_VERSION:
        raise ConversionError(f'META/RPEVersion: expected {RPE_VERSION}, got {version!r}')
    if chart.get('timeTags'):
        stats['top_level_time_tags_ignored'] += 1

    tempo = TempoMap.parse(chart['BPMList'])
    lines = []
    for index, line in enumerate(chart['judgeLineList']):
        path = f'judgeLineList/{index}'
        if 'attachUI' in line:
            stats['attach_ui_lines_ignored'] += 1
        require(number(line.get('bpmfactor', 1), path) == 1, path + '/bpmfactor',
                'non-unit bpmfactor is unsupported')
        anchor = line.get('anchor', [0.5, 0.5])
        require(list(anchor) == [0.5, 0.5], path + '/anchor', 'nondefault anchor is unsupported')

        # Per-line control curves only matter when they are non neutral; if they are
        # not, ORG has no way to carry them, so record and ignore.
        for field, key, neutral in (('posControl', 'pos', 1), ('yControl', 'y', 1),
                                    ('skewControl', 'skew', 0), ('sizeControl', 'size', 1),
                                    ('alphaControl', 'alpha', 1)):
            for control in line.get(field) or ():
                if control.get(key) != neutral:
                    stats[f'ignored_{field}'] += 1

        extended = line.get('extended') or {}
        for field, neutral in (('inclineEvents', 0), ('scaleXEvents', 1), ('scaleYEvents', 1)):
            for event in extended.get(field) or ():
                if event.get('start') != neutral or event.get('end') != neutral:
                    stats[f'ignored_{field}'] += 1
        for field in ('colorEvents', 'textEvents', 'paintEvents', 'gifEvents'):
            if extended.get(field):
                stats[f'ignored_{field}'] += 1

        parent = line.get('father', -1)
        require(type(parent) is int and -1 <= parent < len(chart['judgeLineList']),
                path + '/father', 'invalid parent index')

        layers = []
        for layer_index, layer in enumerate(line.get('eventLayers') or ()):
            if layer is None:
                continue
            address = f'{path}/eventLayers/{layer_index}'
            layers.append(tuple(parse_track(layer.get(name), tempo, channel, f'{address}/{name}', stats)
                                for channel, name in enumerate(CHANNELS)))

        notes = tuple(note for note in
                      (parse_note(raw, tempo, f'{path}/notes/{note_index}', stats, drop_yoffset)
                       for note_index, raw in enumerate(line.get('notes') or ()))
                      if note is not None)
        lines.append(LineIR(parent, tuple(layers), notes))

    offset = number(meta.get('offset', 0), 'META/offset') / 1000
    return ChartIR(tempo, offset, tuple(lines), ())


def _subdivide(chain, start, end, first, last, depth):
    """Split a span while the world transform is not linear in time."""
    if depth <= 0 or end - start <= 1e-12:
        return [(start, end, first, last)]
    middle = (start + end) / 2
    actual = transform(chain, middle, True)
    predicted = tuple((left + right) / 2 for left, right in zip(first, last))
    if max(abs(a - b) for a, b in zip(actual, predicted)) <= CURVE_EPSILON:
        return [(start, end, first, last)]
    return (_subdivide(chain, start, middle, first, actual, depth - 1) +
            _subdivide(chain, middle, end, actual, last, depth - 1))


def geometry(chain, horizon, path, stats):
    """Emit linear move/rotate spans, subdividing where a rotating parent bends them."""
    bounds = horizon | set().union(*(line.bounds(range(3)) for line in chain))
    # A path is linear unless some ancestor of this line actually rotates.
    depth = CURVE_DEPTH if len(chain) > 1 and any(line.bounds((2,)) for line in chain[:-1]) else 0
    moves, angles = [], []
    for start, end, first, last in inclusive_spans(
            snapped(bounds), lambda time, after: transform(chain, time, after), path):
        pieces = _subdivide(chain, start, end, first, last, depth)
        if len(pieces) > 1:
            stats['curve_spans_subdivided'] += len(pieces) - 1
        for left, right, head, tail in pieces:
            moves.append(dict(span(left, right, head[0], tail[0]), start2=head[1], end2=tail[1]))
            angles.append(span(left, right, head[2], tail[2]))
    return moves, angles


def _coalesce(spans, keys=(('start', 'end'),)):
    """Merge neighbouring spans that continue the very same straight line.

    ORG interpolates linearly inside a span, so two adjacent spans describing the same
    line are equivalent to one longer span. Boundaries are kept whenever the *slope*
    changes (a piecewise-linear easing relies on that) or the value jumps (a
    discontinuity). Most boundaries come from other channels, so this removes the bulk
    of the emitted spans without altering the piecewise curve.
    """
    pairs = tuple(keys)
    merged = []
    slopes = []
    for span_ in spans:
        current = tuple((span_[tail] - span_[head]) / (span_['endTime'] - span_['startTime'])
                        if span_['endTime'] > span_['startTime'] else 0.0
                        for head, tail in pairs)
        if (merged and span_['startTime'] == merged[-1]['endTime'] and current == slopes[-1]
                and all(merged[-1][tail] == span_[head] for head, tail in pairs)):
            previous = merged[-1]
            previous['endTime'] = span_['endTime']
            for _, tail in pairs:
                previous[tail] = span_[tail]
            continue
        merged.append(dict(span_))
        slopes.append(current)
    return merged


def _alpha(value, stats):
    if 0 <= value <= 255:
        return value / 255
    stats['alpha_values_clamped'] += 1
    return min(1.0, max(0.0, value / 255))


def emit_line(line, chain, bpm, path, stats):
    bounds = line.bounds(range(len(CHANNELS)))
    times = bounds | {time for note in line.notes for time in (note.start, note.end)} | {0.0}
    horizon = {min(times), max(times) + 1}

    moves, angles = geometry(chain, horizon, path, stats)

    disappear = []
    for start, end, first, last in inclusive_spans(
            snapped(horizon | line.bounds((3,))), lambda time, after: line.value(3, time, after),
            path + '/alphaEvents'):
        disappear.append(span(start, end, _alpha(first, stats), _alpha(last, stats)))

    speeds, floors = [], []
    floor = 0.0
    for start, end in endpoints(snapped(horizon | line.bounds((4,)) | {0.0})):
        first, last = line.value(4, start, True), line.value(4, end, False)
        if first != last:
            # Staircasing should already have removed ramps; average if rounding left one.
            stats['speed_ramp_segments_averaged'] += 1
            first = last = (first + last) / 2
        value = first / SPEED_SCALE
        floors.append(start)
        speeds.append(dict(startTime=start, endTime=end, value=value, floorPosition=floor))
        floor += (end - start) * 1.875 / bpm * value

    origin = speeds[bisect_right(floors, 0) - 1]['floorPosition']
    for speed in speeds:
        speed['floorPosition'] -= origin

    above, below = [], []
    for note in line.notes:
        event = speeds[max(0, bisect_right(floors, note.start) - 1)]
        height = event['floorPosition'] + (note.start - event['startTime']) * 1.875 / bpm * event['value']
        entry = dict(type=note.kind, time=note.start, holdTime=note.end - note.start,
                     positionX=note.x / NOTE_X_SCALE, floorPosition=height, speed=note.speed)
        (above if note.above else below).append(entry)

    return dict(bpm=bpm, notesAbove=above, notesBelow=below, numOfNotes=len(line.notes),
                numOfNotesAbove=len(above), numOfNotesBelow=len(below), speedEvents=speeds,
                judgeLineMoveEvents=_coalesce(moves, (('start', 'end'), ('start2', 'end2'))),
                judgeLineRotateEvents=_coalesce(angles),
                judgeLineDisappearEvents=_coalesce(disappear))


def convert(chart, drop_yoffset=False):
    """Return ``(org_chart, notices)`` for a parsed RPE 150 chart."""
    stats = Counter()
    ir = parse_chart(chart, stats, drop_yoffset)
    bpm = float(ir.tempo.bpms[0])
    lines = [emit_line(line, ancestry(ir.lines, index), bpm, f'judgeLineList/{index}', stats)
             for index, line in enumerate(ir.lines)]
    org = dict(formatVersion=3, offset=ir.offset,
               numOfNotes=sum(line['numOfNotes'] for line in lines), judgeLineList=lines)
    notices = [f'{name}: {count}' for name, count in sorted(stats.items()) if count]
    return org, notices


def convert_file(source, output, drop_yoffset=False):
    output = output.absolute()
    require('..' not in output.parts and not output.name.endswith('.icloud'),
            str(output), 'invalid output path')
    require_resident_directory(output.parent)
    if os.path.lexists(output):
        raise FileExistsError(output)
    chart, notices = convert(json.loads(local_source(source.absolute())), drop_yoffset)
    payload = json.dumps(chart, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / output.name
        staged.write_text(payload + '\n', encoding='utf-8')
        os.link(staged, output)
    return notices


def main():
    parser = argparse.ArgumentParser(description='Convert a resident RPE 150 chart to ORG v3.')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--drop-yoffset', action='store_true',
                        help='drop notes whose yOffset is non zero instead of flattening them')
    args = parser.parse_args()
    try:
        notices = convert_file(args.source, args.output, args.drop_yoffset)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        parser.exit(2, f'{type(error).__name__}: {error}\n')
    for notice in notices:
        print(notice, file=sys.stderr)


if __name__ == '__main__':
    main()
