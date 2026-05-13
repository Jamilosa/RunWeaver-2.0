"""Shared utility functions used across modules."""

from math import atan2, cos, radians, sin, sqrt
from pathlib import Path
from statistics import median


def _iso_utc(dt):
    """Serialize a datetime as ISO-8601 with UTC marker.
    SQLite strips timezone info, so naive datetimes are treated as UTC."""
    if dt is None:
        return None
    s = dt.isoformat()
    if '+' not in s and 'Z' not in s:
        s += 'Z'
    return s.replace('+00:00', 'Z')


def haversine(lat1, lon1, lat2, lon2):
    R = 6371
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return R * 2 * atan2(sqrt(a), sqrt(1 - a))


def _cumulative_distances(points):
    cum = [0.0]
    for i in range(1, len(points)):
        d = haversine(
            float(points[i - 1]['lat']), float(points[i - 1]['lon']),
            float(points[i]['lat']),     float(points[i]['lon']),
        )
        dt = (points[i]['time'] - points[i - 1]['time']).total_seconds()
        # GPS spike guard: > 12.5 m/s (45 km/h) in < 10s
        if dt > 0 and dt < 10 and (d * 1000) / dt > 12.5:
            d = 0.0
        cum.append(cum[-1] + d)
    return cum


def fmt_cadence(cad_val, halve=True):
    if not cad_val:
        return None
    c = int(cad_val)
    return str(c // 2) if halve else str(c)


def cadence_value(cad_val):
    if cad_val in (None, ''):
        return None
    try:
        value = float(cad_val)
    except (ValueError, TypeError):
        return None
    if value <= 0:
        return None
    return value


def infer_cadence_multiplier(points):
    """Infer a cadence scale so stats are shown as full spm.

    Some sources store running cadence as half-steps per minute, while others
    already store full spm. This keeps exports untouched and normalizes only
    analysis/display values.
    """
    samples = []
    for point in points:
        value = cadence_value(point.get('cadence') or point.get('cad'))
        if value is not None:
            samples.append(value)

    if len(samples) < 20:
        return 1.0

    samples.sort()
    med = median(samples)
    p15 = samples[int((len(samples) - 1) * 0.15)]
    p85 = samples[int((len(samples) - 1) * 0.85)]

    # Wrist-band exports commonly land around 70-100 when they need to be doubled.
    if med <= 100 and p85 <= 110:
        return 2.0

    # Rare sources can already be doubled relative to full running spm.
    if med >= 230 or p15 >= 210:
        return 0.5

    return 1.0


def normalized_cadence(cad_val, multiplier=1.0):
    value = cadence_value(cad_val)
    if value is None:
        return None
    normalized = int(round(value * multiplier))
    if normalized <= 0 or normalized > 250:
        return None
    return normalized


def detect_file_type(filename):
    return Path(filename).suffix.lower().lstrip('.')


def validate_points(points, require_gps=True):
    """Validate parsed points have usable data. Returns (ok, error_message)."""
    if not points:
        return False, 'File contains no trackpoints.'
    if len(points) < 2:
        return False, 'File has fewer than 2 trackpoints.'

    has_time = sum(1 for p in points if p.get('time'))
    if has_time < 2:
        return False, 'File has insufficient timestamp data.'

    if require_gps:
        gps_pts = [p for p in points if p.get('lat') and p.get('lon')]
        if len(gps_pts) < 2:
            return False, 'File has no GPS position data or too few GPS points.'
        try:
            for p in gps_pts[:5]:
                lat, lon = float(p['lat']), float(p['lon'])
                if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                    return False, f'File contains invalid GPS coordinates: lat={lat}, lon={lon}'
        except (ValueError, TypeError):
            return False, 'File contains non-numeric GPS coordinates.'

    times = sorted(p['time'] for p in points if p.get('time'))
    span = (times[-1] - times[0]).total_seconds() if len(times) >= 2 else 0
    if span <= 0:
        return False, 'File has zero or negative time span.'

    return True, None


def smooth_hr_points(points, median_window=5, average_window=9, max_gap_seconds=15):
    """Return a copy of points with lightly smoothed HR for export/display use.

    Uses a small median filter to remove isolated spikes, followed by a short
    moving average to reduce wrist-sensor jitter while preserving sustained peaks.
    """
    if not points:
        return []

    smoothed = [dict(p) for p in points]
    hr_values = []
    for p in points:
        raw = p.get('hr')
        if raw is None or raw == '':
            hr_values.append(None)
            continue
        try:
            value = int(raw)
        except (ValueError, TypeError):
            hr_values.append(None)
            continue
        if 30 <= value <= 230:
            hr_values.append(value)
        else:
            hr_values.append(None)

    if sum(v is not None for v in hr_values) < 5:
        return smoothed

    def _window_values(values, center, radius):
        center_time = points[center]['time']
        out = []
        lo = max(0, center - radius)
        hi = min(len(values), center + radius + 1)
        for idx in range(lo, hi):
            value = values[idx]
            if value is None:
                continue
            dt = abs((points[idx]['time'] - center_time).total_seconds())
            if dt <= max_gap_seconds:
                out.append(value)
        return out

    median_radius = max(0, median_window // 2)
    average_radius = max(0, average_window // 2)

    median_values = [None] * len(points)
    for idx, value in enumerate(hr_values):
        if value is None:
            continue
        window = _window_values(hr_values, idx, median_radius)
        median_values[idx] = round(median(window)) if window else value

    for idx, value in enumerate(hr_values):
        if value is None:
            continue
        window = _window_values(median_values, idx, average_radius)
        smooth_value = round(sum(window) / len(window)) if window else value
        smoothed[idx]['hr'] = str(smooth_value)

    return smoothed
