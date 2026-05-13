"""Activity statistics — overview calculation and graph data building."""

from statistics import mean

from analysis import _moving_time_seconds, _has_valid_hr
from utils import _cumulative_distances, infer_cadence_multiplier, normalized_cadence


def calculate_overview(points):
    if not points:
        return {}
    cum = _cumulative_distances(points)
    total_dist = cum[-1]
    wall_dur = (points[-1]['time'] - points[0]['time']).total_seconds()
    moving_dur = _moving_time_seconds(points, pause_threshold=60)
    # Use moving time for pace calculation, wall time for display
    dur = moving_dur if moving_dur > 0 else wall_dur
    h, rem = divmod(int(dur), 3600)
    m, s = divmod(rem, 60)
    if total_dist > 0 and dur > 0:
        ps = dur / total_dist
        avg_pace = f"{int(ps // 60)}:{int(ps % 60):02d}/km"
    else:
        avg_pace = '--'

    # HR: filter out unreliable values (< 30 or > 230)
    hrs = []
    has_hr = _has_valid_hr(points)
    if has_hr:
        for p in points:
            if p.get('hr'):
                try:
                    v = int(p['hr'])
                    if 30 <= v <= 230:
                        hrs.append(v)
                except (ValueError, TypeError):
                    pass
    # Cadence: filter 0 values (sensor drop)
    cadence_multiplier = infer_cadence_multiplier(points)
    cads = []
    for p in points:
        v = normalized_cadence(p.get('cadence') or p.get('cad'), cadence_multiplier)
        if v is not None:
            cads.append(v)
    eles = []
    for p in points:
        if p.get('ele') is not None:
            try:
                eles.append(float(p['ele']))
            except (ValueError, TypeError):
                pass
    temps = [p['temp'] for p in points if p.get('temp') is not None]
    speeds = []
    for p in points:
        if p.get('speed') is not None:
            try:
                speeds.append(float(p['speed']))
            except (ValueError, TypeError):
                pass
    powers = []
    for p in points:
        if p.get('power') is not None:
            try:
                powers.append(float(p['power']))
            except (ValueError, TypeError):
                pass
    stride_lengths = []
    for p in points:
        if p.get('stride_length') is not None:
            try:
                stride_lengths.append(float(p['stride_length']))
            except (ValueError, TypeError):
                pass
    vert_osc = []
    for p in points:
        if p.get('vertical_oscillation') is not None:
            try:
                vert_osc.append(float(p['vertical_oscillation']))
            except (ValueError, TypeError):
                pass
    gct = []
    for p in points:
        if p.get('ground_contact_time') is not None:
            try:
                gct.append(float(p['ground_contact_time']))
            except (ValueError, TypeError):
                pass

    gain = 0
    loss = 0
    if len(eles) > 1:
        for i in range(1, len(eles)):
            d = eles[i] - eles[i - 1]
            if d > 0:
                gain += d
            else:
                loss += abs(d)

    avg_speed_kmh = None
    max_speed_kmh = None
    if speeds:
        avg_speed_kmh = round(mean(speeds) * 3.6, 2)
        max_speed_kmh = round(max(speeds) * 3.6, 2)
    elif total_dist > 0 and dur > 0:
        avg_speed_kmh = round(total_dist / (dur / 3600), 2)

    sport = None
    for p in points:
        if p.get('sport'):
            sport = p['sport']
            break

    result = {
        'distance': round(total_dist, 2),
        'duration': f"{h}h {m:02d}m {s:02d}s" if h else f"{m}m {s:02d}s",
        'avg_pace': avg_pace,
        'avg_hr': round(mean(hrs)) if hrs else None,
        'max_hr': max(hrs) if hrs else None,
        'min_hr': min(hrs) if hrs else None,
        'elevation_gain': round(gain, 1),
        'elevation_loss': round(loss, 1),
        'max_elevation': round(max(eles), 1) if eles else None,
        'min_elevation': round(min(eles), 1) if eles else None,
        'avg_cad': round(mean(cads)) if cads else None,
        'max_cad': max(cads) if cads else None,
        'trackpoints': len(points),
        'avg_speed': avg_speed_kmh,
        'max_speed': max_speed_kmh,
        'sport_type': sport,
    }
    if temps:
        result['avg_temp'] = round(mean(temps), 1)
    if powers:
        result['avg_power'] = round(mean(powers), 1)
        result['max_power'] = round(max(powers), 1)
    if stride_lengths:
        result['avg_stride_length'] = round(mean(stride_lengths) / 1000, 2)
    if vert_osc:
        result['avg_vertical_oscillation'] = round(mean(vert_osc), 1)
    if gct:
        result['avg_ground_contact_time'] = round(mean(gct), 1)
    return result


def build_graph_data(points):
    if len(points) < 2:
        return {'labels': [], 'pace': [], 'hr': [], 'elevation': [],
                'cadence': [], 'temperature': []}
    cum = _cumulative_distances(points)
    step = max(1, len(points) // 300)
    cadence_multiplier = infer_cadence_multiplier(points)
    labels, paces, hrs, elevs, cads, temps = [], [], [], [], [], []
    for i in range(0, len(points), step):
        labels.append(round(cum[i], 2))
        try:
            elevs.append(float(points[i]['ele']) if points[i].get('ele') is not None else None)
        except (ValueError, TypeError):
            elevs.append(None)
        try:
            hrs.append(int(points[i]['hr']) if points[i].get('hr') else None)
        except (ValueError, TypeError):
            hrs.append(None)
        cads.append(normalized_cadence(points[i].get('cadence') or points[i].get('cad'), cadence_multiplier))
        temps.append(points[i].get('temp'))
        w = min(step * 2, 60)
        si, ei = max(0, i - w), min(len(points) - 1, i + w)
        d = cum[ei] - cum[si]
        t = (points[ei]['time'] - points[si]['time']).total_seconds()
        if d > 0.005 and t > 0:
            p = (t / d) / 60
            paces.append(round(p, 2) if p < 15 else None)
        else:
            paces.append(None)
    return {'labels': labels, 'pace': paces, 'hr': hrs, 'elevation': elevs,
            'cadence': cads, 'temperature': temps}
