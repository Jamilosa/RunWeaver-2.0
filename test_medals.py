#!/usr/bin/env python
"""
Test script to show how medals will appear in the UI.
"""

from app import app
from models import db, Activity

def test_medals():
    with app.app_context():
        print("\n" + "="*80)
        print("MEDAL DISPLAY TEST - First 5 Activities")
        print("="*80 + "\n")
        
        activities = Activity.query.order_by(Activity.date.asc()).limit(5).all()
        all_medals = {}
        
        # Reconstruct medals to see what will show
        from models import BestEffort
        distances = db.session.query(BestEffort.distance_name).filter(BestEffort.was_record_at_time == True).distinct().all()
        
        for (dist_name,) in distances:
            historical = (BestEffort.query
                         .join(Activity)
                         .filter(BestEffort.distance_name == dist_name, BestEffort.was_record_at_time == True)
                         .order_by(Activity.date.asc())
                         .limit(3)
                         .all())
            
            for rank, be in enumerate(historical, 1):
                all_medals.setdefault(be.activity_id, []).append({
                    'distance_name': dist_name,
                    'rank': rank,
                })
        
        medal_icons = {1: '🥇', 2: '🥈', 3: '🥉'}
        
        for activity in activities:
            print(f"Activity: {activity.name} ({activity.date.strftime('%Y-%m-%d')})")
            print(f"Distance: {activity.distance_km} km")
            print(f"Best Efforts:")
            
            activity_medals = all_medals.get(activity.id, [])
            medal_map = {m['distance_name']: m['rank'] for m in activity_medals}
            
            for be in sorted(activity.best_efforts, key=lambda x: x.distance_m):
                medal_rank = medal_map.get(be.distance_name)
                medal = medal_icons.get(medal_rank, '') if medal_rank else ''
                pr_tag = ' [PR]' if be.is_record else ''
                print(f"  {medal} {be.distance_name}: {be.pace}{pr_tag}")
            
            print()

if __name__ == '__main__':
    test_medals()
