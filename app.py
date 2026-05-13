"""
TCX Merge Web UI â€” Flask backend.
Merges fitness files (TCX, GPX, FIT) â€” combining sensor data with GPS data.
"""

import json
import os
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests as http_requests
from dotenv import load_dotenv
from flask import Flask, render_template, request, jsonify

from utils import (
    _iso_utc,
    infer_cadence_multiplier,
    normalized_cadence,
    smooth_hr_points,
    validate_points,
)
from parsers import parse_gpx, parse_tcx, parse_fit, parse_file
from merge import check_time_overlap, classify_files, merge_data, points_to_trackpoints
from laps import (calculate_laps, _build_laps_from_native, calculate_laps_custom,
                  auto_detect_segments, _pace_profile)
from stats import calculate_overview, build_graph_data
from output import create_merged_gpx, create_merged_tcx, _file_summary

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / 'instance'
ENV_PATH = BASE_DIR / '.env'
LOCAL_DB_PATH = (INSTANCE_DIR / 'activities.db').resolve()

INSTANCE_DIR.mkdir(exist_ok=True)
load_dotenv(ENV_PATH)


def _env_flag(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Try remote DB first, fall back to local SQLite if unreachable
_db_url = os.getenv('DATABASE_URL', '')
prefer_local_db = _env_flag('PREFER_LOCAL_DB', default=False)
if prefer_local_db:
    print('[DB] PREFER_LOCAL_DB enabled, skipping remote DB probe')
    _db_url = ''
elif _db_url:
    try:
        import psycopg2
        _test = psycopg2.connect(_db_url, connect_timeout=5)
        _test.close()
        print(f'[DB] Remote DB reachable: {_db_url.split("@")[-1]}')
    except Exception as e:
        print(f'[DB] Remote DB unreachable ({e}), falling back to SQLite')
        _db_url = ''
if not _db_url:
    _db_url = f"sqlite:///{LOCAL_DB_PATH.as_posix()}"
    print(f'[DB] Using local SQLite: {LOCAL_DB_PATH}')

app.config['SQLALCHEMY_DATABASE_URI'] = _db_url

from models import db, Activity, BestEffort, HrZone, UserSetting
db.init_app(app)

with app.app_context():
    db.create_all()
    from sqlalchemy import inspect, text
    insp = inspect(db.engine)
    cols = [c['name'] for c in insp.get_columns('activities')]
    _new_cols = {
        'notes': "ALTER TABLE activities ADD COLUMN notes TEXT DEFAULT ''",
        'calories': "ALTER TABLE activities ADD COLUMN calories INTEGER",
        'training_load': "ALTER TABLE activities ADD COLUMN training_load FLOAT",
        'start_lat': "ALTER TABLE activities ADD COLUMN start_lat FLOAT",
        'start_lon': "ALTER TABLE activities ADD COLUMN start_lon FLOAT",
        'weather_temp': "ALTER TABLE activities ADD COLUMN weather_temp FLOAT",
        'weather_desc': "ALTER TABLE activities ADD COLUMN weather_desc TEXT",
        'relative_effort': "ALTER TABLE activities ADD COLUMN relative_effort FLOAT",
        'min_hr': "ALTER TABLE activities ADD COLUMN min_hr INTEGER",
        'max_cadence': "ALTER TABLE activities ADD COLUMN max_cadence INTEGER",
        'elevation_loss': "ALTER TABLE activities ADD COLUMN elevation_loss FLOAT DEFAULT 0",
        'max_elevation': "ALTER TABLE activities ADD COLUMN max_elevation FLOAT",
        'min_elevation': "ALTER TABLE activities ADD COLUMN min_elevation FLOAT",
        'avg_speed': "ALTER TABLE activities ADD COLUMN avg_speed FLOAT",
        'max_speed': "ALTER TABLE activities ADD COLUMN max_speed FLOAT",
        'avg_power': "ALTER TABLE activities ADD COLUMN avg_power FLOAT",
        'max_power': "ALTER TABLE activities ADD COLUMN max_power FLOAT",
        'avg_stride_length': "ALTER TABLE activities ADD COLUMN avg_stride_length FLOAT",
        'avg_vertical_oscillation': "ALTER TABLE activities ADD COLUMN avg_vertical_oscillation FLOAT",
        'avg_ground_contact_time': "ALTER TABLE activities ADD COLUMN avg_ground_contact_time FLOAT",
        'sport_type': "ALTER TABLE activities ADD COLUMN sport_type TEXT",
        'trim_start_minutes': "ALTER TABLE activities ADD COLUMN trim_start_minutes FLOAT DEFAULT 0",
        'trim_end_minutes': "ALTER TABLE activities ADD COLUMN trim_end_minutes FLOAT DEFAULT 0",
        'laps_json': "ALTER TABLE activities ADD COLUMN laps_json TEXT",
        'trim_start_m': "ALTER TABLE activities ADD COLUMN trim_start_m FLOAT DEFAULT 0",
        'trim_end_m': "ALTER TABLE activities ADD COLUMN trim_end_m FLOAT DEFAULT 0",
        'trim_start_pts': "ALTER TABLE activities ADD COLUMN trim_start_pts INTEGER DEFAULT 0",
        'trim_end_pts': "ALTER TABLE activities ADD COLUMN trim_end_pts INTEGER DEFAULT 0",
    }
    for col_name, ddl in _new_cols.items():
        if col_name not in cols:
            with db.engine.connect() as conn:
                conn.execute(text(ddl))
                conn.commit()


# -- routes -----------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/preview', methods=['POST'])
def preview_file():
    f = request.files.get('file')
    if not f or not f.filename:
        return jsonify({'error': 'No file provided'}), 400

    content = f.read()
    try:
        pts, name, _ = parse_file(content, f.filename)
        return jsonify(_file_summary(pts, name))
    except (ET.ParseError, ImportError, ValueError) as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/merge', methods=['POST'])
def merge_files():
    file1 = request.files.get('file1')
    file2 = request.files.get('file2')
    options = json.loads(request.form.get('options', '{}'))

    halve_cad = options.get('halveCadence', True)
    time_offset = int(options.get('offset', 4))

    has1 = file1 is not None and file1.filename
    has2 = file2 is not None and file2.filename

    if not has1 and not has2:
        return jsonify({'error': 'Upload at least one file.'}), 400

    try:
        pts1, name1, _ = parse_file(file1.read(), file1.filename) if has1 else (None, None, None)
        pts2, name2, _ = parse_file(file2.read(), file2.filename) if has2 else (None, None, None)
    except (ET.ParseError, ImportError, ValueError) as e:
        return jsonify({'error': f'File is corrupted or unreadable: {e}'}), 400

    # Validate parsed files
    if pts1:
        ok, err = validate_points(pts1, require_gps=False)
        if not ok:
            return jsonify({'error': f'File 1: {err}'}), 400
    if pts2:
        ok, err = validate_points(pts2, require_gps=False)
        if not ok:
            return jsonify({'error': f'File 2: {err}'}), 400

    track_name = name1 or name2

    # two files: classify, merge, then offset final output
    if pts1 and pts2:
        main_pts, sensor_pts = classify_files(pts1, pts2)

        overlap = check_time_overlap(main_pts, sensor_pts)
        if not overlap['has_overlap']:
            return jsonify({'error': overlap['message']}), 400

        # ensure main has GPS; swap if needed
        main_gps = any(p.get('lat') and p.get('lon') for p in main_pts)
        sensor_gps = any(p.get('lat') and p.get('lon') for p in sensor_pts)
        if not main_gps and sensor_gps:
            main_pts, sensor_pts = sensor_pts, main_pts
        elif not main_gps and not sensor_gps:
            return jsonify({'error': 'Neither file has GPS position data.'}), 400

        points = merge_data(main_pts, sensor_pts, halve_cad)
    else:
        solo = pts1 or pts2
        points = points_to_trackpoints(solo, halve_cad)
        if not points:
            return jsonify({'error': 'File has no GPS position data.'}), 400

    if not points or len(points) < 2:
        return jsonify({'error': 'Not enough trackpoints.'}), 400

    if time_offset != 0:
        delta = timedelta(minutes=time_offset)
        for p in points:
            p['time'] = p['time'] + delta

    export_points = smooth_hr_points(points)

    # laps
    mode = options.get('mode', 'auto')
    if mode == 'workout':
        segments = options.get('segments', [])
        laps = calculate_laps_custom(points, segments)
    else:
        lap_km = float(options.get('distance', 1.0))
        laps = calculate_laps(points, lap_km)

    result = {
        'laps': laps,
        'overview': calculate_overview(points),
        'graph': build_graph_data(points),
        'track_name': track_name or 'Run',
        'gpx_content': create_merged_gpx(export_points, track_name),
        'raw_gpx_content': create_merged_gpx(points, track_name),
    }

    # TCX output for workout modes (preserves laps)
    if mode == 'workout':
        result['tcx_content'] = create_merged_tcx(export_points, laps, track_name)
        result['raw_tcx_content'] = create_merged_tcx(points, laps, track_name)

    return jsonify(result)


@app.route('/api/auto-split', methods=['POST'])
def auto_split():
    """Detect workout segments from pace data."""
    file1 = request.files.get('file1')
    file2 = request.files.get('file2')
    run_type = request.form.get('run_type', 'tempo')

    has1 = file1 is not None and file1.filename
    has2 = file2 is not None and file2.filename

    if not has1 and not has2:
        return jsonify({'error': 'Upload at least one file first.'}), 400

    try:
        pts = None
        for f, has in [(file1, has1), (file2, has2)]:
            if has:
                parsed, _, _ = parse_file(f.read(), f.filename)
                gps = [p for p in parsed if p.get('lat') and p.get('lon')]
                if gps:
                    pts = gps
                    break
        if not pts:
            return jsonify({'error': 'No GPS data found for auto-detection.'}), 400
    except (ET.ParseError, ImportError, ValueError) as e:
        return jsonify({'error': str(e)}), 400

    if len(pts) < 20:
        return jsonify({'error': 'Not enough data for auto-detection.'}), 400

    segments = auto_detect_segments(pts, run_type)

    dists, paces = _pace_profile(pts)
    profile = [{'d': round(d, 3), 'p': round(p, 2)} for d, p in zip(dists, paces)]

    return jsonify({'segments': segments, 'pace_profile': profile})


# -- Strava upload -----------------------------------------------------------

def _refresh_strava_token():
    """Refresh the Strava OAuth token and update .env in memory."""
    client_id = os.getenv('STRAVA_CLIENT_ID')
    client_secret = os.getenv('STRAVA_CLIENT_SECRET')
    refresh_token = os.getenv('STRAVA_REFRESH_TOKEN')

    if not all([client_id, client_secret, refresh_token]):
        return None

    resp = http_requests.post('https://www.strava.com/oauth/token', data={
        'client_id': client_id,
        'client_secret': client_secret,
        'refresh_token': refresh_token,
        'grant_type': 'refresh_token',
    }, timeout=15)

    if resp.status_code != 200:
        return None

    data = resp.json()
    new_access = data.get('access_token')
    new_refresh = data.get('refresh_token')

    # update env vars in memory
    if new_access:
        os.environ['STRAVA_ACCESS_TOKEN'] = new_access
    if new_refresh:
        os.environ['STRAVA_REFRESH_TOKEN'] = new_refresh

    # persist to .env file
    if ENV_PATH.exists():
        try:
            lines = ENV_PATH.read_text(encoding='utf-8').splitlines()
            new_lines = []
            for line in lines:
                if line.startswith('STRAVA_ACCESS_TOKEN=') and new_access:
                    new_lines.append(f'STRAVA_ACCESS_TOKEN={new_access}')
                elif line.startswith('STRAVA_REFRESH_TOKEN=') and new_refresh:
                    new_lines.append(f'STRAVA_REFRESH_TOKEN={new_refresh}')
                else:
                    new_lines.append(line)
            ENV_PATH.write_text('\n'.join(new_lines) + '\n', encoding='utf-8')
        except OSError:
            pass

    return new_access


@app.route('/api/strava-upload', methods=['POST'])
def strava_upload():
    """Upload a merged GPX file to Strava."""
    f = request.files.get('file')
    name = request.form.get('name', 'Run')
    description = request.form.get('description', '')

    if not f:
        return jsonify({'error': 'No file provided'}), 400

    access_token = os.getenv('STRAVA_ACCESS_TOKEN')
    if not access_token:
        access_token = _refresh_strava_token()
        if not access_token:
            return jsonify({'error': 'Strava credentials not configured. Check .env file.'}), 400

    file_bytes = f.read()
    filename = f.filename or 'merged.gpx'

    def do_upload(token):
        return http_requests.post(
            'https://www.strava.com/api/v3/uploads',
            headers={'Authorization': f'Bearer {token}'},
            data={
                'data_type': 'gpx',
                'name': name,
                'description': description,
                'activity_type': 'run',
            },
            files={'file': (filename, file_bytes, 'application/gpx+xml')},
            timeout=30,
        )

    resp = do_upload(access_token)

    # token expired â€” refresh and retry once
    if resp.status_code == 401:
        new_token = _refresh_strava_token()
        if new_token:
            resp = do_upload(new_token)
        else:
            return jsonify({'error': 'Strava token expired and refresh failed.'}), 401

    if resp.status_code in (200, 201):
        data = resp.json()
        return jsonify({
            'upload_id': data.get('id'),
            'activity_id': data.get('activity_id'),
            'status': data.get('status'),
        })
    else:
        err = resp.json().get('message', resp.text) if resp.headers.get('content-type', '').startswith('application/json') else resp.text
        return jsonify({'error': f'Strava API error ({resp.status_code}): {err}'}), resp.status_code


# -- Dashboard --------------------------------------------------------------

@app.route('/dashboard')
def dashboard():
    return render_template('dashboard.html')


@app.route('/activities')
def activities_page():
    return render_template('activities.html')


@app.route('/activities/compare')
def compare_page():
    return render_template('compare.html')


@app.route('/dashboard/activity')
def activity_page():
    return render_template('activity.html')


@app.route('/activities/<activity_id>')
def activity_detail_page(activity_id):
    return render_template('activity.html')


@app.route('/api/save-activity', methods=['POST'])
def api_save_activity():
    """Save a merged activity to the database."""
    from analysis import save_activity

    data = request.get_json()
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    gpx_content = data.get('gpx_content', '')
    name = data.get('name', 'Run')
    run_type = data.get('run_type', 'easy')
    strava_id = data.get('strava_activity_id')

    # Re-parse the GPX to get points for analysis
    try:
        points, _ = parse_gpx(gpx_content.encode('utf-8'))
    except Exception as e:
        return jsonify({'error': f'Failed to parse activity data: {e}'}), 400

    ok, err = validate_points(points, require_gps=True)
    if not ok:
        return jsonify({'error': err}), 400

    from analysis import sanitize_points
    points = sanitize_points(points)
    overview = calculate_overview(points)
    activity = save_activity(name, points, overview, gpx_content, run_type,
                             source='merge', strava_activity_id=strava_id)

    return jsonify({'id': activity.id, 'name': activity.name, 'message': 'Activity saved!'})


@app.route('/api/import-activity', methods=['POST'])
def api_import_activity():
    """Import a file directly (GPX/TCX/FIT) and save as an activity."""
    from analysis import save_activity

    f = request.files.get('file')
    name = request.form.get('name', '')
    run_type = request.form.get('run_type', 'easy').lower()
    notes = request.form.get('notes', '')
    if not f or not f.filename:
        return jsonify({'error': 'No file provided'}), 400

    content = f.read()
    try:
        pts, track_name, native_laps = parse_file(content, f.filename)
    except (ET.ParseError, ImportError, ValueError) as e:
        return jsonify({'error': f'File is corrupted or unreadable: {e}'}), 400

    # Validate parsed data
    ok, err = validate_points(pts, require_gps=True)
    if not ok:
        return jsonify({'error': err}), 400

    # Filter to GPS points & sanitize
    from analysis import sanitize_points
    points = sanitize_points([p for p in pts if p.get('lat') and p.get('lon')])

    if not name:
        name = track_name or f.filename

    overview = calculate_overview(points)
    gpx_content = create_merged_gpx(points, name)
    activity = save_activity(name, points, overview, gpx_content, run_type=run_type,
                             source='import', native_laps=native_laps)

    if notes:
        activity.notes = notes
        db.session.commit()

    return jsonify({'id': activity.id, 'name': activity.name, 'message': 'Activity imported!'})


def _get_all_medals():
    """
    Return dict: activity_id -> list of {distance_name, rank}.
    Ranks historical PRs by chronological order (first achievement = rank 1, etc.).
    Limits to top 3 per distance to match medal display (🥇🥈🥉).
    """
    medals = {}
    distances = db.session.query(BestEffort.distance_name).filter(BestEffort.was_record_at_time == True).distinct().all()
    
    for (dist_name,) in distances:
        # Get all historical records for this distance, ordered chronologically by activity date
        historical = (BestEffort.query
                     .join(Activity)
                     .filter(BestEffort.distance_name == dist_name, BestEffort.was_record_at_time == True)
                     .order_by(Activity.date.asc())  # Chronological order - first achiever gets rank 1
                     .limit(3)  # Only top 3 get medals
                     .all())
        
        for rank, be in enumerate(historical, 1):
            medals.setdefault(be.activity_id, []).append({
                'distance_name': dist_name,
                'rank': rank,
            })
    
    return medals


@app.route('/api/activities')
def api_activities():
    """List activities with pagination, search, filter, and sort."""
    page     = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    sort     = request.args.get('sort', 'date')
    order    = request.args.get('order', 'desc')
    search   = request.args.get('search', '').strip()
    run_type = request.args.get('run_type', '').strip().lower()

    allowed_sorts = {'date', 'distance_km', 'duration_seconds', 'avg_pace', 'avg_hr', 'elevation_gain', 'relative_effort'}
    col = getattr(Activity, sort if sort in allowed_sorts else 'date')
    q = Activity.query

    if search:
        q = q.filter(Activity.name.ilike(f'%{search}%'))
    if run_type and run_type != 'all':
        q = q.filter(Activity.run_type == run_type)

    q = q.order_by(col.desc() if order == 'desc' else col.asc())
    pagination = q.paginate(page=page, per_page=per_page, error_out=False)

    all_medals = _get_all_medals()

    items = [{
        'id': a.id,
        'name': a.name,
        'date': _iso_utc(a.date),
        'distance_km': a.distance_km,
        'duration_seconds': a.duration_seconds,
        'avg_pace': a.avg_pace,
        'avg_hr': a.avg_hr,
        'max_hr': a.max_hr,
        'avg_cadence': a.avg_cadence,
        'elevation_gain': a.elevation_gain,
        'run_type': a.run_type,
        'source': a.source,
        'medals': all_medals.get(a.id, []),
    } for a in pagination.items]

    return jsonify({
        'activities': items,
        'total': pagination.total,
        'page': pagination.page,
        'pages': pagination.pages,
    })


@app.route('/api/activity/<activity_id>')
def api_activity_detail(activity_id):
    """Full detail for a single activity."""
    from analysis import find_matched_runs
    activity = db.session.get(Activity, activity_id)
    if not activity:
        return jsonify({'error': 'Activity not found'}), 404

    try:
        # Re-parse GPX for graph/laps
        points = []
        if activity.gpx_content:
            try:
                points, _ = parse_gpx(activity.gpx_content.encode('utf-8'))
            except Exception:
                pass

        # Apply stored trim (trim_start_pts / trim_end_pts)
        if points and (activity.trim_start_pts or activity.trim_end_pts):
            _ts = activity.trim_start_pts or 0
            _te = activity.trim_end_pts or 0
            _end = len(points) - _te if _te else len(points)
            points = points[_ts:_end]

        # Build laps:
        # - `splits` = always computed 1km splits (always shown)
        # - `device_laps` = native lap boundaries from device, if stored at import time
        splits = calculate_laps(points) if points else []
        device_laps = []
        if activity.laps_json and points:
            import json as _json
            try:
                native = _json.loads(activity.laps_json)
                if native:
                    device_laps = _build_laps_from_native(points, native)
            except Exception:
                pass

        # Segment-based laps for tempo/interval runs
        segment_laps = []
        segments = []
        if activity.segments_json and points:
            import json as _json_seg
            try:
                segments = _json_seg.loads(activity.segments_json)
                if segments:
                    segment_laps = calculate_laps_custom(points, segments)
            except Exception:
                pass
        graph = build_graph_data(points) if points else {}
        overview = calculate_overview(points) if points else {}

        # Sampled route coordinates for map (max 500 points)
        route_coords = []
        gps_pts = [p for p in points if p.get('lat') and p.get('lon')]
        if gps_pts:
            step = max(1, len(gps_pts) // 500)
            route_coords = [[float(p['lat']), float(p['lon'])] for p in gps_pts[::step]]

        all_medals = _get_all_medals()
        activity_medals = all_medals.get(activity.id, [])
        medal_map = {m['distance_name']: m['rank'] for m in activity_medals}

        best_efforts = [{
            'distance_name': be.distance_name,
            'elapsed_seconds': be.elapsed_seconds,
            'pace': be.pace,
            'avg_hr': be.avg_hr,
            'start_km': be.start_km,
            'is_record': be.is_record,
            'was_record_at_time': be.was_record_at_time,
            'medal_rank': medal_map.get(be.distance_name),
        } for be in activity.best_efforts]

        hr_zones = [{
            'zone': hz.zone,
            'zone_name': hz.zone_name,
            'seconds': hz.seconds,
            'pct': hz.pct,
        } for hz in activity.hr_zones]

        # Matched runs
        matched = find_matched_runs(
            activity.id, activity.start_lat, activity.start_lon, activity.distance_km)

        return jsonify({
            'id': activity.id,
            'name': activity.name,
            'date': _iso_utc(activity.date),
            'distance_km': activity.distance_km,
            'duration_seconds': activity.duration_seconds,
            'avg_pace': activity.avg_pace,
            'avg_hr': activity.avg_hr,
            'max_hr': activity.max_hr,
            'min_hr': activity.min_hr,
            'avg_cadence': activity.avg_cadence,
            'max_cadence': activity.max_cadence,
            'elevation_gain': activity.elevation_gain,
            'elevation_loss': activity.elevation_loss,
            'max_elevation': activity.max_elevation,
            'min_elevation': activity.min_elevation,
            'avg_temp': activity.avg_temp,
            'avg_speed': activity.avg_speed,
            'max_speed': activity.max_speed,
            'avg_power': activity.avg_power,
            'max_power': activity.max_power,
            'avg_stride_length': activity.avg_stride_length,
            'avg_vertical_oscillation': activity.avg_vertical_oscillation,
            'avg_ground_contact_time': activity.avg_ground_contact_time,
            'sport_type': activity.sport_type,
            'run_type': activity.run_type,
            'source': activity.source,
            'strava_activity_id': activity.strava_activity_id,
            'trackpoints': activity.trackpoints,
            'laps': splits,
            'device_laps': device_laps,
            'native_laps': bool(device_laps),
            'graph': graph,
            'overview': overview,
            'best_efforts': best_efforts,
            'hr_zones': hr_zones,
            'notes': activity.notes or '',
            'gpx_content': activity.gpx_content or '',
            'calories': activity.calories,
            'training_load': activity.training_load,
            'route_coords': route_coords,
            'weather_temp': activity.weather_temp,
            'weather_desc': activity.weather_desc or '',
            'relative_effort': activity.relative_effort,
            'matched_runs': matched,
            'segment_laps': segment_laps,
            'segments': segments,
            'trim_start_m': activity.trim_start_m or 0,
            'trim_end_m': activity.trim_end_m or 0,
            'trim_start_pts': activity.trim_start_pts or 0,
            'trim_end_pts': activity.trim_end_pts or 0,
        })
    except Exception as e:
        return jsonify({'error': f'Failed to load activity data: {e}'}), 500


@app.route('/api/activity/<activity_id>', methods=['PATCH'])
def api_update_activity(activity_id):
    """Update activity fields (name, notes)."""
    activity = db.session.get(Activity, activity_id)
    if not activity:
        return jsonify({'error': 'Activity not found'}), 404

    data = request.get_json()
    if not data:
        return jsonify({'error': 'No data provided'}), 400

    if 'name' in data:
        name = str(data['name']).strip()
        if name:
            activity.name = name
    if 'notes' in data:
        activity.notes = str(data['notes'])
    if 'run_type' in data:
        rt = str(data['run_type']).strip().lower()
        if rt in ('easy', 'tempo', 'long', 'interval', 'random'):
            activity.run_type = rt

    db.session.commit()
    return jsonify({'message': 'Updated', 'name': activity.name, 'notes': activity.notes or '', 'run_type': activity.run_type or 'easy'})


@app.route('/api/activity/<activity_id>', methods=['DELETE'])
def api_delete_activity(activity_id):
    activity = db.session.get(Activity, activity_id)
    if not activity:
        return jsonify({'error': 'Activity not found'}), 404
    db.session.delete(activity)
    db.session.commit()
    return jsonify({'message': 'Activity deleted'})


@app.route('/api/activity/<activity_id>/split-summary')
def api_split_summary(activity_id):
    """Return a plain-text 200 m split summary of an activity for clipboard copy."""
    activity = db.session.get(Activity, activity_id)
    if not activity:
        return jsonify({'error': 'Activity not found'}), 404

    bucket_m = request.args.get('bucket', 200, type=int)
    bucket_m = max(100, min(bucket_m, 2000))  # clamp to sane range

    from parsers import parse_gpx
    from analysis import sanitize_points

    if not activity.gpx_content:
        return jsonify({'error': 'No GPS/track data for this activity'}), 400

    try:
        pts, _ = parse_gpx(activity.gpx_content.encode('utf-8'))
        pts = sanitize_points(pts)
        _ts = activity.trim_start_pts or 0
        _te = activity.trim_end_pts or 0
        if _ts or _te:
            _end = len(pts) - _te if _te else len(pts)
            pts = pts[_ts:_end]
    except Exception as e:
        return jsonify({'error': f'Failed to parse activity: {e}'}), 500

    segs = _segment_run_500m(pts, bucket_m=bucket_m,
                             total_dist_m=(activity.distance_km or 0) * 1000)
    if not segs:
        return jsonify({'error': 'Not enough data to compute splits'}), 400

    # Header line
    dur_min = round((activity.duration_seconds or 0) / 60, 1)
    lines = [
        f"[{activity.date.strftime('%Y-%m-%d')}] {activity.name or 'Run'} — "
        f"{round(activity.distance_km, 2)} km, {dur_min} min, "
        f"pace {activity.avg_pace or '?'}, "
        f"HR {activity.avg_hr or '?'} avg, "
        f"load {round(activity.training_load, 1) if activity.training_load else '?'}, "
        f"elev +{round(activity.elevation_gain or 0)} m"
    ]

    for s in segs:
        parts = [f"  {s['from_m']}m\u2013{s['to_m']}m"]
        if s['pace']:
            parts.append(s['pace'])
        if s['avg_hr'] is not None:
            hr_str = f"HR {s['avg_hr']} avg"
            if s['max_hr'] is not None:
                hr_str += f"/{s['max_hr']} max"
            if s['min_hr'] is not None:
                hr_str += f"/{s['min_hr']} min"
            parts.append(hr_str)
        if s['avg_cad'] is not None:
            parts.append(f"cad {s['avg_cad']}")
        lines.append(', '.join(parts))

    return jsonify({'text': '\n'.join(lines), 'bucket_m': bucket_m, 'segments': len(segs)})


@app.route('/api/records')
def api_records():
    """All-time best efforts (records)."""
    records = BestEffort.query.filter_by(is_record=True).order_by(BestEffort.distance_m).all()
    items = []
    for r in records:
        activity = db.session.get(Activity, r.activity_id)
        items.append({
            'distance_name': r.distance_name,
            'elapsed_seconds': r.elapsed_seconds,
            'pace': r.pace,
            'avg_hr': r.avg_hr,
            'date': _iso_utc(activity.date) if activity else None,
            'activity_id': r.activity_id,
            'activity_name': activity.name if activity else None,
        })
    return jsonify({'records': items})


@app.route('/api/stats')
def api_stats():
    """Summary statistics."""
    from sqlalchemy import func
    total_runs = db.session.query(func.count(Activity.id)).scalar() or 0
    total_km = db.session.query(func.sum(Activity.distance_km)).scalar() or 0
    total_seconds = db.session.query(func.sum(Activity.duration_seconds)).scalar() or 0
    avg_pace = None
    if total_km > 0 and total_seconds > 0:
        ps = total_seconds / total_km
        avg_pace = f"{int(ps // 60)}:{int(ps % 60):02d}/km"

    # This week's stats
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    week_start = now - timedelta(days=now.weekday())
    week_start = week_start.replace(hour=0, minute=0, second=0, microsecond=0)

    week_runs = db.session.query(func.count(Activity.id)).filter(
        Activity.date >= week_start
    ).scalar() or 0
    week_km = db.session.query(func.sum(Activity.distance_km)).filter(
        Activity.date >= week_start
    ).scalar() or 0

    return jsonify({
        'total_runs': total_runs,
        'total_km': round(total_km, 1),
        'avg_pace': avg_pace,
        'week_runs': week_runs,
        'week_km': round(week_km or 0, 1),
    })


@app.route('/api/weekly-volume')
def api_weekly_volume():
    """Weekly km totals for the last 12 weeks."""
    from sqlalchemy import func
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    # Start of current week (Monday)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    current_monday = today - timedelta(days=today.weekday())

    weeks = []
    for i in range(11, -1, -1):
        week_start = current_monday - timedelta(weeks=i)
        week_end = week_start + timedelta(days=7)
        km = db.session.query(func.sum(Activity.distance_km)).filter(
            Activity.date >= week_start, Activity.date < week_end
        ).scalar() or 0
        runs = db.session.query(func.count(Activity.id)).filter(
            Activity.date >= week_start, Activity.date < week_end
        ).scalar() or 0
        weeks.append({
            'week_start': week_start.strftime('%b %d'),
            'km': round(km, 1),
            'runs': runs,
        })

    # weekly goal
    goal = None
    setting = db.session.get(UserSetting, 'weekly_goal_km')
    if setting and setting.value:
        try:
            goal = float(setting.value)
        except ValueError:
            pass

    return jsonify({'weeks': weeks, 'weekly_goal_km': goal})


@app.route('/api/suffer-score')
def api_suffer_score():
    """Daily suffer score over N days (7/30/60/90)."""
    from datetime import datetime, timedelta, timezone
    from analysis import calculate_suffer_score

    days = min(int(request.args.get('days', 30)), 365)
    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=days - 1)
    start_dt = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
    end_dt = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)

    activities = Activity.query.filter(
        Activity.date >= start_dt,
        Activity.date < end_dt,
    ).order_by(Activity.date.asc()).all()

    # Compute suffer score per activity from its HR zones
    by_day = {}
    for a in activities:
        zones = [{'zone': hz.zone, 'seconds': hz.seconds} for hz in a.hr_zones]
        score = calculate_suffer_score(zones)
        day = a.date.date()
        prev = by_day.get(day)
        if not prev:
            by_day[day] = {'score': score, 'runs': 1, 'name': a.name}
        else:
            by_day[day] = {
                'score': prev['score'] + score,
                'runs': prev['runs'] + 1,
                'name': prev['name'],
            }

    labels = []
    values = []
    run_counts = []
    for i in range(days):
        d = start_date + timedelta(days=i)
        labels.append(d.strftime('%b %d'))
        item = by_day.get(d)
        if item:
            values.append(item['score'])
            run_counts.append(item['runs'])
        else:
            values.append(None)
            run_counts.append(0)

    return jsonify({
        'labels': labels,
        'values': values,
        'run_counts': run_counts,
    })


