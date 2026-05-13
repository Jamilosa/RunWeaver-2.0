"""File parsers for GPX, TCX, and FIT formats."""

import io
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from utils import detect_file_type

try:
    from fitparse import FitFile
    HAS_FIT = True
except ImportError:
    HAS_FIT = False


def parse_gpx(content: bytes):
    root = ET.fromstring(content)
    ns_uri = root.tag.split('}')[0][1:] if '}' in root.tag else ''
    ns = {'ns': ns_uri}

    track_name = None
    el = root.find('.//ns:name', ns)
    if el is not None:
        track_name = el.text

    points = []
    for pt in root.findall('.//ns:trkpt', ns):
        time_el = pt.find('ns:time', ns)
        if time_el is None:
            continue
        try:
            t = datetime.fromisoformat(time_el.text.replace('Z', '+00:00'))
        except ValueError:
            continue
        ele_el = pt.find('ns:ele', ns)
        ele_val = None
        if ele_el is not None and ele_el.text:
            try:
                ele_val = float(ele_el.text)
            except (ValueError, TypeError):
                pass
        point = {
            'time': t,
            'lat': pt.attrib.get('lat', '0'),
            'lon': pt.attrib.get('lon', '0'),
            'ele': ele_val,
        }

        for ext_el in pt.findall('ns:extensions', ns):
            for child in ext_el:
                for sub in ([child] + list(child)):
                    tag = sub.tag.split('}')[-1] if '}' in sub.tag else sub.tag
                    if tag == 'atemp' and sub.text:
                        try:
                            point['temp'] = float(sub.text)
                        except ValueError:
                            pass
                    elif tag == 'hr' and sub.text and not point.get('hr'):
                        point['hr'] = sub.text
                    elif tag == 'cad' and sub.text and not point.get('cad'):
                        point['cad'] = sub.text
                    elif tag == 'speed' and sub.text and not point.get('speed'):
                        try:
                            point['speed'] = float(sub.text)
                        except ValueError:
                            pass
                    elif tag == 'power' and sub.text and not point.get('power'):
                        try:
                            point['power'] = float(sub.text)
                        except ValueError:
                            pass

        points.append(point)
    return points, track_name


def parse_tcx(content: bytes):
    root = ET.fromstring(content)
    ns_uri = root.tag.split('}')[0][1:] if '}' in root.tag else ''
    ns = {'ns': ns_uri}

    sport = None
    act_el = root.find('.//ns:Activity', ns)
    if act_el is not None:
        sport = act_el.attrib.get('Sport')

    track_name = None
    id_el = root.find('.//ns:Activity/ns:Id', ns)
    if id_el is not None and id_el.text:
        track_name = id_el.text
    notes_el = root.find('.//ns:Activity/ns:Notes', ns)
    if notes_el is not None and notes_el.text:
        track_name = notes_el.text

    native_laps = []
    for lap_el in root.findall('.//ns:Activity/ns:Lap', ns):
        start_time_str = lap_el.attrib.get('StartTime')
        if start_time_str:
            try:
                lap_entry = {'start_time': start_time_str}
                notes_el = lap_el.find('ns:Notes', ns)
                if notes_el is not None and notes_el.text:
                    lap_entry['type'] = notes_el.text
                intensity_el = lap_el.find('ns:Intensity', ns)
                if intensity_el is not None and intensity_el.text:
                    lap_entry['intensity'] = intensity_el.text
                native_laps.append(lap_entry)
            except Exception:
                pass

    points = []
    for tp in root.findall('.//ns:Trackpoint', ns):
        time_el = tp.find('ns:Time', ns)
        if time_el is None:
            continue
        try:
            t = datetime.fromisoformat(time_el.text.replace('Z', '+00:00'))
        except ValueError:
            continue

        lat = lon = None
        pos = tp.find('ns:Position', ns)
        if pos is not None:
            lat_el = pos.find('ns:LatitudeDegrees', ns)
            lon_el = pos.find('ns:LongitudeDegrees', ns)
            if lat_el is not None and lon_el is not None:
                lat, lon = lat_el.text, lon_el.text

        alt_el = tp.find('ns:AltitudeMeters', ns)
        dist_el = tp.find('ns:DistanceMeters', ns)
        hr_el = tp.find('.//ns:HeartRateBpm/ns:Value', ns)

        cadence = None
        cad_el = tp.find('ns:Cadence', ns)
        if cad_el is not None:
            val_el = cad_el.find('ns:Value', ns)
            cadence = val_el.text if val_el is not None else cad_el.text

        point = {
            'time': t,
            'lat': lat, 'lon': lon,
            'ele': alt_el.text if alt_el is not None else None,
            'dist_m': float(dist_el.text) if dist_el is not None else None,
            'hr': hr_el.text if hr_el is not None else None,
            'cad': cadence,
        }

        for ext_el in tp.findall('ns:Extensions', ns):
            for child in ext_el:
                for sub in ([child] + list(child)):
                    tag = sub.tag.split('}')[-1] if '}' in sub.tag else sub.tag
                    if tag == 'Speed' and sub.text and not point.get('speed'):
                        try:
                            point['speed'] = float(sub.text)
                        except ValueError:
                            pass
                    elif tag == 'Watts' and sub.text and not point.get('power'):
                        try:
                            point['power'] = float(sub.text)
                        except ValueError:
                            pass
                    elif tag == 'RunCadence' and sub.text and not point.get('cad'):
                        point['cad'] = sub.text

        if sport:
            point['sport'] = sport

        points.append(point)
    return points, track_name, native_laps


