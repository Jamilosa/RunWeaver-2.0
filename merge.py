"""File merging — overlap checking, classification, and data merge."""

from bisect import bisect_left
from datetime import timedelta

from utils import fmt_cadence


def check_time_overlap(pts_a, pts_b):
    if not pts_a or not pts_b:
        return {'has_overlap': False, 'message': 'One or both files contain no trackpoints.'}

    a_s, a_e = pts_a[0]['time'], pts_a[-1]['time']
    b_s, b_e = pts_b[0]['time'], pts_b[-1]['time']

    o_start = max(a_s, b_s)
    o_end = min(a_e, b_e)

    if o_start >= o_end:
        return {
            'has_overlap': False,
            'message': (
                f'No time overlap. '
                f'File 1: {a_s.strftime("%H:%M:%S")}\u2013{a_e.strftime("%H:%M:%S")}, '
                f'File 2: {b_s.strftime("%H:%M:%S")}\u2013{b_e.strftime("%H:%M:%S")}'
            ),
        }
    pct = (o_end - o_start).total_seconds() / max(
        (a_e - a_s).total_seconds(), (b_e - b_s).total_seconds(), 1
    ) * 100
    return {'has_overlap': True, 'overlap_pct': round(pct, 1)}


def classify_files(pts1, pts2):
    """Main file = shorter time span (Strava). Sensor file = longer (fitness band)."""
    dur1 = (pts1[-1]['time'] - pts1[0]['time']).total_seconds() if len(pts1) >= 2 else 0
    dur2 = (pts2[-1]['time'] - pts2[0]['time']).total_seconds() if len(pts2) >= 2 else 0
    return (pts1, pts2) if dur1 <= dur2 else (pts2, pts1)


def merge_data(main_points, sensor_points, halve_cadence=True):
    """Merge sensor data (HR, cadence, temp) into the main file's GPS skeleton."""
    sensor_by_time = {p['time']: p for p in sensor_points}
    sensor_ts = sorted(sensor_by_time)
    merged = []

    for mp in main_points:
        point = dict(mp)
        point.setdefault('hr', None)
        point.setdefault('cad', None)
        point.setdefault('temp', None)

        if sensor_ts:
            idx = bisect_left(sensor_ts, mp['time'])
            candidates = []
            if idx > 0:
                candidates.append(sensor_ts[idx - 1])
            if idx < len(sensor_ts):
                candidates.append(sensor_ts[idx])
            closest = min(candidates, key=lambda t: abs((t - mp['time']).total_seconds()))
            diff = abs((closest - mp['time']).total_seconds())

            if diff <= 5:
                sp = sensor_by_time[closest]
                if not point['hr'] and sp.get('hr'):
                    point['hr'] = sp['hr']
                if not point['cad'] and sp.get('cad'):
                    point['cad'] = fmt_cadence(sp['cad'], halve_cadence)
                if point['temp'] is None and sp.get('temp') is not None:
                    point['temp'] = sp['temp']

        merged.append(point)
    return merged


def points_to_trackpoints(points, halve_cadence=True):
    """Convert raw parsed points to trackpoints with GPS."""
    return [
        {
            'time': p['time'], 'lat': p['lat'], 'lon': p['lon'],
            'ele': p.get('ele'),
            'hr': p.get('hr'),
            'cad': fmt_cadence(p.get('cad'), halve_cadence),
            'temp': p.get('temp'),
        }
        for p in points
        if p.get('lat') is not None and p.get('lon') is not None
    ]
