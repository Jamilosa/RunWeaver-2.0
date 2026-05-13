#!/usr/bin/env python3
"""
Merge fitness tracker data from GPX (GPS) and TCX (HR/Cadence) files.

Usage:
    python run-merge.py file1 file2 [output_name]

Examples:
    python run-merge.py BAND_RUN51.tcx STRAVA_RUN51.gpx "Run #51: Interval Run"
    python run-merge.py STRAVA_RUN51.gpx BAND_RUN51.tcx
"""

import xml.etree.ElementTree as ET
from datetime import datetime
import sys
import re
from pathlib import Path
from statistics import mean, stdev


def sanitize_filename(text):
    """Remove special characters from filename, keep spaces."""
    return re.sub(r'[<>:"/\\|?*]', '', text).strip()


def build_output_path(source_file, output_name):
    """Write output next to the source data so cwd does not matter."""
    source_path = Path(source_file).resolve()
    safe_name = sanitize_filename(output_name) or generate_default_filename()
    output_path = source_path.with_name(f"{safe_name}.gpx")
    if output_path == source_path:
        output_path = source_path.with_name(f"{safe_name} merged.gpx")
    return output_path


def calculate_distance(points):
    """Rough distance calculation using Haversine formula (in km)."""
    from math import radians, sin, cos, sqrt, atan2
    
    if len(points) < 2:
        return 0
    
    total_distance = 0
    for i in range(len(points) - 1):
        lat1, lon1 = float(points[i]['lat']), float(points[i]['lon'])
        lat2, lon2 = float(points[i+1]['lat']), float(points[i+1]['lon'])
        
        R = 6371  # Earth radius in km
        dlat = radians(lat2 - lat1)
        dlon = radians(lon2 - lon1)
        
        a = sin(dlat/2)**2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon/2)**2
        c = 2 * atan2(sqrt(a), sqrt(1-a))
        distance = R * c
        total_distance += distance
    
    return total_distance