def parse_fit(content: bytes):
    """Parse a FIT file. Requires the fitparse library."""
    if not HAS_FIT:
        raise ImportError('FIT file support requires: pip install fitparse')

    fitfile = FitFile(io.BytesIO(content))

    sport = None
    for msg in fitfile.get_messages('session'):
        for data in msg:
            if data.name == 'sport' and data.value is not None:
                sport = str(data.value)
                break
        if sport:
            break

    native_laps = []
    for lap_msg in fitfile.get_messages('lap'):
        lap_entry = {}
        for data in lap_msg:
            if data.name == 'start_time' and data.value is not None:
                t = data.value
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                lap_entry['start_time'] = t.isoformat()
            elif data.name == 'timestamp' and data.value is not None:
                t = data.value
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                lap_entry['end_time'] = t.isoformat()
            elif data.name == 'lap_trigger' and data.value is not None:
                lap_entry['trigger'] = str(data.value)
            elif data.name == 'event_type' and data.value is not None:
                lap_entry['type'] = str(data.value)
        if lap_entry.get('start_time'):
            native_laps.append(lap_entry)

    points = []
    for record in fitfile.get_messages('record'):
        point = {}
        for data in record:
            if data.name == 'timestamp':
                t = data.value
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                point['time'] = t
            elif data.name == 'position_lat' and data.value is not None:
                point['lat'] = str(data.value * (180.0 / 2**31))
            elif data.name == 'position_long' and data.value is not None:
                point['lon'] = str(data.value * (180.0 / 2**31))
            elif data.name == 'enhanced_altitude' and data.value is not None:
                point['ele'] = str(data.value)
            elif data.name == 'altitude' and data.value is not None and 'ele' not in point:
                point['ele'] = str(data.value)
            elif data.name == 'heart_rate' and data.value is not None:
                point['hr'] = str(data.value)
            elif data.name in ('cadence', 'running_cadence', 'enhanced_running_cadence') and data.value is not None:
                point['cad'] = float(data.value)
            elif data.name == 'fractional_cadence' and data.value is not None:
                point['_frac_cad'] = float(data.value)
            elif data.name == 'temperature' and data.value is not None:
                point['temp'] = data.value
            elif data.name == 'distance' and data.value is not None:
                point['dist_m'] = data.value
            elif data.name in ('enhanced_speed', 'speed') and data.value is not None:
                if 'speed' not in point:
                    point['speed'] = float(data.value)
            elif data.name == 'power' and data.value is not None:
                point['power'] = float(data.value)
            elif data.name == 'vertical_oscillation' and data.value is not None:
                point['vertical_oscillation'] = float(data.value)
            elif data.name in ('ground_contact_time', 'stance_time') and data.value is not None:
                if 'ground_contact_time' not in point:
                    point['ground_contact_time'] = float(data.value)
            elif data.name == 'step_length' and data.value is not None:
                point['stride_length'] = float(data.value)
        if point.get('cad') is not None:
            if point.get('_frac_cad') is not None:
                point['cad'] = str(round(float(point['cad']) + float(point['_frac_cad']), 1))
            else:
                point['cad'] = str(point['cad'])
        point.pop('_frac_cad', None)

        if sport:
            point['sport'] = sport
        if 'time' in point:
            points.append(point)
    return points, native_laps


def parse_file(content: bytes, filename: str):
    """Parse any supported file type. Returns (points, track_name, native_laps)."""
    ftype = detect_file_type(filename)
    if ftype == 'gpx':
        points, name = parse_gpx(content)
        return points, name, []
    elif ftype == 'tcx':
        return parse_tcx(content)
    elif ftype == 'fit':
        points, laps = parse_fit(content)
        return points, None, laps
    raise ValueError(f'Unsupported file type: .{ftype}')
