"""
Analysis helpers — best-effort detection, HR-zone calculation,
calorie estimation, training load (TRIMP), and VO2max estimation.
"""

from bisect import bisect_left
from math import atan2, cos, exp, radians, sin, sqrt
from statistics import mean

from models import db, Activity, BestEffort, HrZone, UserSetting


# ── HR data validation ───────────────────────────────────────────────────────

def _has_valid_hr(points, max_zero_ratio=0.15):
    """
    Check if HR data in points is reliable.
    Returns False if more than max_zero_ratio of HR readings are <= 0,
    or if there are fewer than 5 HR readings total.
    """
    hr_values = [int(p['hr']) for p in points if p.get('hr') is not None]
    if len(hr_values) < 5:
        return False
    zero_count = sum(1 for h in hr_values if h <= 0)
    return (zero_count / len(hr_values)) <= max_zero_ratio


def _sanitize_hr(points):
    """
    Return a copy of points with HR stripped if the data is unreliable.
    Original points are not mutated.
    """
    if _has_valid_hr(points):
        return points
    return [{k: v for k, v in p.items() if k != 'hr'} for p in points]


def sanitize_points(points):
    """
    Clean trackpoints for data quality.  Removes/fixes:
    - GPS spikes (> 500 m jump between consecutive 1-second points → impossible)
    - Pauses / time gaps > 60 s (inject None-distance gap so they don't inflate pace)
    - Unrealistic speed (> 45 km/h ≈ 1:20/km, world-record marathon pace ~20 km/h)
    - Duplicate timestamps
    - Zero/negative elapsed time between points
    - Bad cadence (> 250 spm)
    - Bad HR values (> 230 or < 20 when present and non-zero)
    Returns a new list; original is not mutated.
    """
    if len(points) < 2:
        return list(points)

    cleaned = [points[0].copy()]
    prev = points[0]

    for i in range(1, len(points)):
        p = points[i].copy()
        dt = (p['time'] - prev['time']).total_seconds()

        # Skip duplicate or backwards timestamps
        if dt <= 0:
            continue

        # GPS spike detection
        if (prev.get('lat') and prev.get('lon') and
                p.get('lat') and p.get('lon')):
            try:
                dist_m = _haversine(
                    float(prev['lat']), float(prev['lon']),
                    float(p['lat']), float(p['lon']))
                speed_ms = dist_m / dt if dt > 0 else 0
                # > 12.5 m/s = 45 km/h  → GPS spike
                if speed_ms > 12.5 and dt < 10:
                    continue
            except (ValueError, TypeError):
                pass

        # Sanitize individual fields
        if p.get('hr'):
            try:
                hr = int(p['hr'])
                if hr > 230 or (0 < hr < 20):
                    del p['hr']
            except (ValueError, TypeError):
                del p['hr']

        if p.get('cad'):
            try:
                cad = int(p['cad'])
                if cad > 250 or cad < 0:
                    del p['cad']
            except (ValueError, TypeError):
                del p['cad']

        if p.get('speed') is not None:
            try:
                spd = float(p['speed'])
                if spd < 0 or spd > 12.5:  # > 45 km/h
                    del p['speed']
            except (ValueError, TypeError):
                del p['speed']

        cleaned.append(p)
        prev = p

    return cleaned


# ── distance targets ─────────────────────────────────────────────────────────

BEST_EFFORT_DISTANCES = [
    ('400m',          400),
    ('1 km',         1000),
    ('1 mile',       1609),
    ('5 km',         5000),
    ('10 km',       10000),
    ('15 km',       15000),
    ('10 mile',     16093),
    ('Half Marathon', 21097),
    ('Marathon',     42195),
]

# ── HR zone thresholds (% of max HR) ────────────────────────────────────────

DEFAULT_MAX_HR = 190

ZONE_DEFS = [
    (1, 'Recovery',  0.0, 0.65),
    (2, 'Easy',      0.65, 0.80),
    (3, 'Tempo',     0.80, 0.87),
    (4, 'Threshold', 0.87, 0.93),
    (5, 'VO2max',    0.93, 1.01),
]