@app.route('/api/relative-effort-30d')
def api_relative_effort_30d():
    """Daily relative effort over the last 30 days (includes days with no run)."""
    from datetime import datetime, timedelta, timezone
    from analysis import calculate_relative_effort

    today = datetime.now(timezone.utc).date()
    start_date = today - timedelta(days=29)
    start_dt = datetime.combine(start_date, datetime.min.time(), tzinfo=timezone.utc)
    end_dt = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)

    activities = Activity.query.filter(
        Activity.date >= start_dt,
        Activity.date < end_dt,
    ).order_by(Activity.date.asc()).all()

    # Aggregate by day: use the max relative effort for that day.
    by_day = {}
    for a in activities:
        day = a.date.date()
        effort = a.relative_effort
        if effort is None:
            effort = calculate_relative_effort(
                a.distance_km or 0,
                a.duration_seconds or 0,
                a.training_load,
                a.date,
            )
        if effort is None:
            continue
        prev = by_day.get(day)
        if not prev:
            by_day[day] = {'effort': float(effort), 'runs': 1}
        else:
            by_day[day] = {
                'effort': max(prev['effort'], float(effort)),
                'runs': prev['runs'] + 1,
            }

    labels = []
    values = []
    run_counts = []
    for i in range(30):
        d = start_date + timedelta(days=i)
        labels.append(d.strftime('%b %d'))
        item = by_day.get(d)
        if item:
            values.append(round(item['effort'], 1))
            run_counts.append(item['runs'])
        else:
            values.append(None)
            run_counts.append(0)

    return jsonify({
        'labels': labels,
        'values': values,
        'run_counts': run_counts,
        'start_date': start_date.isoformat(),
        'end_date': today.isoformat(),
    })


