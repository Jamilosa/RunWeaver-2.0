"""GPX/TCX output generation and file preview summaries."""

import io
import xml.etree.ElementTree as ET
from bisect import bisect_left
from statistics import mean

from utils import haversine, _cumulative_distances


def create_merged_gpx(points, track_name):
    ET.register_namespace('', 'http://www.topografix.com/GPX/1/1')
    ET.register_namespace('ext', 'http://www.garmin.com/xmlschemas/ActivityExtension/v2')
    GPX = 'http://www.topografix.com/GPX/1/1'
    EXT = 'http://www.garmin.com/xmlschemas/ActivityExtension/v2'

    root = ET.Element('gpx', {'version': '1.1', 'creator': 'TCX Merge Web', 'xmlns': GPX})
    meta = ET.SubElement(root, 'metadata')
    ET.SubElement(meta, 'time').text = points[0]['time'].isoformat().replace('+00:00', 'Z')
    trk = ET.SubElement(root, 'trk')
    ET.SubElement(trk, 'name').text = track_name or 'Merged Run'
    ET.SubElement(trk, 'type').text = 'running'
    seg = ET.SubElement(trk, 'trkseg')

    for tp in points:
        lat_val = tp['lat']
        lon_val = tp['lon']
        # Skip points with no real GPS coordinates
        if lat_val is None or lon_val is None or str(lat_val) in ('None', '0', ''):
            lat_val = '0'
            lon_val = '0'
        pt = ET.SubElement(seg, 'trkpt', {'lat': str(lat_val), 'lon': str(lon_val)})
        ele_val = tp.get('ele')
        if ele_val is not None:
            try:
                ET.SubElement(pt, 'ele').text = str(float(ele_val))
            except (ValueError, TypeError):
                pass
        ET.SubElement(pt, 'time').text = tp['time'].isoformat().replace('+00:00', 'Z')
        has_ext = tp.get('hr') or tp.get('cad') or (tp.get('temp') is not None)
        if has_ext:
            ext = ET.SubElement(pt, 'extensions')
            tpe = ET.SubElement(ext, f'{{{EXT}}}TrackPointExtension')
            if tp.get('hr'):
                ET.SubElement(tpe, f'{{{EXT}}}hr').text = str(tp['hr'])
            if tp.get('cad'):
                ET.SubElement(tpe, f'{{{EXT}}}cad').text = str(tp['cad'])
            if tp.get('temp') is not None:
                ET.SubElement(tpe, f'{{{EXT}}}atemp').text = str(tp['temp'])

    tree = ET.ElementTree(root)
    ET.indent(tree, space='  ')
    buf = io.BytesIO()
    tree.write(buf, encoding='UTF-8', xml_declaration=True)
    return buf.getvalue().decode('utf-8')


def create_merged_tcx(points, laps, track_name):
    """Create a TCX file with <Lap> elements preserving workout structure."""
    TCX = 'http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2'
    ET.register_namespace('', TCX)

    root = ET.Element('TrainingCenterDatabase', {'xmlns': TCX})
    activities = ET.SubElement(root, 'Activities')
    activity = ET.SubElement(activities, 'Activity', {'Sport': 'Running'})
    ET.SubElement(activity, 'Id').text = points[0]['time'].isoformat().replace('+00:00', 'Z')

    cum = _cumulative_distances(points)

    for lap_info in laps:
        ds, de = lap_info['dist_start'], lap_info['dist_end']
        start_idx = bisect_left(cum, ds)
        end_idx = min(bisect_left(cum, de), len(points) - 1)
        lap_pts = points[start_idx:end_idx + 1]
        if not lap_pts:
            continue

        dur = (lap_pts[-1]['time'] - lap_pts[0]['time']).total_seconds()
        dist_m = lap_info['distance'] * 1000

        lap_el = ET.SubElement(activity, 'Lap',
            {'StartTime': lap_pts[0]['time'].isoformat().replace('+00:00', 'Z')})
        ET.SubElement(lap_el, 'TotalTimeSeconds').text = str(round(dur, 1))
        ET.SubElement(lap_el, 'DistanceMeters').text = str(round(dist_m, 1))
        ET.SubElement(lap_el, 'Calories').text = '0'

        hrs = [int(p['hr']) for p in lap_pts if p.get('hr')]
        if hrs:
            avg = ET.SubElement(lap_el, 'AverageHeartRateBpm')
            ET.SubElement(avg, 'Value').text = str(round(mean(hrs)))
            mx = ET.SubElement(lap_el, 'MaximumHeartRateBpm')
            ET.SubElement(mx, 'Value').text = str(max(hrs))

        ET.SubElement(lap_el, 'Intensity').text = 'Active'

        cads = [int(p['cad']) for p in lap_pts if p.get('cad')]
        if cads:
            ET.SubElement(lap_el, 'Cadence').text = str(round(mean(cads)))

        ET.SubElement(lap_el, 'TriggerMethod').text = 'Distance'

        track = ET.SubElement(lap_el, 'Track')
        for p in lap_pts:
            tp = ET.SubElement(track, 'Trackpoint')
            ET.SubElement(tp, 'Time').text = p['time'].isoformat().replace('+00:00', 'Z')
            if p.get('lat') and p.get('lon'):
                pos = ET.SubElement(tp, 'Position')
                ET.SubElement(pos, 'LatitudeDegrees').text = str(p['lat'])
                ET.SubElement(pos, 'LongitudeDegrees').text = str(p['lon'])
            if p.get('ele'):
                ET.SubElement(tp, 'AltitudeMeters').text = str(p['ele'])
            if p.get('hr'):
                hr_bpm = ET.SubElement(tp, 'HeartRateBpm')
                ET.SubElement(hr_bpm, 'Value').text = str(p['hr'])
            if p.get('cad'):
                ET.SubElement(tp, 'Cadence').text = str(p['cad'])

    tree = ET.ElementTree(root)
    ET.indent(tree, space='  ')
    buf = io.BytesIO()
    tree.write(buf, encoding='UTF-8', xml_declaration=True)
    return buf.getvalue().decode('utf-8')


def _file_summary(points, name=None):
    """Build a compact summary dict for a parsed file."""
    if not points:
        return {'error': 'No trackpoints found'}

    valid = [p for p in points if p.get('lat') and p.get('lon')]
    if valid:
        dist = sum(
            haversine(float(valid[i - 1]['lat']), float(valid[i - 1]['lon']),
                      float(valid[i]['lat']),     float(valid[i]['lon']))
            for i in range(1, len(valid))
        )
    elif points[-1].get('dist_m') is not None:
        dist = points[-1]['dist_m'] / 1000
    else:
        dist = 0

    start, end = points[0]['time'], points[-1]['time']
    dur = (end - start).total_seconds()
    h, rem = divmod(int(dur), 3600)
    m, s = divmod(rem, 60)

    return {
        'distance': round(dist, 2),
        'start_time': start.strftime('%H:%M:%S'),
        'end_time': end.strftime('%H:%M:%S'),
        'duration': f"{h}h {m:02d}m {s:02d}s" if h else f"{m}m {s:02d}s",
        'trackpoints': len(points),
        'has_hr': any(p.get('hr') for p in points),
        'has_cadence': any(p.get('cad') for p in points),
        'has_temp': any(p.get('temp') is not None for p in points),
        'name': name,
    }
