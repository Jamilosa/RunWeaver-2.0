#!/usr/bin/env python
"""
Fast recalculation - just mark historical records from existing best efforts data.
No GPX parsing required.
"""

from app import app
from models import db, Activity, BestEffort
from sqlalchemy import func

def mark_historical_records():
    """Mark was_record_at_time for all best efforts based on chronological order."""
    with app.app_context():
        print("Marking historical records from existing data...\n")
        
        # Reset the flag
        BestEffort.query.update({BestEffort.was_record_at_time: False})
        
        # Get all activities in chronological order
        activities = Activity.query.order_by(Activity.date.asc()).all()
        
        # Track best time per distance as we go chronologically
        historical_best = {}  # {distance_name: min_elapsed_seconds}
        
        marked_count = 0
        
        for activity in activities:
            for be in activity.best_efforts:
                dist_name = be.distance_name
                
                # If this is the first occurrence of this distance
                # OR if it beats the previous best for this distance
                if dist_name not in historical_best or be.elapsed_seconds < historical_best[dist_name]:
                    be.was_record_at_time = True
                    historical_best[dist_name] = be.elapsed_seconds
                    marked_count += 1
        
        # Mark current records (is_record = fastest per distance)
        BestEffort.query.update({BestEffort.is_record: False})
        distance_names = [r[0] for r in db.session.query(BestEffort.distance_name).distinct().all()]
        
        current_count = 0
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
                    current_count += 1
        
        db.session.commit()
        
        print(f"✓ Done!")
        print(f"  Historical records marked: {marked_count}")
        print(f"  Current records marked: {current_count}")
        print(f"  Unique distances: {len(historical_best)}")


if __name__ == '__main__':
    mark_historical_records()