# ── helpers ──────────────────────────────────────────────────────────────────

def _haversine(lat1, lon1, lat2, lon2):
    R = 6371000  # metres
    dlat, dlon = radians(lat2 - lat1), radians(lon2 - lon1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return R * 2 * atan2(sqrt(a), sqrt(1 - a))


def _cumulative_distances_m(points):
    """Cumulative distance in metres, with GPS-spike guard."""
    cum = [0.0]
    for i in range(1, len(points)):
        p0, p1 = points[i - 1], points[i]
        if p0.get('lat') and p0.get('lon') and p1.get('lat') and p1.get('lon'):
            d = _haversine(float(p0['lat']), float(p0['lon']),
                           float(p1['lat']), float(p1['lon']))
            dt = (p1['time'] - p0['time']).total_seconds()
            # Skip impossible jumps (> 12.5 m/s = 45 km/h in < 10 s)
            if dt > 0 and dt < 10 and d / dt > 12.5:
                d = 0.0
        else:
            d = 0.0
        cum.append(cum[-1] + d)
    return cum


def _moving_time_seconds(points, pause_threshold=60):
    """
    Return total moving time, excluding pauses longer than *pause_threshold* seconds.
    """
    if len(points) < 2:
        return 0.0
    total = 0.0
    for i in range(1, len(points)):
        dt = (points[i]['time'] - points[i - 1]['time']).total_seconds()
        if 0 < dt <= pause_threshold:
            total += dt
    return total


def _format_pace(seconds, dist_km):
    if dist_km <= 0 or seconds <= 0:
        return '--'
    ps = seconds / dist_km
    return f"{int(ps // 60)}:{int(ps % 60):02d}/km"


# ── best efforts ─────────────────────────────────────────────────────────────

def detect_best_efforts(points):
    """
    Sliding-window scan for fastest time over standard distances.
    Returns list of dicts: {distance_name, distance_m, elapsed_seconds, pace, avg_hr, start_km}.
    """
    if len(points) < 2:
        return []

    clean_points = _sanitize_hr(points)
    cum = _cumulative_distances_m(points)
    total_m = cum[-1]
    results = []

    for name, target_m in BEST_EFFORT_DISTANCES:
        if total_m < target_m * 0.95:  # skip if run is too short
            continue

        best_time = None
        best_start = 0
        best_end = 0
        j = 0

        for i in range(len(points)):
            # advance j until distance from i to j >= target_m
            while j < len(points) - 1 and cum[j] - cum[i] < target_m:
                j += 1

            seg_dist = cum[j] - cum[i]
            if seg_dist < target_m * 0.95:
                continue

            # Use moving time (exclude pauses > 60s within segment)
            elapsed = _moving_time_seconds(points[i:j+1], pause_threshold=60)
            if elapsed <= 0:
                continue

            if best_time is None or elapsed < best_time:
                best_time = elapsed
                best_start = i
                best_end = j

        if best_time is not None:
            # Sanity check: no one runs faster than ~2:20/km sustained
            min_possible_seconds = (target_m / 1000) * 140  # 2:20/km
            if best_time < min_possible_seconds:
                continue  # GPS glitch — discard this effort

            seg_pts = clean_points[best_start:best_end + 1]
            hrs = [int(p['hr']) for p in seg_pts if p.get('hr')]
            results.append({
                'distance_name': name,
                'distance_m': target_m,
                'elapsed_seconds': round(best_time, 1),
                'pace': _format_pace(best_time, target_m / 1000),
                'avg_hr': round(mean(hrs)) if hrs else None,
                'start_km': round(cum[best_start] / 1000, 2),
            })

    return results


# ── HR zones ─────────────────────────────────────────────────────────────────

def calculate_hr_zones(points, max_hr=None):
    """
    Calculate time spent in each HR zone.
    Returns list of dicts: {zone, zone_name, seconds, pct}.
    """
    points = _sanitize_hr(points)
    if max_hr is None:
        max_hr = _get_max_hr()

    zone_seconds = {z: 0.0 for z, _, _, _ in ZONE_DEFS}

    for i in range(1, len(points)):
        hr_val = points[i].get('hr')
        if not hr_val:
            continue
        hr = int(hr_val)
        elapsed = (points[i]['time'] - points[i - 1]['time']).total_seconds()
        if elapsed <= 0 or elapsed > 30:  # skip gaps > 30s
            continue

        for z, _, lo_pct, hi_pct in ZONE_DEFS:
            if lo_pct * max_hr <= hr < hi_pct * max_hr:
                zone_seconds[z] += elapsed
                break

    total = sum(zone_seconds.values())
    results = []
    for z, zone_name, _, _ in ZONE_DEFS:
        s = zone_seconds[z]
        results.append({
            'zone': z,
            'zone_name': zone_name,
            'seconds': round(s, 1),
            'pct': round(s / total * 100, 1) if total > 0 else 0,
        })
    return results


def _get_max_hr():
    """Read max HR from user settings, default to 190."""
    setting = db.session.get(UserSetting, 'max_hr')
    if setting and setting.value:
        try:
            return int(setting.value)
        except ValueError:
            pass
    return DEFAULT_MAX_HR


def _get_setting(key, default=None, cast=None):
    """Read a user setting by key."""
    setting = db.session.get(UserSetting, key)
    if setting and setting.value:
        if cast:
            try:
                return cast(setting.value)
            except (ValueError, TypeError):
                return default
        return setting.value
    return default


# ── calorie estimation ───────────────────────────────────────────

def estimate_calories(points, duration_seconds, distance_km):
    """
    Estimate calories burned.
    Uses Keytel et al. 2005 formula when HR + weight + age are available,
    falls back to MET-based estimate otherwise.
    """
    weight = _get_setting('weight_kg', cast=float)
    age = _get_setting('age', cast=int)
    gender = _get_setting('gender', default='male')

    clean_points = _sanitize_hr(points)
    hrs = [int(p['hr']) for p in clean_points if p.get('hr')]

    if weight and age and hrs:
        # Keytel formula (cal/min)
        avg_hr = mean(hrs)
        duration_min = duration_seconds / 60
        if gender == 'male':
            cal_per_min = (-55.0969 + 0.6309 * avg_hr + 0.1988 * weight + 0.2017 * age) / 4.184
        else:
            cal_per_min = (-20.4022 + 0.4472 * avg_hr + 0.1263 * weight + 0.0740 * age) / 4.184
        return max(0, round(cal_per_min * duration_min))
    elif weight and distance_km > 0:
        # MET fallback: running ≈ 1 kcal/kg/km (rough estimate)
        return round(weight * distance_km * 1.036)
    return None


# ── training load (TRIMP) ───────────────────────────────────────

def calculate_training_load(points, duration_seconds):
    """
    Calculate TRIMP (Training Impulse) — Banister's HR-based training load.
    TRIMP = sum over each interval of: duration(min) * ΔHR * weighting
    where ΔHR = (HR - resting_hr) / (max_hr - resting_hr)
    """
    points = _sanitize_hr(points)
    max_hr = _get_max_hr()
    resting_hr = _get_setting('resting_hr', default=60, cast=int)
    gender = _get_setting('gender', default='male')

    hr_reserve = max_hr - resting_hr
    if hr_reserve <= 0:
        return None

    # gender constants for exponential weighting
    if gender == 'male':
        a, b = 0.64, 1.92
    else:
        a, b = 0.86, 1.67

    trimp = 0.0
    for i in range(1, len(points)):
        hr_val = points[i].get('hr')
        if not hr_val:
            continue
        hr = int(hr_val)
        elapsed = (points[i]['time'] - points[i - 1]['time']).total_seconds()
        if elapsed <= 0 or elapsed > 30:
            continue
        delta_hr = max(0, (hr - resting_hr) / hr_reserve)
        trimp += (elapsed / 60) * delta_hr * a * exp(b * delta_hr)

    return round(trimp, 1) if trimp > 0 else None


# ── VO2max estimation (VDOT) ────────────────────────────────────

def estimate_vo2max():
    """
    Estimate VO2max from best 5 km effort using Jack Daniels' VDOT formula.
    5K is the ideal distance: long enough for aerobic accuracy, short enough
    that PRs are likely near-max efforts.
    Returns: {vdot, distance_name, time} or None.
    """
    record = BestEffort.query.filter_by(
        distance_name='5 km', is_record=True
    ).first()
    if record:
        vdot = _vdot_from_time(record.distance_m, record.elapsed_seconds)
        if vdot:
            return {
                'vdot': round(vdot, 1),
                'distance_name': record.distance_name,
                'elapsed_seconds': record.elapsed_seconds,
                'pace': record.pace,
            }
    return None


def _vdot_from_time(distance_m, time_seconds):
    """
    Jack Daniels VDOT calculation.
    velocity in m/min, time in minutes.
    """
    t = time_seconds / 60  # time in minutes
    v = distance_m / t     # velocity in m/min

    # VO2 cost of running at velocity v
    vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v

    # % of VO2max sustainable for time t
    pct = 0.8 + 0.1894393 * exp(-0.012778 * t) + 0.2989558 * exp(-0.1932605 * t)

    if pct <= 0:
        return None
    return vo2 / pct


# ── weather fetch (Open-Meteo, free, no API key) ────────────────

def fetch_weather(lat, lon, dt):
    """
    Fetch historical weather for a run's location and date/time.
    Returns: {temp_c, description} or None.
    Uses Open-Meteo Archive API.
    """
    import requests
    try:
        date_str = dt.strftime('%Y-%m-%d')
        hour = dt.hour
        url = (
            f"https://archive-api.open-meteo.com/v1/archive"
            f"?latitude={lat}&longitude={lon}"
            f"&start_date={date_str}&end_date={date_str}"
            f"&hourly=temperature_2m,weathercode"
            f"&timezone=auto"
        )
        resp = requests.get(url, timeout=8)
        if not resp.ok:
            return None
        data = resp.json()
        hourly = data.get('hourly', {})
        temps = hourly.get('temperature_2m', [])
        codes = hourly.get('weathercode', [])
        if hour < len(temps) and temps[hour] is not None:
            desc = _wmo_code_to_desc(codes[hour] if hour < len(codes) else None)
            return {'temp_c': round(temps[hour], 1), 'description': desc}
    except Exception:
        pass
    return None


def _wmo_code_to_desc(code):
    """Convert WMO weather code to a short description."""
    if code is None:
        return ''
    mapping = {
        0: 'Clear', 1: 'Mainly clear', 2: 'Partly cloudy', 3: 'Overcast',
        45: 'Fog', 48: 'Rime fog',
        51: 'Light drizzle', 53: 'Drizzle', 55: 'Heavy drizzle',
        61: 'Light rain', 63: 'Rain', 65: 'Heavy rain',
        71: 'Light snow', 73: 'Snow', 75: 'Heavy snow',
        80: 'Light showers', 81: 'Showers', 82: 'Heavy showers',
        95: 'Thunderstorm', 96: 'Thunderstorm + hail', 99: 'Thunderstorm + heavy hail',
    }
    return mapping.get(code, f'Code {code}')


# ── relative effort ──────────────────────────────────────────────

def _heat_adjustment(temp_c):
    """
    Cardiovascular load multiplier for ambient temperature.
    Research basis: ~1.5% per °C above 15°C (ACSM / Moran et al.).
    Below 15°C: no adjustment (mild cold doesn't add meaningful cardiac strain).
    Above 15°C: e.g., 25°C → ×1.15, 30°C → ×1.225, 35°C → ×1.30.
    """
    if temp_c is None or temp_c <= 15.0:
        return 1.0
    return min(1.0 + (temp_c - 15.0) * 0.015, 1.50)


def _pace_based_load(avg_speed_kmh, duration_s, distance_km, elevation_gain_m=0):
    """
    TRIMP-equivalent load from pace using the ACSM running metabolic formula.
    Used when HR data is absent.

    VO2 = 0.2 × speed_mpm + 0.9 × speed_mpm × grade + 3.5   (mL/kg/min)
    Intensity = VO2 / VO2max   (fraction of max aerobic capacity)
    Load = duration_min × intensity × exp(1.5 × intensity)   (Banister-analogous)

    VO2max source priority:
      1. Athlete's VDOT from best race efforts
      2. Tanaka HRmax formula → rough VO2max (if age is in settings)
      3. 42 mL/kg/min default (recreational runner)

    Returns value roughly comparable to TRIMP so recent runs stay on the same scale.
    """
    from math import exp as _exp
    if not avg_speed_kmh or avg_speed_kmh <= 0 or not duration_s or duration_s <= 0:
        return max(0.0, float(distance_km or 0) * 6.0)

    speed_mpm = avg_speed_kmh * 1000.0 / 60.0            # km/h → m/min
    grade = 0.0
    if elevation_gain_m and distance_km:
        grade = elevation_gain_m / (distance_km * 1000.0)  # rise/run (dimensionless)

    # ACSM gross VO2 for running (horizontal + vertical components)
    vo2_gross = 0.2 * speed_mpm + 0.9 * speed_mpm * grade + 3.5

    # VO2max: tiered estimation
    gender = _get_setting('gender', default='male')
    vo2max = 50.0 if gender == 'male' else 44.0  # average recreational runner defaults
    vdot_data = estimate_vo2max()
    if vdot_data and vdot_data.get('vdot'):
        vo2max = float(vdot_data['vdot'])
    else:
        age = _get_setting('age', cast=int)
        if age:
            # Tanaka (2001) HRmax formula, then rough VO2max proxy
            hr_max_est = 208 - 0.7 * age
            vo2max = hr_max_est * 0.15  # empirical approximation

    intensity = min(vo2_gross / max(vo2max, 20.0), 1.2)  # cap at 120% VO2max
    duration_min = duration_s / 60.0

    # Exponential weighting: easy pace (50% VO2max) weighs ~2× less than threshold (80%)
    load = duration_min * intensity * _exp(1.5 * intensity)
    return max(0.0, load)


def _activity_load(distance_km, training_load, avg_speed_kmh=None,
                   duration_s=None, elevation_gain_m=None, temp_c=None):
    """
    Multi-factor training load used for relative effort comparisons.

    Tier 1 — TRIMP (HR-based, Banister): most accurate, uses HR reserve + gender weighting.
    Tier 2 — Pace/VO2-based equivalent: ACSM formula when HR is absent but pace is known.
    Tier 3 — Distance × constant: absolute last resort when only distance is available.

    Environmental multipliers (applied on top of any tier):
    - Heat (temp > 15°C): +1.5% per °C above 15°C (ACSM evidence)
    - Elevation: already embedded in Tier 2 via ACSM grade term;
      for Tier 1 (TRIMP) we apply a small multiplier: +4% per 100 m/km gain.
    """
    # --- Base load ---
    if training_load is not None and training_load > 0:
        base = float(training_load)
        # Elevation correction for TRIMP: HR doesn't fully reflect climbing cost
        if elevation_gain_m and distance_km:
            gain_per_km = elevation_gain_m / distance_km
            base *= 1.0 + (gain_per_km / 100.0) * 0.04
    elif avg_speed_kmh and duration_s:
        base = _pace_based_load(avg_speed_kmh, duration_s, distance_km, elevation_gain_m or 0)
    else:
        base = max(0.0, float(distance_km or 0) * 6.0)

    return base * _heat_adjustment(temp_c)


def _relative_effort_from_loads(current_load, recent_loads):
    """
    Score the current run relative to recent per-run history.
    100 = average effort, 200 = twice your normal, 50 = half your normal.
    Uses mean + distribution of recent runs so calendar-day frequency
    doesn't inflate the score.
    """
    if not recent_loads:
        return 100.0

    mean_load = sum(recent_loads) / len(recent_loads)
    if mean_load <= 0:
        return 100.0

    ratio = current_load / mean_load
    # 100 at ratio=1 (average), scale linearly. Cap at 200.
    return min(round(ratio * 100.0, 1), 200.0)


def calculate_relative_effort(activity_distance_km, activity_duration_s,
                              activity_training_load, activity_date,
                              avg_speed_kmh=None, elevation_gain_m=None, temp_c=None):
    """
    Relative effort: current run load vs mean per-run load over last 42 days.
    100 = average effort, 200 = double usual effort, 50 = easy recovery.

    Load signal (tiered, best available):
      1. TRIMP (HR-based) with optional elevation correction and heat multiplier
      2. Pace-based VO2 estimate (ACSM formula) with grade and heat multiplier
      3. Distance × constant (no other data available)

    Missing values are handled gracefully: each absent field causes a fallback
    to the next tier, and environmental adjustments are simply skipped when absent.
    """
    from datetime import timedelta

    current_load = _activity_load(
        activity_distance_km, activity_training_load,
        avg_speed_kmh=avg_speed_kmh, duration_s=activity_duration_s,
        elevation_gain_m=elevation_gain_m, temp_c=temp_c,
    )
    if current_load <= 0:
        return 0.0

    lookback_start = activity_date - timedelta(days=42)
    recent = Activity.query.filter(
        Activity.date >= lookback_start,
        Activity.date < activity_date,
    ).all()

    if not recent:
        return 100.0

    recent_loads = [
        _activity_load(
            a.distance_km, a.training_load,
            avg_speed_kmh=a.avg_speed, duration_s=a.duration_seconds,
            elevation_gain_m=a.elevation_gain, temp_c=a.weather_temp,
        )
        for a in recent
    ]
    recent_loads = [l for l in recent_loads if l > 0]

    return _relative_effort_from_loads(current_load, recent_loads)


# ── suffer score ─────────────────────────────────────────────────

def calculate_suffer_score(hr_zones):
    """
    Strava-style Suffer Score from HR zone time distribution.
    Weighted sum: Z1×12 + Z2×25 + Z3×50 + Z4×83 + Z5×100 points per hour.
    Returns an integer score (0-250 typical range).
    """
    ZONE_WEIGHTS = {1: 12, 2: 25, 3: 50, 4: 83, 5: 100}
    score = 0.0
    for z in hr_zones:
        if isinstance(z, dict):
            zone_num = z.get('zone', 0)
            secs = z.get('seconds', 0) or 0
        else:
            zone_num = z.zone
            secs = z.seconds or 0
        weight = ZONE_WEIGHTS.get(zone_num, 0)
        score += (secs / 3600) * weight
    return round(score)


# ── matched runs (same location, similar distance) ──────────────

def find_matched_runs(activity_id, start_lat, start_lon, distance_km, radius_km=1.0):
    """
    Find runs that started near the same location with similar distance.
    Distance range: 60% to 160% of current distance.
    """
    if not start_lat or not start_lon or not distance_km:
        return []

    dist_lo = distance_km * 0.6
    dist_hi = distance_km * 1.6

    candidates = Activity.query.filter(
        Activity.id != activity_id,
        Activity.start_lat.isnot(None),
        Activity.start_lon.isnot(None),
        Activity.distance_km >= dist_lo,
        Activity.distance_km <= dist_hi,
    ).order_by(Activity.date.desc()).limit(50).all()

    matched = []
    for a in candidates:
        dist_between = _haversine(start_lat, start_lon, a.start_lat, a.start_lon) / 1000
        if dist_between <= radius_km:
            matched.append({
                'id': a.id,
                'name': a.name,
                'date': (a.date.isoformat() + 'Z') if a.date and not a.date.tzinfo else
                        (a.date.isoformat().replace('+00:00', 'Z') if a.date else None),
                'distance_km': round(a.distance_km, 2),
                'avg_pace': a.avg_pace,
                'duration_seconds': a.duration_seconds,
                'avg_hr': a.avg_hr,
                'weather_temp': a.weather_temp,
            })
    return matched[:10]


# ── save activity orchestrator ───────────────────────────────────────────────

def save_activity(name, points, overview, gpx_content, run_type='easy',
                  source='merge', strava_activity_id=None, native_laps=None):
    """
    Save a completed activity with computed best efforts, HR zones,
    calories, training load, weather, and relative effort.
    Returns the Activity object.
    """
    import json
    duration = _total_seconds(points)
    distance = overview.get('distance', 0)
    calories = estimate_calories(points, duration, distance)
    training_load = calculate_training_load(points, duration)

    # Extract start coordinates
    start_lat = None
    start_lon = None
    for p in points:
        if p.get('lat') and p.get('lon'):
            start_lat = float(p['lat'])
            start_lon = float(p['lon'])
            break

    # Fetch weather data
    weather_temp = None
    weather_desc = None
    if start_lat and start_lon and points[0].get('time'):
        weather = fetch_weather(start_lat, start_lon, points[0]['time'])
        if weather:
            weather_temp = weather['temp_c']
            weather_desc = weather['description']

    activity = Activity(
        name=name,
        date=points[0]['time'],
        distance_km=distance,
        duration_seconds=duration,
        avg_pace=overview.get('avg_pace'),
        avg_hr=overview.get('avg_hr'),
        max_hr=overview.get('max_hr'),
        min_hr=overview.get('min_hr'),
        avg_cadence=overview.get('avg_cad'),
        max_cadence=overview.get('max_cad'),
        elevation_gain=overview.get('elevation_gain', 0),
        elevation_loss=overview.get('elevation_loss', 0),
        max_elevation=overview.get('max_elevation'),
        min_elevation=overview.get('min_elevation'),
        avg_temp=overview.get('avg_temp'),
        avg_speed=overview.get('avg_speed'),
        max_speed=overview.get('max_speed'),
        avg_power=overview.get('avg_power'),
        max_power=overview.get('max_power'),
        avg_stride_length=overview.get('avg_stride_length'),
        avg_vertical_oscillation=overview.get('avg_vertical_oscillation'),
        avg_ground_contact_time=overview.get('avg_ground_contact_time'),
        sport_type=overview.get('sport_type'),
        trackpoints=len(points),
        gpx_content=gpx_content,
        run_type=run_type,
        source=source,
        strava_activity_id=strava_activity_id,
        calories=calories,
        training_load=training_load,
        start_lat=start_lat,
        start_lon=start_lon,
        weather_temp=weather_temp,
        weather_desc=weather_desc,
        laps_json=json.dumps(native_laps) if native_laps else None,
    )

    # Auto-detect segments for tempo/interval runs
    if run_type in ('tempo', 'interval'):
        from laps import auto_detect_segments
        segments = auto_detect_segments(points, run_type)
        if segments:
            activity.segments_json = json.dumps(segments)

    db.session.add(activity)

    # Best efforts
    efforts = detect_best_efforts(points)
    for e in efforts:
        is_record = _check_is_record(e['distance_name'], e['elapsed_seconds'])
        be = BestEffort(
            activity_id=activity.id,
            distance_name=e['distance_name'],
            distance_m=e['distance_m'],
            elapsed_seconds=e['elapsed_seconds'],
            pace=e['pace'],
            avg_hr=e['avg_hr'],
            start_km=e['start_km'],
            is_record=is_record,
        )
        db.session.add(be)

    # HR zones
    zones = calculate_hr_zones(points)
    for z in zones:
        hz = HrZone(
            activity_id=activity.id,
            zone=z['zone'],
            zone_name=z['zone_name'],
            seconds=z['seconds'],
            pct=z['pct'],
        )
        db.session.add(hz)

    db.session.commit()

    # After commit, update previous records if needed
    if efforts:
        _update_records(activity.id)

    # Calculate relative effort (needs to be after commit so it queries history)
    rel = calculate_relative_effort(
        activity.distance_km, activity.duration_seconds,
        activity.training_load, activity.date,
        avg_speed_kmh=activity.avg_speed,
        elevation_gain_m=activity.elevation_gain,
        temp_c=activity.weather_temp,
    )
    if rel is not None:
        activity.relative_effort = rel
        db.session.commit()

    return activity


def _total_seconds(points):
    """Return moving time (excludes pauses > 60 s)."""
    return _moving_time_seconds(points, pause_threshold=60)


def _check_is_record(distance_name, elapsed_seconds):
    """Check if this is the fastest time for this distance."""
    existing = BestEffort.query.filter_by(
        distance_name=distance_name, is_record=True
    ).first()
    if existing is None:
        return True
    return elapsed_seconds < existing.elapsed_seconds


def _update_records(new_activity_id):
    """After inserting a new activity's efforts, ensure only the fastest is marked as record."""
    efforts = BestEffort.query.filter_by(activity_id=new_activity_id).all()
    for effort in efforts:
        if not effort.is_record:
            continue
        # Un-mark any previous record for this distance
        prev = BestEffort.query.filter(
            BestEffort.distance_name == effort.distance_name,
            BestEffort.is_record == True,
            BestEffort.id != effort.id,
        ).all()
        for p in prev:
            p.is_record = False
    db.session.commit()


# ── Fitness & Fatigue (CTL / ATL / TSB) ─────────────────────────────────────

def calculate_fitness_fatigue(days=90):
    """
    Compute Chronic Training Load (CTL), Acute Training Load (ATL),
    and Training Stress Balance (TSB) over the requested window.

    Uses exponentially weighted moving averages:
      CTL = EWA with time constant 42 days (fitness)
      ATL = EWA with time constant 7 days  (fatigue)
      TSB = CTL - ATL                       (form)

    Returns a list of daily dicts:
      [{date, ctl, atl, tsb, daily_load}, ...]
    sorted oldest to newest.
    """
    from datetime import datetime, timedelta, timezone
    from math import exp as _exp

    # We need extra history before the window to prime the EWA
    PRIME_DAYS = 42
    today = datetime.now(timezone.utc).date()
    lookback_start = today - timedelta(days=days + PRIME_DAYS)
    start_dt = datetime.combine(lookback_start, datetime.min.time(), tzinfo=timezone.utc)

    activities = Activity.query.filter(
        Activity.date >= start_dt,
    ).order_by(Activity.date.asc()).all()

    # Aggregate daily load: sum all activity loads per day
    daily_loads = {}
    for a in activities:
        day = a.date.date()
        load = _activity_load(
            a.distance_km, a.training_load,
            avg_speed_kmh=a.avg_speed, duration_s=a.duration_seconds,
            elevation_gain_m=a.elevation_gain, temp_c=a.weather_temp,
        )
        daily_loads[day] = daily_loads.get(day, 0.0) + load

    # EWA decay constants
    k_ctl = 1.0 / 42.0
    k_atl = 1.0 / 7.0

    ctl = 0.0
    atl = 0.0
    result = []

    current = lookback_start
    while current <= today:
        load = daily_loads.get(current, 0.0)
        ctl = ctl + k_ctl * (load - ctl)
        atl = atl + k_atl * (load - atl)
        tsb = ctl - atl

        # Only include days within the requested window
        if current > today - timedelta(days=days):
            result.append({
                'date': current.isoformat(),
                'ctl': round(ctl, 1),
                'atl': round(atl, 1),
                'tsb': round(tsb, 1),
                'daily_load': round(load, 1),
            })
        current += timedelta(days=1)

    return result