@app.route('/api/vo2max')
def api_vo2max():
    """Estimated VO2max from best race efforts."""
    from analysis import estimate_vo2max
    result = estimate_vo2max()
    return jsonify(result or {'vdot': None})


@app.route('/api/fitness')
def api_fitness():
    """CTL / ATL / TSB (Fitness & Fatigue) over the requested window."""
    from analysis import calculate_fitness_fatigue
    days = request.args.get('days', 90, type=int)
    days = max(7, min(days, 365))
    data = calculate_fitness_fatigue(days)
    return jsonify({'days': days, 'data': data})


@app.route('/api/recent-routes')
def api_recent_routes():
    """Route coords for the last N activities (for dashboard map)."""
    limit = request.args.get('limit', 10, type=int)
    activities = Activity.query.filter(
        Activity.gpx_content.isnot(None),
        Activity.start_lat.isnot(None),
    ).order_by(Activity.date.desc()).limit(limit).all()

    routes = []
    for a in activities:
        try:
            pts, _ = parse_gpx(a.gpx_content.encode('utf-8'))
            gps = [p for p in pts if p.get('lat') and p.get('lon')]
            if gps:
                step = max(1, len(gps) // 200)
                coords = [[float(p['lat']), float(p['lon'])] for p in gps[::step]]
                routes.append({
                    'id': a.id,
                    'name': a.name,
                    'date': _iso_utc(a.date),
                    'distance_km': round(a.distance_km, 2),
                    'coords': coords,
                })
        except Exception:
            pass
    return jsonify({'routes': routes})


@app.route('/api/settings', methods=['GET'])
def api_get_settings():
    keys = ['max_hr', 'weight_kg', 'age', 'gender', 'resting_hr', 'weekly_goal_km', 'training_goal', 'goal_date']
    result = {}
    for k in keys:
        s = db.session.get(UserSetting, k)
        result[k] = s.value if s else None
    # defaults
    if not result['max_hr']:
        result['max_hr'] = '190'
    if not result['gender']:
        result['gender'] = 'male'
    if not result['resting_hr']:
        result['resting_hr'] = '60'
    return jsonify(result)


@app.route('/api/settings', methods=['POST'])
def api_update_settings():
    data = request.get_json()
    if not data:
        return jsonify({'error': 'No data'}), 400

    valid_keys = {
        'max_hr': (int, 100, 250),
        'weight_kg': (float, 30, 300),
        'age': (int, 10, 120),
        'resting_hr': (int, 30, 120),
        'weekly_goal_km': (float, 0, 500),
    }

    for key, (cast, lo, hi) in valid_keys.items():
        if key in data and data[key] is not None and str(data[key]).strip():
            val = cast(data[key])
            if val < lo or val > hi:
                return jsonify({'error': f'{key} must be between {lo} and {hi}'}), 400
            setting = db.session.get(UserSetting, key)
            if setting:
                setting.value = str(val)
            else:
                db.session.add(UserSetting(key=key, value=str(val)))

    # gender is a string field
    if 'gender' in data and data['gender'] in ('male', 'female'):
        setting = db.session.get(UserSetting, 'gender')
        if setting:
            setting.value = data['gender']
        else:
            db.session.add(UserSetting(key='gender', value=data['gender']))

    # free-text string fields
    for str_key in ('training_goal', 'goal_date'):
        if str_key in data and data[str_key] is not None:
            val = str(data[str_key]).strip()[:500]  # cap length
            setting = db.session.get(UserSetting, str_key)
            if setting:
                setting.value = val
            else:
                db.session.add(UserSetting(key=str_key, value=val))

    db.session.commit()
    return jsonify({'message': 'Settings updated'})


def _segment_run_500m(points, bucket_m=500, total_dist_m=None):
    """
    Split *points* into consecutive 500 m buckets and return a list of dicts:
      {from_m, to_m, pace, avg_hr, max_hr, min_hr, avg_cad}

    Distance source priority:
      1. GPS (haversine via _cumulative_distances_m) when lat/lon exist
      2. TCX device distance (dist_m field) when GPS is absent
      3. Time-proportional interpolation using total_dist_m as fallback
    Falls back gracefully when HR/cadence data is absent.
    """
    from analysis import _cumulative_distances_m

    if not points or len(points) < 2:
        return []

    # 1. Try GPS-based cumulative distance
    cum = _cumulative_distances_m(points)

    # 2. Fall back to device dist_m field (TCX)
    if cum[-1] < 1:
        dist_m_vals = [p.get('dist_m') for p in points]
        if dist_m_vals[0] is not None and dist_m_vals[-1] is not None:
            try:
                offset = float(dist_m_vals[0])
                cum = []
                prev = 0.0
                for v in dist_m_vals:
                    try:
                        val = float(v) - offset
                    except (TypeError, ValueError):
                        val = prev
                    cum.append(val)
                    prev = val
            except (TypeError, ValueError):
                pass

    # 3. Fall back to time-proportional interpolation
    if cum[-1] < 1 and total_dist_m and total_dist_m > 0:
        total_secs = (points[-1]['time'] - points[0]['time']).total_seconds()
        if total_secs > 0:
            cum = [
                total_dist_m * ((p['time'] - points[0]['time']).total_seconds() / total_secs)
                for p in points
            ]

    total_m = cum[-1]
    if total_m < 1:
        return []

    segments = []
    bucket_start_m = 0.0
    bucket_pts = []

    i = 0
    while i < len(points):
        bucket_pts.append(points[i])
        if cum[i] - bucket_start_m >= bucket_m or i == len(points) - 1:
            if len(bucket_pts) >= 2:
                seg_dist_m = cum[i] - bucket_start_m
                seg_secs = (bucket_pts[-1]['time'] - bucket_pts[0]['time']).total_seconds()

                if seg_secs > 0 and seg_dist_m > 0:
                    pace_sec_per_km = seg_secs / (seg_dist_m / 1000)
                    pm = int(pace_sec_per_km // 60)
                    ps = int(pace_sec_per_km % 60)
                    pace_str = f"{pm}:{ps:02d}/km"
                else:
                    pace_str = None

                hrs = [p['hr'] for p in bucket_pts if p.get('hr') and int(p['hr']) > 0]
                hrs = [int(h) for h in hrs]
                cadence_multiplier = infer_cadence_multiplier(bucket_pts)
                cads = [
                    normalized_cadence(p.get('cadence') or p.get('cad'), cadence_multiplier)
                    for p in bucket_pts
                ]
                cads = [c for c in cads if c is not None]

                segments.append({
                    'from_m': int(bucket_start_m),
                    'to_m': int(cum[i]),
                    'pace': pace_str,
                    'avg_hr': round(sum(hrs) / len(hrs)) if hrs else None,
                    'max_hr': max(hrs) if hrs else None,
                    'min_hr': min(hrs) if hrs else None,
                    'avg_cad': round(sum(cads) / len(cads)) if cads else None,
                })

            bucket_start_m = cum[i]
            bucket_pts = []
        i += 1

    return segments


def _fmt_merged_runs(merged_runs):
    """
    Format the merged run list as compact text for the AI prompt.
    Runs with 500 m segments get split detail; others get a summary line only.
    """
    if not merged_runs:
        return '(no runs found)'
    lines = []
    for r in merged_runs:
        header = (
            f"[{r['date']}] {r['name'] or r['type']} — "
            f"{r['distance_km']} km, {r['duration_min']} min, "
            f"pace {r['avg_pace'] or '?'}, "
            f"HR {r['avg_hr'] or '?'} avg, "
            f"load {r['training_load'] or '?'}, "
            f"elev +{r['elevation_gain_m']} m"
        )
        lines.append(header)
        if r.get('segments_500m'):
            for s in r['segments_500m']:
                parts = [f"  {s['from_m']}m–{s['to_m']}m"]
                if s['pace']:
                    parts.append(s['pace'])
                if s['avg_hr'] is not None:
                    hr_str = f"HR {s['avg_hr']} avg"
                    if s['max_hr'] is not None:
                        hr_str += f"/{s['max_hr']} max"
                    if s['min_hr'] is not None:
                        hr_str += f"/{s['min_hr']} min"
                    parts.append(hr_str)
                if s['avg_cad'] is not None:
                    parts.append(f"cad {s['avg_cad']}")
                lines.append(', '.join(parts))
    return '\n'.join(lines)


def _build_ai_prompt_and_context():
    """Build the AI workout prompt and context dict from current data. Returns (prompt_str, context_dict)."""
    from analysis import calculate_fitness_fatigue
    from parsers import parse_gpx
    from analysis import sanitize_points

    cutoff = datetime.utcnow() - timedelta(weeks=8)
    now_naive = datetime.utcnow()
    # Sort by actual run date so ordering matches what the user sees in the UI
    activities = (
        Activity.query
        .filter(Activity.date >= cutoff)
        .order_by(Activity.date.desc())
        .limit(60)
        .all()
    )

    # --- Build a merged run list ---
    # For the 12 most-recent GPS runs: parse + trim then compute 500 m splits.
    # All other runs: summary only.
    # We walk activities newest-first; the first 12 that have gpx_content get splits.
    DETAIL_COUNT = 12
    gps_detailed = 0
    merged_runs = []

    for a in activities:
        summary = {
            'date': a.date.strftime('%Y-%m-%d'),
            'name': a.name or '',
            'type': a.run_type or 'easy',
            'distance_km': round(a.distance_km, 2),
            'duration_min': round((a.duration_seconds or 0) / 60, 1),
            'avg_pace': a.avg_pace or '',
            'avg_hr': a.avg_hr,
            'training_load': round(a.training_load, 1) if a.training_load else None,
            'relative_effort': round(a.relative_effort, 1) if a.relative_effort else None,
            'elevation_gain_m': round(a.elevation_gain or 0),
        }
        segs = None
        if a.gpx_content and gps_detailed < DETAIL_COUNT:
            try:
                pts, _ = parse_gpx(a.gpx_content.encode('utf-8'))
                pts = sanitize_points(pts)
                _ts = a.trim_start_pts or 0
                _te = a.trim_end_pts or 0
                if _ts or _te:
                    _end = len(pts) - _te if _te else len(pts)
                    pts = pts[_ts:_end]
                segs = _segment_run_500m(pts, total_dist_m=(a.distance_km or 0) * 1000) or None
            except Exception:
                pass
            if segs:
                gps_detailed += 1
        summary['segments_500m'] = segs
        merged_runs.append(summary)

    runs_data = merged_runs  # kept for context count

    weekly_summary = []
    for week_offset in range(4):
        wk_end = now_naive - timedelta(weeks=week_offset)
        wk_start = wk_end - timedelta(weeks=1)
        wk_acts = [a for a in activities
                   if wk_start <= (a.date.replace(tzinfo=None) if a.date.tzinfo else a.date) <= wk_end]
        weekly_summary.append({
            'week': f'W-{week_offset}' if week_offset else 'This week',
            'runs': len(wk_acts),
            'total_km': round(sum(a.distance_km for a in wk_acts), 1),
        })

    records = (
        BestEffort.query
        .filter_by(is_record=True)
        .order_by(BestEffort.distance_m)
        .all()
    )
    prs = [{'distance': r.distance_name, 'time': r.pace, 'elapsed_sec': round(r.elapsed_seconds)}
           for r in records]

    fitness_data = calculate_fitness_fatigue(90)
    latest_fitness = fitness_data[-1] if fitness_data else {}
    ctl = round(latest_fitness.get('ctl', 0), 1)
    atl = round(latest_fitness.get('atl', 0), 1)
    tsb = round(latest_fitness.get('tsb', 0), 1)

    goal_setting = db.session.get(UserSetting, 'training_goal')
    goal_date_setting = db.session.get(UserSetting, 'goal_date')
    training_goal = goal_setting.value if goal_setting else ''
    goal_date = goal_date_setting.value if goal_date_setting else ''

    def _s(k):
        s = db.session.get(UserSetting, k)
        return s.value if s else None

    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')

    prompt = f"""You are an expert running coach AI. Analyze the runner's data and suggest 2 workout options for their next run session.

Today: {today}
Training Goal: {training_goal or 'Not specified'}
Goal Date: {goal_date or 'Not specified'}

ATHLETE PROFILE:
- Age: {_s('age') or 'unknown'}, Gender: {_s('gender') or 'unknown'}
- Max HR: {_s('max_hr') or 190} bpm, Resting HR: {_s('resting_hr') or 60} bpm
- Weight: {_s('weight_kg') or 'unknown'} kg

CURRENT FITNESS STATE:
- Fitness (CTL): {ctl} — higher = more adapted
- Fatigue (ATL): {atl} — higher = more tired
- Form (TSB): {tsb} — positive = fresh, negative = tired

WEEKLY VOLUME (recent 4 weeks):
{json.dumps(weekly_summary, indent=2)}

PERSONAL RECORDS:
{json.dumps(prs, indent=2) if prs else 'None recorded yet'}

RECENT RUNS (last 8 weeks, newest first — {gps_detailed} most recent GPS runs include 500 m splits):
{_fmt_merged_runs(merged_runs)}

Based on this data, suggest exactly 2 workout options for the upcoming run. One option should be more conservative (recovery/base building), the other more challenging (quality/progression). Tailor them toward the training goal.

Respond with ONLY valid JSON in this exact structure:
{{
  "option_a": {{
    "title": "Short descriptive title",
    "type": "easy|tempo|interval|long",
    "distance_km": 8.0,
    "duration_min": 50,
    "intensity": "Easy|Moderate|Hard",
    "structure": "Step-by-step workout structure with paces and HR zones",
    "rationale": "1-2 sentences explaining why this workout fits the athlete's current state and goal"
  }},
  "option_b": {{
    "title": "Short descriptive title",
    "type": "easy|tempo|interval|long",
    "distance_km": 10.0,
    "duration_min": 60,
    "intensity": "Easy|Moderate|Hard",
    "structure": "Step-by-step workout structure with paces and HR zones",
    "rationale": "1-2 sentences explaining why this workout fits the athlete's current state and goal"
  }}
}}"""

    context = {
        'runs_analyzed': len(runs_data),
        'ctl': ctl,
        'atl': atl,
        'tsb': tsb,
        'training_goal': training_goal,
        'goal_date': goal_date,
    }
    return prompt, context


@app.route('/api/ai-prompt', methods=['GET'])
def api_ai_prompt():
    """Return the AI workout prompt text so the user can copy it to an external AI."""
    try:
        prompt, context = _build_ai_prompt_and_context()
        return jsonify({'prompt': prompt, 'context': context})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/ai-suggest', methods=['POST'])
def api_ai_suggest():
    """Use OpenAI GPT-4o-mini to suggest 2 workout options for the upcoming week."""
    try:
        import openai
    except ImportError:
        return jsonify({'error': 'OpenAI package not installed. Run: pip install openai'}), 503

    api_key = os.getenv('OPENAI_API_KEY', '')
    if not api_key:
        return jsonify({'error': 'OpenAI API key not configured'}), 503

    try:
        prompt, context = _build_ai_prompt_and_context()
        client = openai.OpenAI(api_key=api_key)
        response = client.chat.completions.create(
            model='gpt-4o',
            messages=[{'role': 'user', 'content': prompt}],
            temperature=0.7,
            max_tokens=4000,
            response_format={'type': 'json_object'},
        )
        raw = response.choices[0].message.content
        suggestions = json.loads(raw)
        return jsonify({'suggestions': suggestions, 'context': context})
    except openai.AuthenticationError:
        return jsonify({'error': 'Invalid OpenAI API key'}), 401
    except openai.RateLimitError:
        return jsonify({'error': 'OpenAI rate limit reached, try again later'}), 429
    except Exception as e:
        return jsonify({'error': f'AI suggestion failed: {str(e)}'}), 500


def _reelect_all_records():
    """
    Recompute is_record (current fastest per distance) and was_record_at_time (was fastest when run).
    Process activities chronologically so each run's PRs are tracked historically.
    """
    from sqlalchemy import func
    
    # Reset all flags
    BestEffort.query.update({BestEffort.is_record: False, BestEffort.was_record_at_time: False})
    
    # Get all unique distances
    distance_names = [r[0] for r in db.session.query(BestEffort.distance_name).distinct().all()]
    
    # For current records: mark fastest per distance
    for name in distance_names:
        best_sec = db.session.query(func.min(BestEffort.elapsed_seconds)).filter(
            BestEffort.distance_name == name
        ).scalar()
        if best_sec is not None:
            rec = BestEffort.query.filter(
                BestEffort.distance_name == name,
                BestEffort.elapsed_seconds == best_sec,
            ).first()
            if rec:
                rec.is_record = True
    
    # For historical records: process activities in chronological order
    activities = Activity.query.order_by(Activity.date.asc()).all()
    
    # Track best time per distance up to each activity
    historical_best = {}  # {distance_name: min_elapsed_seconds}
    
    for activity in activities:
        for be in activity.best_efforts:
            dist_name = be.distance_name
            
            # If this is the first activity with this distance, or beats the previous best
            if dist_name not in historical_best or be.elapsed_seconds < historical_best[dist_name]:
                be.was_record_at_time = True
                historical_best[dist_name] = be.elapsed_seconds
    
    db.session.commit()


@app.route('/api/recalculate-all', methods=['POST'])
def api_recalculate_all():
    """
    Recalculate derived metrics for all activities using activity timestamp order.
    Returns Server-Sent Events for real-time progress.
    """
    import json as _json
    from sqlalchemy import func
    from analysis import (
        calculate_training_load,
        estimate_calories,
        fetch_weather,
        calculate_relative_effort,
        detect_best_efforts,
        calculate_hr_zones,
        sanitize_points,
    )

    data = request.get_json(silent=True) or {}
    include_weather = bool(data.get('include_weather', False))

    # Query activities before entering the generator to avoid context issues
    activity_ids = [a.id for a in Activity.query.order_by(Activity.date.asc()).all()]

    def generate():
        total = len(activity_ids)
        processed = 0
        skipped = 0
        failed = 0

        for idx, act_id in enumerate(activity_ids, 1):
            activity = db.session.get(Activity, act_id)
            if not activity:
                skipped += 1
                continue
            yield f"data: {_json.dumps({'type': 'progress', 'index': idx, 'total': total, 'name': activity.name or 'Unnamed', 'phase': 'metrics'})}\n\n"

            if not activity.gpx_content:
                skipped += 1
                continue

            try:
                points, _ = parse_gpx(activity.gpx_content.encode('utf-8'))
                if not points or len(points) < 2:
                    skipped += 1
                    continue

                points = sanitize_points(points)

                # Respect any stored trim
                _ts = activity.trim_start_pts or 0
                _te = activity.trim_end_pts or 0
                if _ts or _te:
                    _end = len(points) - _te if _te else len(points)
                    points = points[_ts:_end]
                    if not points or len(points) < 2:
                        skipped += 1
                        continue

                overview = calculate_overview(points)
                from analysis import _moving_time_seconds
                duration = _moving_time_seconds(points, pause_threshold=60)
                distance = overview.get('distance', 0) or 0

                # Recompute core derived stats
                activity.date = points[0]['time']
                activity.distance_km = distance
                activity.duration_seconds = duration
                activity.avg_pace = overview.get('avg_pace')
                activity.avg_hr = overview.get('avg_hr')
                activity.max_hr = overview.get('max_hr')
                activity.min_hr = overview.get('min_hr')
                activity.avg_cadence = overview.get('avg_cad')
                activity.max_cadence = overview.get('max_cad')
                activity.elevation_gain = overview.get('elevation_gain', 0)
                activity.elevation_loss = overview.get('elevation_loss', 0)
                activity.max_elevation = overview.get('max_elevation')
                activity.min_elevation = overview.get('min_elevation')
                activity.avg_temp = overview.get('avg_temp')
                activity.avg_speed = overview.get('avg_speed')
                activity.max_speed = overview.get('max_speed')
                activity.avg_power = overview.get('avg_power')
                activity.max_power = overview.get('max_power')
                activity.avg_stride_length = overview.get('avg_stride_length')
                activity.avg_vertical_oscillation = overview.get('avg_vertical_oscillation')
                activity.avg_ground_contact_time = overview.get('avg_ground_contact_time')
                activity.sport_type = overview.get('sport_type')
                activity.trackpoints = len(points)

                activity.calories = estimate_calories(points, duration, distance)
                activity.training_load = calculate_training_load(points, duration)

                # Recompute start coordinates
                activity.start_lat = None
                activity.start_lon = None
                for p in points:
                    if p.get('lat') and p.get('lon'):
                        try:
                            activity.start_lat = float(p['lat'])
                            activity.start_lon = float(p['lon'])
                        except (TypeError, ValueError):
                            activity.start_lat = None
                            activity.start_lon = None
                        break

                # Optional weather re-fetch (online call)
                if include_weather and activity.start_lat and activity.start_lon and activity.date:
                    yield f"data: {_json.dumps({'type': 'progress', 'index': idx, 'total': total, 'name': activity.name or 'Unnamed', 'phase': 'weather'})}\n\n"
                    weather = fetch_weather(activity.start_lat, activity.start_lon, activity.date)
                    if weather:
                        activity.weather_temp = weather.get('temp_c')
                        activity.weather_desc = weather.get('description')

                # Rebuild best efforts and HR zones from current data
                BestEffort.query.filter_by(activity_id=activity.id).delete()
                HrZone.query.filter_by(activity_id=activity.id).delete()

                for e in detect_best_efforts(points):
                    db.session.add(BestEffort(
                        activity_id=activity.id,
                        distance_name=e['distance_name'],
                        distance_m=e['distance_m'],
                        elapsed_seconds=e['elapsed_seconds'],
                        pace=e['pace'],
                        avg_hr=e['avg_hr'],
                        start_km=e['start_km'],
                        is_record=False,
                        was_record_at_time=False,
                    ))

                for z in calculate_hr_zones(points):
                    db.session.add(HrZone(
                        activity_id=activity.id,
                        zone=z['zone'],
                        zone_name=z['zone_name'],
                        seconds=z['seconds'],
                        pct=z['pct'],
                    ))

                # Auto-detect segments for tempo/interval runs
                if activity.run_type in ('tempo', 'interval'):
                    from laps import auto_detect_segments
                    import json as _json2
                    segments = auto_detect_segments(points, activity.run_type)
                    activity.segments_json = _json2.dumps(segments) if segments else None
                else:
                    activity.segments_json = None

                processed += 1
            except Exception:
                failed += 1

        # Recompute all-time records from rebuilt efforts
        yield f"data: {_json.dumps({'type': 'progress', 'index': total, 'total': total, 'name': 'Finalizing records...', 'phase': 'records'})}\n\n"
        _reelect_all_records()

        # Recompute relative effort chronologically by activity timestamp
        yield f"data: {_json.dumps({'type': 'progress', 'index': total, 'total': total, 'name': 'Recalculating relative effort...', 'phase': 'relative_effort'})}\n\n"
        for a in Activity.query.order_by(Activity.date.asc()).all():
            a.relative_effort = calculate_relative_effort(
                a.distance_km or 0,
                a.duration_seconds or 0,
                a.training_load,
                a.date,
                avg_speed_kmh=a.avg_speed,
                elevation_gain_m=a.elevation_gain,
                temp_c=a.weather_temp,
            )

        db.session.commit()

        yield f"data: {_json.dumps({'type': 'done', 'total': total, 'processed': processed, 'skipped': skipped, 'failed': failed})}\n\n"

    from flask import Response, stream_with_context
    return Response(stream_with_context(generate()), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/trim/<activity_id>', methods=['POST'])
def api_trim_activity(activity_id):
    """Trim trackpoints from start/end by trackpoint count, then recalculate metrics."""
    activity = Activity.query.get(activity_id)
    if not activity:
        return jsonify({'error': 'Activity not found'}), 404

    data = request.get_json() or {}
    trim_start_pts = int(data.get('trim_start_pts', 0))
    trim_end_pts = int(data.get('trim_end_pts', 0))

    if trim_start_pts < 0 or trim_end_pts < 0:
        return jsonify({'error': 'Trim values must be non-negative'}), 400

    try:
        if not activity.gpx_content:
            return jsonify({'error': 'Activity has no GPX data'}), 400

        points, _ = parse_gpx(activity.gpx_content.encode('utf-8'))
        if not points or len(points) < 2:
            return jsonify({'error': 'Activity has insufficient trackpoints'}), 400

        total = len(points)
        if trim_start_pts >= total or trim_end_pts >= total:
            return jsonify({'error': 'Trim amount exceeds total trackpoints'}), 400
        if trim_start_pts + trim_end_pts >= total - 1:
            return jsonify({'error': 'Combined trim exceeds activity length'}), 400

        end_idx = total - trim_end_pts if trim_end_pts else total
        trimmed_points = points[trim_start_pts:end_idx]

        if not trimmed_points or len(trimmed_points) < 2:
            return jsonify({'error': 'No points remain after trimming'}), 400

        overview = calculate_overview(trimmed_points)

        activity.distance_km = overview.get('distance', 0)
        activity.duration_seconds = (trimmed_points[-1]['time'] - trimmed_points[0]['time']).total_seconds()
        activity.avg_pace = overview.get('avg_pace')
        activity.avg_hr = overview.get('avg_hr')
        activity.max_hr = overview.get('max_hr')
        activity.min_hr = overview.get('min_hr')
        activity.avg_cadence = overview.get('avg_cad')
        activity.max_cadence = overview.get('max_cad')
        activity.elevation_gain = overview.get('elevation_gain', 0)
        activity.elevation_loss = overview.get('elevation_loss', 0)
        activity.max_elevation = overview.get('max_elevation')
        activity.min_elevation = overview.get('min_elevation')
        activity.trackpoints = overview.get('trackpoints', 0)
        activity.avg_speed = overview.get('avg_speed')
        activity.max_speed = overview.get('max_speed')
        activity.sport_type = overview.get('sport_type')
        if overview.get('avg_temp') is not None:
            activity.avg_temp = overview.get('avg_temp')
        if overview.get('avg_power') is not None:
            activity.avg_power = overview.get('avg_power')
            activity.max_power = overview.get('max_power')
        if overview.get('avg_stride_length') is not None:
            activity.avg_stride_length = overview.get('avg_stride_length')
        if overview.get('avg_vertical_oscillation') is not None:
            activity.avg_vertical_oscillation = overview.get('avg_vertical_oscillation')
        if overview.get('avg_ground_contact_time') is not None:
            activity.avg_ground_contact_time = overview.get('avg_ground_contact_time')

        from analysis import calculate_training_load, calculate_relative_effort, detect_best_efforts, calculate_hr_zones
        activity.training_load = calculate_training_load(trimmed_points, activity.duration_seconds)
        activity.trim_start_m = trim_start_pts  # kept for legacy
        activity.trim_end_m = trim_end_pts
        activity.trim_start_pts = trim_start_pts
        activity.trim_end_pts = trim_end_pts

        activity.relative_effort = calculate_relative_effort(
            activity.distance_km or 0,
            activity.duration_seconds or 0,
            activity.training_load,
            activity.date,
        )

        BestEffort.query.filter_by(activity_id=activity.id).delete()
        HrZone.query.filter_by(activity_id=activity.id).delete()

        for e in detect_best_efforts(trimmed_points):
            db.session.add(BestEffort(
                activity_id=activity.id,
                distance_name=e['distance_name'],
                distance_m=e['distance_m'],
                elapsed_seconds=e['elapsed_seconds'],
                pace=e['pace'],
                avg_hr=e['avg_hr'],
                start_km=e['start_km'],
                is_record=False,
                was_record_at_time=False,
            ))

        for z in calculate_hr_zones(trimmed_points):
            db.session.add(HrZone(
                activity_id=activity.id,
                zone=z['zone'],
                zone_name=z['zone_name'],
                seconds=z['seconds'],
                pct=z['pct'],
            ))

        db.session.commit()

        # Re-elect PRs globally so the next-fastest run is promoted
        _reelect_all_records()

        return jsonify({
            'message': 'Activity trimmed and recalculated',
            'activity_id': activity.id,
            'trim_start_pts': trim_start_pts,
            'trim_end_pts': trim_end_pts,
            'total_trackpoints': total,
            'duration_seconds': activity.duration_seconds,
            'distance_km': activity.distance_km,
            'relative_effort': activity.relative_effort,
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    app.run(host='0.0.0.0', debug=True)
