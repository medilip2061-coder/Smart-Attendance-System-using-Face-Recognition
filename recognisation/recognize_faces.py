import cv2
import json
import sqlite3
from pathlib import Path
from datetime import datetime


# ==========================================
# PROJECT PATHS
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

MODEL_DIR = BASE_DIR / "models"

MODEL_PATH = MODEL_DIR / "lbph_model.yml"
LABELS_PATH = MODEL_DIR / "labels.json"
CASCADE_PATH = MODEL_DIR / "haarcascade_frontalface_default.xml"

# Database is in the main project folder
DB_PATH = BASE_DIR.parent / "attendance.db"


# ==========================================
# SETTINGS

CONFIDENCE_THRESHOLD = 75
CAMERA_INDEX = 1

# SUBJECT INFORMATION
SUBJECT_NAME = "Artificial Neural Networks 2"
PROFESSOR = "Prof. Kishor"
CLASS_DAY = "Monday"
CLASS_TIME = "10:00-10:50"

# Unique attendance session for this subject and date
SESSION_DATE = datetime.now().strftime("%Y-%m-%d")
SESSION_KEY = f"{SESSION_DATE}|{SUBJECT_NAME}|{CLASS_TIME}"

attendance_cache = {}


# ==========================================
# LOAD LBPH MODEL
# ==========================================

if not hasattr(cv2, "face"):
    raise RuntimeError(
        "OpenCV face module is missing. "
        "Check your opencv-contrib-python installation."
    )

if not MODEL_PATH.exists():
    raise FileNotFoundError(f"Model not found: {MODEL_PATH}")

recognizer = cv2.face.LBPHFaceRecognizer_create()
recognizer.read(str(MODEL_PATH))


# ==========================================
# LOAD STUDENT LABELS
# ==========================================

with open(LABELS_PATH, "r", encoding="utf-8") as file:
    labels = json.load(file)


# ==========================================
# LOAD FACE DETECTOR
# ==========================================

face_detector = cv2.CascadeClassifier(
    str(CASCADE_PATH)
)

if face_detector.empty():
    raise RuntimeError(
        "Could not load Haar Cascade model!"
    )


# ==========================================
# DATABASE ATTENDANCE FUNCTION
# ==========================================

def mark_attendance(student_id):

    conn = None

    try:

        conn = sqlite3.connect(str(DB_PATH))
        cursor = conn.cursor()

        # Get current computer date and time
        now = datetime.now()

        current_date = now.strftime("%Y-%m-%d")
        current_time = now.strftime("%H:%M:%S")

        # Check whether attendance already exists today
        cursor.execute("""
            SELECT id
            FROM attendance
            WHERE student_id = ?
            AND date = ?
            LIMIT 1
        """, (student_id, current_date))

        existing_record = cursor.fetchone()

        if existing_record:

            return "ALREADY MARKED PRESENT"

        # Save attendance
        cursor.execute("""
            INSERT INTO attendance
            (student_id, date, time, status)
            VALUES (?, ?, ?, ?)
        """, (
            student_id,
            current_date,
            current_time,
            "Present"
        ))

        conn.commit()

        return "PRESENT - ATTENDANCE SAVED"

    except sqlite3.Error as error:

        print("Attendance database error:", error)

        return "ATTENDANCE SAVE FAILED"

    finally:

        if conn:
            conn.close()


# ==========================================
# GET STUDENT NAME
# ==========================================

def get_student_name(student_id):

    conn = None

    try:

        conn = sqlite3.connect(str(DB_PATH))
        cursor = conn.cursor()

        cursor.execute("""
            SELECT name
            FROM students
            WHERE student_id = ?
        """, (student_id,))

        result = cursor.fetchone()

        if result:
            return result[0]

        return "Registered Student"

    except sqlite3.Error as error:

        print("Student database error:", error)

        return "Registered Student"

    finally:

        if conn:
            conn.close()


# ==========================================
# OPEN WEBCAM
# ==========================================

camera = cv2.VideoCapture(
    CAMERA_INDEX,
    cv2.CAP_DSHOW
)