def print_stats(points):
    """Display statistics about the merged data."""
    if not points:
        return
    
    times = [p['time'] for p in points]
    durations_seconds = (times[-1] - times[0]).total_seconds()
    hours = int(durations_seconds // 3600)
    minutes = int((durations_seconds % 3600) // 60)
    seconds = int(durations_seconds % 60)
    
    # HR stats
    hrs = [int(p['hr']) for p in points if p.get('hr')]
    
    # Cadence stats
    cads = [int(p['cad']) for p in points if p.get('cad')]
    
    # Elevation stats
    eles = [float(p['ele']) for p in points if p.get('ele')]
    
    # Distance
    distance = calculate_distance(points)
    
    print("=" * 60)
    print("MERGED DATA STATISTICS")
    print("=" * 60)
    
    print(f"\n⏱️  TIME & DISTANCE:")
    print(f"   Duration:        {hours}h {minutes}m {seconds}s")
    print(f"   Trackpoints:     {len(points):,}")
    print(f"   Distance:        {distance:.2f} km (estimated)")
    
    if hrs:
        print(f"\n❤️  HEART RATE (bpm):")
        print(f"   Count:           {len(hrs):,} readings")
        print(f"   Min:             {min(hrs)} bpm")
        print(f"   Max:             {max(hrs)} bpm")
        print(f"   Average:         {mean(hrs):.1f} bpm")
        if len(hrs) > 1:
            print(f"   Std Dev:         {stdev(hrs):.1f} bpm")
    
    if cads:
        print(f"\n👟 CADENCE (steps/min):")
        print(f"   Count:           {len(cads):,} readings")
        print(f"   Min:             {min(cads)} spm")
        print(f"   Max:             {max(cads)} spm")
        print(f"   Average:         {mean(cads):.1f} spm")
        if len(cads) > 1:
            print(f"   Std Dev:         {stdev(cads):.1f} spm")
    
    if eles:
        min_ele = min(eles)
        max_ele = max(eles)
        elevation_gain = 0
        for i in range(len(eles) - 1):
            diff = eles[i+1] - eles[i]
            if diff > 0:
                elevation_gain += diff
        
        print(f"\n⛰️  ELEVATION (meters):")
        print(f"   Min:             {min_ele:.1f} m")
        print(f"   Max:             {max_ele:.1f} m")
        print(f"   Elevation Gain:  {elevation_gain:.1f} m")
    
    print("\n" + "=" * 60)


def parse_gpx(file_path):
    """Parses a GPX file and extracts track points."""
    try:
        tree = ET.parse(file_path)
        root = tree.getroot()
        points = []
        track_name = None
        
        # GPX namespaces can vary
        ns = {'gpx': root.tag.split('}')[0][1:] if '}' in root.tag else ''}
        
        # Extract track name
        name_el = root.find('.//gpx:name', ns)
        if name_el is not None:
            track_name = name_el.text
        
        for trkpt in root.findall('.//gpx:trkpt', ns):
            time_el = trkpt.find('gpx:time', ns)
            ele_el = trkpt.find('gpx:ele', ns)
            
            if time_el is None:
                continue
                
            time_str = time_el.text
            try:
                time = datetime.fromisoformat(time_str.replace('Z', '+00:00'))
            except ValueError as e:
                print(f"  ⚠️  Warning: Could not parse timestamp '{time_str}': {e}")
                continue
            
            points.append({
                'time': time,
                'lat': trkpt.attrib.get('lat', '0'),
                'lon': trkpt.attrib.get('lon', '0'),
                'ele': ele_el.text if ele_el is not None else '0'
            })
        
        return points, track_name
    except ET.ParseError as e:
        print(f"[ERROR] Error parsing GPX file: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] Unexpected error reading GPX file: {e}")
        sys.exit(1)


def parse_band_tcx(file_path):
    """
    Parses a TCX file from a fitness band and extracts sensor data (HR, Cadence)
    into a dictionary mapped by timestamp for efficient lookup.
    """
    try:
        tree = ET.parse(file_path)
        root = tree.getroot()
        sensor_data = {}
        
        # TCX namespaces
        ns = {'tcx': root.tag.split('}')[0][1:] if '}' in root.tag else ''}
        
        for trkpt in root.findall('.//tcx:Trackpoint', ns):
            time_el = trkpt.find('tcx:Time', ns)
            if time_el is None:
                continue
                
            time_str = time_el.text
            try:
                time = datetime.fromisoformat(time_str.replace('Z', '+00:00'))
            except ValueError as e:
                print(f"  ⚠️  Warning: Could not parse timestamp '{time_str}': {e}")
                continue
            
            hr_el = trkpt.find('.//tcx:HeartRateBpm/tcx:Value', ns)
            cad_el = trkpt.find('.//tcx:Cadence/tcx:Value', ns)

            sensor_data[time] = {
                'hr': hr_el.text if hr_el is not None else None,
                'cad': cad_el.text if cad_el is not None else None
            }
        
        return sensor_data
    except ET.ParseError as e:
        print(f"❌ Error parsing TCX file: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Unexpected error reading TCX file: {e}")
        sys.exit(1)


def merge_data(strava_points, band_sensor_data):
    """
    Merges Strava track points with band sensor data based on the closest timestamp.
    """
    merged_points = []
    
    # For faster lookups, get a sorted list of band timestamps
    band_timestamps = sorted(band_sensor_data.keys())
    
    if not band_timestamps:
        print("  ❌ Error: No sensor data found in TCX file")
        sys.exit(1)
    
    matches_found = 0
    cadence_found = 0
    hr_found = 0
    
    for strava_point in strava_points:
        strava_time = strava_point['time']
        
        # Find the closest timestamp in the band data
        closest_time = min(band_timestamps, key=lambda t: abs((t - strava_time).total_seconds()))

        # Get the sensor data for that closest time
        sensors = band_sensor_data.get(closest_time, {})

        # Only merge if the time difference is within a reasonable threshold (5 seconds)
        time_diff = abs((closest_time - strava_time).total_seconds())
        if time_diff <= 5:
            strava_point['hr'] = sensors.get('hr')
            # Band records cadence per foot, divide by 2 for total cadence
            cadence = sensors.get('cad')
            if cadence:
                strava_point['cad'] = str(int(cadence) // 2)
            else:
                strava_point['cad'] = None
            matches_found += 1
            if sensors.get('hr'):
                hr_found += 1
            if cadence:
                cadence_found += 1
        else:
            strava_point['hr'] = None
            strava_point['cad'] = None
            
        merged_points.append(strava_point)
    
    print(f"  Matched:         {matches_found:,} / {len(strava_points):,} points ({100*matches_found/len(strava_points):.1f}%)")
    print(f"  HR data:         {hr_found:,} readings")
    print(f"  Cadence data:    {cadence_found:,} readings")
    
    return merged_points


def create_gpx(points, track_name, output_path):
    """Creates a GPX file from the merged track points with Garmin extensions."""
    try:
        # Register namespaces to avoid ns0, ns1 prefixes
        ET.register_namespace('', 'http://www.topografix.com/GPX/1/1')
        ET.register_namespace('xsi', 'http://www.w3.org/2001/XMLSchema-instance')
        ET.register_namespace('ext', 'http://www.garmin.com/xmlschemas/ActivityExtension/v2')

        GPX_NS = 'http://www.topografix.com/GPX/1/1'
        EXT_NS = 'http://www.garmin.com/xmlschemas/ActivityExtension/v2'
        XSI_NS = 'http://www.w3.org/2001/XMLSchema-instance'
        
        # Create root GPX element
        gpx_root = ET.Element('gpx', {
            'version': '1.1',
            'creator': 'Merged Run Data',
            'xmlns': GPX_NS,
            f'{{{XSI_NS}}}schemaLocation': 'http://www.topografix.com/GPX/1/1 http://www.topografix.com/GPX/1/1/gpx.xsd'
        })
        
        # Add metadata
        metadata = ET.SubElement(gpx_root, 'metadata')
        time_el = ET.SubElement(metadata, 'time')
        time_el.text = points[0]['time'].isoformat().replace('+00:00', 'Z') if points else datetime.now().isoformat() + 'Z'
        
        # Add track
        trk = ET.SubElement(gpx_root, 'trk')
        name = ET.SubElement(trk, 'name')
        name.text = track_name if track_name else "Merged Run Data"
        
        track_type = ET.SubElement(trk, 'type')
        track_type.text = 'running'
        
        trkseg = ET.SubElement(trk, 'trkseg')
        
        # Add trackpoints with extensions
        for tp in points:
            trkpt = ET.SubElement(trkseg, 'trkpt', {
                'lat': tp['lat'],
                'lon': tp['lon']
            })
            
            # Add standard GPX elements
            ele = ET.SubElement(trkpt, 'ele')
            ele.text = tp['ele']
            
            time = ET.SubElement(trkpt, 'time')
            time.text = tp['time'].isoformat().replace('+00:00', 'Z')
            
            # Add extensions for HR and cadence
            if tp.get('hr') or tp.get('cad'):
                extensions = ET.SubElement(trkpt, 'extensions')
                ET.SubElement(extensions, f'{{{EXT_NS}}}TrackPointExtension')
                tpe = extensions.find(f'{{{EXT_NS}}}TrackPointExtension')
                
                if tp.get('hr'):
                    hr = ET.SubElement(tpe, f'{{{EXT_NS}}}hr')
                    hr.text = tp['hr']
                
                if tp.get('cad'):
                    cad = ET.SubElement(tpe, f'{{{EXT_NS}}}cad')
                    cad.text = tp['cad']
        
        # Write GPX file
        gpx_tree = ET.ElementTree(gpx_root)
        ET.indent(gpx_tree, space=" ")
        gpx_tree.write(output_path, encoding='UTF-8', xml_declaration=True)
        
    except Exception as e:
        print(f"❌ Error creating GPX file: {e}")
        sys.exit(1)


def generate_default_filename():
    """Generate default output filename based on current date."""
    today = datetime.now()
    return today.strftime("%b-%d-%Y Run")


def main():
    if len(sys.argv) < 3:
        print("Usage: python run-merge.py file1 file2 [output_name] [--offset MINUTES]")
        print("\nFiles can be in any order (TCX and GPX auto-detected by extension)")
        print("Offset is applied after sensor matching and final merge.")
        print("\nExamples:")
        print("  python run-merge.py BAND_RUN51.tcx STRAVA_RUN51.gpx \"Run #51: Interval Run\"")
        print("  python run-merge.py STRAVA_RUN51.gpx BAND_RUN51.tcx")
        print("  python run-merge.py BAND_RUN51.tcx STRAVA_RUN51.gpx --offset -1")
        sys.exit(1)
    
    file1 = sys.argv[1]
    file2 = sys.argv[2]
    output_name = None
    time_offset_minutes = 4
    
    # Parse optional arguments - process flags first
    i = 3
    while i < len(sys.argv):
        if sys.argv[i] == '--offset' and i + 1 < len(sys.argv):
            try:
                time_offset_minutes = int(sys.argv[i + 1])
                i += 2
            except ValueError:
                print(f"[ERROR] Invalid offset value: {sys.argv[i + 1]}")
                sys.exit(1)
        elif not sys.argv[i].startswith('--'):
            # Non-flag argument is the output name
            if not output_name:
                output_name = sys.argv[i]
            i += 1
        else:
            i += 1
    
    # Validate input files exist
    if not Path(file1).exists():
        print(f"❌ Error: File not found: {file1}")
        sys.exit(1)
    
    if not Path(file2).exists():
        print(f"❌ Error: File not found: {file2}")
        sys.exit(1)
    
    # Detect file types by extension
    file1_ext = Path(file1).suffix.lower()
    file2_ext = Path(file2).suffix.lower()
    
    # Assign TCX and GPX based on extension
    tcx_file = None
    gpx_file = None
    
    if file1_ext == '.tcx' and file2_ext == '.gpx':
        tcx_file, gpx_file = file1, file2
    elif file1_ext == '.gpx' and file2_ext == '.tcx':
        tcx_file, gpx_file = file2, file1
    else:
        print(f"❌ Error: Expected one TCX file and one GPX file")
        print(f"   File 1: {file1} ({file1_ext})")
        print(f"   File 2: {file2} ({file2_ext})")
        sys.exit(1)
    
    print(f"\n[INPUT FILES]")
    print(f"   TCX (HR/Cadence): {tcx_file}")
    print(f"   GPX (GPS):        {gpx_file}")
    print()
    
    # Parse files
    print(f"[PARSING] GPX file...")
    gpx_points, track_name = parse_gpx(gpx_file)
    print(f"   Found {len(gpx_points):,} trackpoints")
    
    print(f"[PARSING] TCX file...")
    tcx_sensor_data = parse_band_tcx(tcx_file)
    print(f"   Found {len(tcx_sensor_data):,} sensor readings")
    print()
    
    # Merge data
    print(f"[MERGING] data...")
    merged_points = merge_data(gpx_points, tcx_sensor_data)
    print()
    
    # Apply time offset if specified
    if time_offset_minutes != 0:
        print(f"[OFFSET] Applying {time_offset_minutes:+d} minute offset to timestamps...")
        from datetime import timedelta
        offset = timedelta(minutes=time_offset_minutes)
        for point in merged_points:
            point['time'] = point['time'] + offset
        print(f"   All timestamps shifted by {time_offset_minutes:+d} minutes")
        print()
    
    # Display statistics
    print_stats(merged_points)
    
    # Determine output filename
    if output_name:
        output_file = build_output_path(gpx_file, output_name)
    else:
        output_file = build_output_path(gpx_file, Path(gpx_file).stem)
    
    # Create output
    print(f"[WRITING] Creating merged GPX file: {output_file}")
    create_gpx(merged_points, output_name or track_name, output_file)
    
    print(f"\n[SUCCESS] Output saved to: {output_file}\n")


if __name__ == "__main__":
    main()
