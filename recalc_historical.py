#!/usr/bin/env python
"""
Direct recalculation script to recompute all best efforts with historical PR tracking.
This applies the new chronological logic to mark was_record_at_time correctly.
"""

from app import app
from models import db, Activity
from analysis import detect_best_efforts, sanitize_points
from parsers import parse_gpx

def recalculate_historical_records():
    """Recalculate best efforts and historical records in chronological order."""
    with app.app_context():
        print("Starting historical record recalculation...\n")
        
        # Get all activities in chronological order
        activities = Activity.query.order_by(Activity.date.asc()).all()
        total = len(activities)
        
        if not total:
            print("No activities to recalculate.")
            return
        
        processed = 0
        
        # Track best times per distance as we go chronologically
        historical_best = {}  # {distance_name: min_elapsed_seconds}
        
        for idx, activity in enumerate(activities, 1):
            if not activity.gpx_content:
                continue
            
            try:
                # Parse and sanitize points
                points, _ = parse_gpx(activity.gpx_content.encode('utf-8'))
                if not points or len(points) < 2:
                    continue
                
                points = sanitize_points(points)
                
                # Respect any stored trim
                _ts = activity.trim_start_pts or 0
                _te = activity.trim_end_pts or 0
                if _ts or _te:
                    _end = len(points) - _te if _te else len(points)
                    points = points[_ts:_end]
                    if not points or len(points) < 2:
                        continue
                
                # Detect best efforts for this activity
                efforts = detect_best_efforts(points)
                
                # Mark historical records
                for be in activity.best_efforts:
                    dist_name = be.distance_name
                    
                    # Check if this is the first occurrence of this distance
                    # OR if it beats the previous best for this distance
                    if dist_name not in historical_best or be.elapsed_seconds < historical_best[dist_name]:
                        be.was_record_at_time = True
                        historical_best[dist_name] = be.elapsed_seconds
                    else:
                        be.was_record_at_time = False
                
                processed += 1
                if idx % 10 == 0 or idx == total:
                    print(f"  [{idx}/{total}] {activity.name} - {len(activity.best_efforts)} efforts")
            
            except Exception as e:
                print(f"  Error processing {activity.name}: {e}")
        
        # Recompute current records (is_record = fastest per distance)
        from sqlalchemy import func
        from models import BestEffort
        
        BestEffort.query.update({BestEffort.is_record: False})
        distance_names = [r[0] for r in db.session.query(BestEffort.distance_name).distinct().all()]
        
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
        
        db.session.commit()
        
        print(f"\n✓ Recalculation complete!")
        print(f"  Processed: {processed} activities")
        print(f"  Unique distances: {len(historical_best)}")
        print(f"  Historical records marked: {len(historical_best)}")


if __name__ == '__main__':
    recalculate_historical_records()
