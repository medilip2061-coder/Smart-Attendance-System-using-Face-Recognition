import sqlite3
from pathlib import Path
from datetime import datetime

DB_PATH = Path(__file__).resolve().parents[1] / "attendance.db"


def create_database():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id TEXT UNIQUE,
            name TEXT NOT NULL,
            email TEXT,
            face_encoding TEXT
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id TEXT,
            date TEXT,
            time TEXT,
            status TEXT
        )
    """)

    # Add subject-wise fields to an existing attendance table.
    # Existing records will remain unchanged.
    cursor.execute("PRAGMA table_info(attendance)")
    existing_columns = {
        row[1] for row in cursor.fetchall()
    }

    new_columns = {
        "subject_name": "TEXT",
        "professor": "TEXT",
        "class_day": "TEXT",
        "class_time": "TEXT",
        "session_key": "TEXT"
    }

    for column, data_type in new_columns.items():
        if column not in existing_columns:
            cursor.execute(
                f"ALTER TABLE attendance ADD COLUMN {column} {data_type}"
            )

    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_attendance_session
        ON attendance(student_id, date, session_key)
    """)

    conn.commit()
    conn.close()

    print("Database ready for subject-wise attendance!")


if __name__ == "__main__":
    create_database()