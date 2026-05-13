#!/usr/bin/env python
"""
Migration script to add was_record_at_time column to best_efforts table.
Run this once to update your database schema.
"""

import os
from dotenv import load_dotenv
from sqlalchemy import text

load_dotenv()

# Import app after dotenv is loaded
from app import app
from models import db


def migrate():
    """Add was_record_at_time column to best_efforts table if it doesn't exist."""
    with app.app_context():
        # Check if column already exists
        inspector_sql = """
            SELECT column_name FROM information_schema.columns 
            WHERE table_name = 'best_efforts' AND column_name = 'was_record_at_time'
        """
        
        try:
            result = db.session.execute(text(inspector_sql)).fetchone()
            if result:
                print("✓ Column 'was_record_at_time' already exists.")
                return
        except Exception as e:
            print(f"Could not check for existing column: {e}")
            # If we can't check, try adding it anyway
        
        # Add the column
        alter_sql = """
            ALTER TABLE best_efforts 
            ADD COLUMN was_record_at_time BOOLEAN DEFAULT FALSE
        """
        
        try:
            db.session.execute(text(alter_sql))
            db.session.commit()
            print("✓ Successfully added 'was_record_at_time' column to best_efforts table.")
        except Exception as e:
            db.session.rollback()
            print(f"✗ Error adding column: {e}")
            print("  This might be because the column already exists, which is fine.")


if __name__ == '__main__':
    print("Running migration: Add was_record_at_time to best_efforts...")
    migrate()
    print("Migration complete!")
