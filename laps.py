"""Lap computation, native lap building, and auto-detect segments."""

from bisect import bisect_left
from statistics import mean

from utils import _cumulative_distances, infer_cadence_multiplier, normalized_cadence


def _lap_stats(pts, num, dist_km, seg_type=None, dist_start=0):
    dur = (pts[-1]['time'] - pts[0]['time']).total_seconds()
    if dist_km > 0 and dur > 0:
        ps = dur / dist_km
        pace = f"{int(ps // 60)}:{int(ps % 60):02d}/km"
    else:
        pace = '--'

    eles = []
    for p in pts:
        if p.get('ele') is not None:
            try:
                eles.append(float(p['ele']))
            except (ValueError, TypeError):
                pass
    elev = round(eles[-1] - eles[0], 1) if len(eles) >= 2 else 0

    hrs = []
    for p in pts:
        if p.get('hr'):
            try:
                hrs.append(int(p['hr']))
            except (ValueError, TypeError):
                pass
    cadence_multiplier = infer_cadence_multiplier(pts)
    cads = []
    for p in pts:
        value = normalized_cadence(p.get('cadence') or p.get('cad'), cadence_multiplier)
        if value is not None:
            cads.append(value)

    lap = {
        'lap': num,
        'distance': round(dist_km, 2),
        'pace': pace,
        'elev': f"{'+' if elev >= 0 else ''}{elev}m",
        'hr': round(mean(hrs)) if hrs else None,
        'cad': round(mean(cads)) if cads else None,
        'dist_start': round(dist_start, 3),
        'dist_end': round(dist_start + dist_km, 3),
    }
    if seg_type:
        lap['type'] = seg_type
    return lap


def calculate_laps(points, lap_km=1.0):
    if len(points) < 2:
        return []
    cum = _cumulative_distances(points)
    laps, lap_start = [], 0
    for i in range(1, len(points)):
        if cum[i] - cum[lap_start] >= lap_km:
            seg_dist = cum[i] - cum[lap_start]
            laps.append(_lap_stats(points[lap_start:i + 1], len(laps) + 1,
                                   seg_dist, dist_start=cum[lap_start]))
            lap_start = i
    if lap_start < len(points) - 1:
        laps.append(_lap_stats(points[lap_start:], len(laps) + 1,
                               cum[-1] - cum[lap_start], dist_start=cum[lap_start]))
    return laps


def _build_laps_from_native(points, native_laps):
    """Slice trackpoints using native lap start_time boundaries and compute stats."""
    if not points or not native_laps:
        return []

    from datetime import datetime as _dt

    boundaries = []
    for lap in native_laps:
        st = lap.get('start_time')
        if st:
            try:
                t = _dt.fromisoformat(st.replace('Z', '+00:00'))
                boundaries.append((t, lap.get('type') or lap.get('intensity')))
            except (ValueError, TypeError):
                pass

    if not boundaries:
        return []

    boundaries.sort(key=lambda x: x[0])

    cum = _cumulative_distances(points)
    segments = []
    for i, (start_t, seg_type) in enumerate(boundaries):
        end_t = boundaries[i + 1][0] if i + 1 < len(boundaries) else None
        seg_pts = [p for p in points
                   if p['time'] >= start_t and (end_t is None or p['time'] < end_t)]
        if seg_pts:
            segments.append((seg_pts, seg_type))

    if not segments:
        return []

    result = []
    running_dist = 0.0
    for num, (seg_pts, seg_type) in enumerate(segments, start=1):
        seg_cum = _cumulative_distances(seg_pts)
        seg_dist = seg_cum[-1]
        result.append(_lap_stats(seg_pts, num, seg_dist, seg_type=seg_type,
                                 dist_start=running_dist))
        running_dist += seg_dist
    return result


def calculate_laps_custom(points, segments):
    if len(points) < 2 or not segments:
        return calculate_laps(points, 1.0)

    cum = _cumulative_distances(points)
    laps, pt_idx = [], 0

    for seg in segments:
        target = float(seg.get('distance', 1.0))
        seg_type = seg.get('type', 'Run')
        start_cum = cum[pt_idx]

        found = False
        for i in range(pt_idx + 1, len(points)):
            if cum[i] - start_cum >= target:
                seg_dist = cum[i] - start_cum
                laps.append(_lap_stats(points[pt_idx:i + 1], len(laps) + 1,
                                       seg_dist, seg_type, dist_start=start_cum))
                pt_idx = i
                found = True
                break
        if not found:
            remaining = cum[-1] - cum[pt_idx]
            if remaining > 0.01 and pt_idx < len(points) - 1:
                laps.append(_lap_stats(points[pt_idx:], len(laps) + 1,
                                       remaining, seg_type, dist_start=cum[pt_idx]))
                pt_idx = len(points) - 1
            break

    if pt_idx < len(points) - 1:
        remaining = cum[-1] - cum[pt_idx]
        if remaining > 0.01:
            laps.append(_lap_stats(points[pt_idx:], len(laps) + 1,
                                   remaining, 'Remaining', dist_start=cum[pt_idx]))
    return laps


