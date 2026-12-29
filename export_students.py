import sqlite3
import csv
from pathlib import Path

# Project paths
PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = PROJECT_DIR / "attendance.db"

# Connect database
conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

# 1. Export student information
cursor.execute("""
    SELECT id, student_id, name, email
    FROM students
    ORDER BY id
""")

students = cursor.fetchall()

with open(PROJECT_DIR / "students.csv", "w",
          newline="", encoding="utf-8-sig") as file:
    writer = csv.writer(file)
    writer.writerow(["ID", "Student ID", "Name", "Email"])
    writer.writerows(students)

# 2. Export attendance information
cursor.execute("""
    SELECT id, student_id, date, time, status
    FROM attendance
    ORDER BY date DESC, time DESC
""")

attendance = cursor.fetchall()

with open(PROJECT_DIR / "attendance_report.csv", "w",
          newline="", encoding="utf-8-sig") as file:
    writer = csv.writer(file)
    writer.writerow(["ID", "Student ID", "Date", "Time", "Status"])
    writer.writerows(attendance)

conn.close()

print("Export completed successfully!")
print("Students exported:", len(students))
print("Attendance records exported:", len(attendance))
print("Files saved in:", PROJECT_DIR)