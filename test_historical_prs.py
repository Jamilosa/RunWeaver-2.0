#!/usr/bin/env python
"""
Test script to verify historical PR tracking works correctly.
Shows how medals are assigned chronologically.
"""

from app import app
from models import db, Activity, BestEffort

with app.app_context():
    # Query all activities in order
    activities = Activity.query.order_by(Activity.date.asc()).all()
    
    print("\n" + "="*80)
    print("HISTORICAL PR TRACKING TEST")
    print("="*80)
    
    if not activities:
        print("\n⚠ No activities found. Run recalculation first.")
    else:
        print(f"\nTotal activities: {len(activities)}")
        print("\nShowing chronological best efforts...\n")
        
        for i, activity in enumerate(activities[:5], 1):  # Show first 5
            print(f"Activity {i}: {activity.name} ({activity.date.strftime('%Y-%m-%d')})")
            print(f"  Distance: {activity.distance_km} km, Duration: {activity.duration_seconds/60:.1f} min")
            
            historical_prs = [be for be in activity.best_efforts if be.was_record_at_time]
            if historical_prs:
                print(f"  🏅 Historical PRs ({len(historical_prs)}):")
                for be in sorted(historical_prs, key=lambda x: x.distance_m):
                    print(f"     • {be.distance_name}: {be.pace} ({be.elapsed_seconds:.0f}s)")
            else:
                print(f"  ❌ No historical PRs")
            print()
        
        # Show current records
        print("\nCURRENT RECORDS (fastest per distance):")
        print("-" * 80)
        current_records = BestEffort.query.filter_by(is_record=True).order_by(BestEffort.distance_m).all()
        
        if current_records:
            for rec in current_records:
                print(f"🥇 {rec.distance_name}: {rec.pace} (set by: {rec.activity.name})")
        else:
            print("No current records.")
        
        print("\n" + "="*80)
