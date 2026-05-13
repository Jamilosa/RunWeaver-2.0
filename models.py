"""Database models for the activity dashboard."""

import uuid
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def _uuid():
    return str(uuid.uuid4())


class Activity(db.Model):
    __tablename__ = 'activities'

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    name = db.Column(db.Text, nullable=False)
    date = db.Column(db.DateTime(timezone=True), nullable=False)
    distance_km = db.Column(db.Float, nullable=False, default=0)
    duration_seconds = db.Column(db.Float, nullable=False, default=0)
    avg_pace = db.Column(db.Text)
    avg_hr = db.Column(db.Integer)
    max_hr = db.Column(db.Integer)
    min_hr = db.Column(db.Integer)
    avg_cadence = db.Column(db.Integer)
    max_cadence = db.Column(db.Integer)
    elevation_gain = db.Column(db.Float, default=0)
    elevation_loss = db.Column(db.Float, default=0)
    max_elevation = db.Column(db.Float)
    min_elevation = db.Column(db.Float)
    avg_temp = db.Column(db.Float)
    avg_speed = db.Column(db.Float)
    max_speed = db.Column(db.Float)
    avg_power = db.Column(db.Float)
    max_power = db.Column(db.Float)
    avg_stride_length = db.Column(db.Float)
    avg_vertical_oscillation = db.Column(db.Float)
    avg_ground_contact_time = db.Column(db.Float)
    sport_type = db.Column(db.Text)
    trackpoints = db.Column(db.Integer, default=0)
    gpx_content = db.Column(db.Text)
    run_type = db.Column(db.Text, default='easy')
    source = db.Column(db.Text, default='merge')
    strava_activity_id = db.Column(db.Text)
    notes = db.Column(db.Text, default='')
    calories = db.Column(db.Integer)
    training_load = db.Column(db.Float)
    start_lat = db.Column(db.Float)
    start_lon = db.Column(db.Float)
    weather_temp = db.Column(db.Float)
    weather_desc = db.Column(db.Text)
    relative_effort = db.Column(db.Float)
    trim_start_minutes = db.Column(db.Float, default=0)
    trim_end_minutes = db.Column(db.Float, default=0)
    trim_start_m = db.Column(db.Float, default=0)
    trim_end_m = db.Column(db.Float, default=0)
    trim_start_pts = db.Column(db.Integer, default=0)
    trim_end_pts = db.Column(db.Integer, default=0)
    laps_json = db.Column(db.Text)  # JSON list of native lap boundaries [{start_time, end_time, type}]
    segments_json = db.Column(db.Text)  # JSON list of auto-detected segments [{type, distance}]
    created_at = db.Column(db.DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    best_efforts = db.relationship('BestEffort', backref='activity', cascade='all, delete-orphan')
    hr_zones = db.relationship('HrZone', backref='activity', cascade='all, delete-orphan')


class BestEffort(db.Model):
    __tablename__ = 'best_efforts'

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    activity_id = db.Column(db.String(36), db.ForeignKey('activities.id'), nullable=False)
    distance_name = db.Column(db.Text, nullable=False)
    distance_m = db.Column(db.Float, nullable=False)
    elapsed_seconds = db.Column(db.Float, nullable=False)
    pace = db.Column(db.Text)
    avg_hr = db.Column(db.Integer)
    start_km = db.Column(db.Float)
    is_record = db.Column(db.Boolean, default=False)
    was_record_at_time = db.Column(db.Boolean, default=False)  # Was a PR when this activity was run


class HrZone(db.Model):
    __tablename__ = 'hr_zones'

    id = db.Column(db.String(36), primary_key=True, default=_uuid)
    activity_id = db.Column(db.String(36), db.ForeignKey('activities.id'), nullable=False)
    zone = db.Column(db.Integer, nullable=False)
    zone_name = db.Column(db.Text)
    seconds = db.Column(db.Float, default=0)
    pct = db.Column(db.Float, default=0)


class UserSetting(db.Model):
    __tablename__ = 'user_settings'

    key = db.Column(db.Text, primary_key=True)
    value = db.Column(db.Text)