if not camera.isOpened():

    print("Camera not found.")

    camera.release()

    raise SystemExit(
        "Try changing CAMERA_INDEX from 1 to 0."
    )


print("--------------------------------------")
print("SMART ATTENDANCE SYSTEM")
print("Continuous Face Recognition Started")
print("Attendance database:", DB_PATH)
print("Press Q to exit.")
print("--------------------------------------")


# ==========================================
# CONTINUOUS FACE RECOGNITION
# ==========================================

try:

    while True:

        success, frame = camera.read()

        if not success:

            print("Could not read camera frame.")

            break

        gray = cv2.cvtColor(
            frame,
            cv2.COLOR_BGR2GRAY
        )

        faces = face_detector.detectMultiScale(
            gray,
            scaleFactor=1.2,
            minNeighbors=5,
            minSize=(80, 80)
        )

        # Current date and time on screen
        now = datetime.now()

        date_text = now.strftime("%Y-%m-%d")
        time_text = now.strftime("%H:%M:%S")

        cv2.putText(
            frame,
            f"Date: {date_text}  Time: {time_text}",
            (15, 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (255, 255, 255),
            2
        )

        cv2.putText(
            frame,
            "SMART ATTENDANCE SYSTEM",
            (15, 60),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 255, 255),
            2
        )

        # Process every detected face
        for (x, y, w, h) in faces:

            face = gray[y:y+h, x:x+w]

            face = cv2.resize(
                face,
                (200, 200)
            )

            label, confidence = recognizer.predict(face)

            print(
                f"Predicted label: {label}, "
                f"Confidence: {confidence:.2f}"
            )

            # ----------------------------------
            # CHECK RECOGNITION
            # ----------------------------------

            if (
                str(label) in labels
                and confidence < CONFIDENCE_THRESHOLD
            ):

                student_id = str(labels[str(label)])

                student_name = get_student_name(
                    student_id
                )

                # ----------------------------------
                # MARK ATTENDANCE ONLY ONCE
                # ----------------------------------

                if student_id not in attendance_cache:

                    attendance_cache[student_id] = (
                        mark_attendance(student_id)
                    )

                attendance_status = attendance_cache[
                    student_id
                ]

                # ----------------------------------
                # DISPLAY COLORS
                # ----------------------------------

                if attendance_status == "PRESENT - ATTENDANCE SAVED":

                    color = (0, 200, 0)

                elif attendance_status == "ALREADY MARKED PRESENT":

                    color = (0, 165, 255)

                else:

                    color = (0, 0, 255)

                # Face rectangle
                cv2.rectangle(
                    frame,
                    (x, y),
                    (x+w, y+h),
                    color,
                    2
                )

                # Student name
                cv2.putText(
                    frame,
                    student_name,
                    (x, max(y-45, 85)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    color,
                    2
                )

                # Student ID
                cv2.putText(
                    frame,
                    f"ID: {student_id}",
                    (x, y+h+25),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    color,
                    2
                )

                # Attendance status
                cv2.putText(
                    frame,
                    attendance_status,
                    (x, y+h+50),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.48,
                    color,
                    2
                )

                print(
                    f"Student: {student_name} | "
                    f"ID: {student_id} | "
                    f"Status: {attendance_status}"
                )

            # ----------------------------------
            # UNKNOWN STUDENT
            # ----------------------------------

            else:

                color = (0, 0, 255)

                cv2.rectangle(
                    frame,
                    (x, y),
                    (x+w, y+h),
                    color,
                    2
                )

                cv2.putText(
                    frame,
                    "UNKNOWN STUDENT",
                    (x, max(y-10, 85)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    color,
                    2
                )

        # Show webcam
        cv2.imshow(
            "Smart Attendance - Continuous Recognition",
            frame
        )

        # Press Q to close
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break


finally:

    camera.release()

    cv2.destroyAllWindows()

    print("--------------------------------------")
    print("Face recognition stopped.")
    print(
        "Students processed:",
        len(attendance_cache)
    )
    print("--------------------------------------")