# ── auto-detect segments ─────────────────────────────────────────────────────

def _pace_profile(points, window_m=100, sample_m=25):
    """Rolling pace (min/km) sampled every *sample_m* along the route."""
    cum = _cumulative_distances(points)
    total = cum[-1]
    if total < 0.2:
        return [], []

    wh = window_m / 1000 / 2
    step = sample_m / 1000

    dists, paces = [], []
    d = 0.0
    while d <= total:
        lo, hi = max(0, d - wh), min(total, d + wh)
        i_lo = bisect_left(cum, lo)
        i_hi = min(bisect_left(cum, hi), len(points) - 1)
        if i_hi > i_lo:
            seg_d = cum[i_hi] - cum[i_lo]
            seg_t = (points[i_hi]['time'] - points[i_lo]['time']).total_seconds()
            if seg_d > 0.005 and seg_t > 0:
                pace = min((seg_t / seg_d) / 60, 20)
                dists.append(d)
                paces.append(pace)
        d += step
    return dists, paces


def _moving_avg(vals, k=7):
    """Simple centred moving average."""
    out = []
    for i in range(len(vals)):
        lo = max(0, i - k // 2)
        hi = min(len(vals), i + k // 2 + 1)
        out.append(sum(vals[lo:hi]) / (hi - lo))
    return out


def _consolidate(segments):
    """Merge consecutive segments that share the same type."""
    if not segments:
        return segments
    merged = [dict(segments[0])]
    for s in segments[1:]:
        if s['type'] == merged[-1]['type']:
            merged[-1]['distance'] = round(merged[-1]['distance'] + s['distance'], 2)
        else:
            merged.append(dict(s))
    return merged


def auto_detect_segments(points, run_type):
    if run_type == 'easy':
        return []

    dists, paces = _pace_profile(points)
    if len(dists) < 20:
        return []

    smooth = _moving_avg(paces, k=7)

    ordered = sorted(smooth)
    n = len(ordered)
    p25 = ordered[int(n * 0.25)]
    p75 = ordered[int(n * 0.75)]

    if p75 - p25 < 0.5:
        return []

    threshold = (p25 + p75) / 2
    margin = (p75 - p25) * 0.10

    is_fast = smooth[0] < threshold
    labels = [is_fast]
    for p in smooth[1:]:
        if is_fast and p > threshold + margin:
            is_fast = False
        elif not is_fast and p < threshold - margin:
            is_fast = True
        labels.append(is_fast)

    raw = []
    seg_start = 0
    for i in range(1, len(labels)):
        if labels[i] != labels[seg_start]:
            raw.append({'fast': labels[seg_start],
                        'start': dists[seg_start], 'end': dists[i]})
            seg_start = i
    raw.append({'fast': labels[seg_start],
                'start': dists[seg_start], 'end': dists[-1]})

    MIN_KM = 0.08
    merged = []
    for seg in raw:
        length = seg['end'] - seg['start']
        if length < MIN_KM and merged:
            merged[-1]['end'] = seg['end']
        else:
            merged.append(dict(seg))

    if run_type == 'tempo':
        return _consolidate(_label_tempo(merged))
    elif run_type == 'interval':
        return _consolidate(_label_interval(merged))
    return []


def _label_tempo(segments):
    """Warm-up -> Tempo -> Cool-down"""
    result = []
    n = len(segments)
    first_fast = next((i for i, s in enumerate(segments) if s['fast']), n)
    last_fast  = next((i for i in range(n - 1, -1, -1) if segments[i]['fast']), -1)

    for i, seg in enumerate(segments):
        dist = round(seg['end'] - seg['start'], 2)
        if dist < 0.01:
            continue
        if i < first_fast:
            result.append({'type': 'Warm-up', 'distance': dist})
        elif i > last_fast:
            result.append({'type': 'Cool-down', 'distance': dist})
        elif seg['fast']:
            result.append({'type': 'Tempo', 'distance': dist})
        else:
            result.append({'type': 'Easy', 'distance': dist})
    return result


def _label_interval(segments):
    """Warm-up -> [ Interval / Rest ] ... -> Cool-down"""
    result = []
    n = len(segments)
    first_fast = next((i for i, s in enumerate(segments) if s['fast']), n)
    last_fast  = next((i for i in range(n - 1, -1, -1) if segments[i]['fast']), -1)

    for i, seg in enumerate(segments):
        dist = round(seg['end'] - seg['start'], 2)
        if dist < 0.01:
            continue
        if i < first_fast:
            result.append({'type': 'Warm-up', 'distance': dist})
        elif i > last_fast:
            result.append({'type': 'Cool-down', 'distance': dist})
        elif seg['fast']:
            result.append({'type': 'Interval', 'distance': dist})
        else:
            result.append({'type': 'Rest', 'distance': dist})
    return result
