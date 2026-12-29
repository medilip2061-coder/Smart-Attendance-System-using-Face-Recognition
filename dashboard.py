import customtkinter as ctk
import sqlite3
import subprocess
import sys
import csv
import hashlib
import secrets
import shutil
import json
from pathlib import Path
from datetime import date, datetime
from tkinter import ttk, messagebox, simpledialog, filedialog

# ============================================================
# PROJECT PATHS
# Keep dashboard.py in the main project folder.
# ============================================================
PROJECT_DIR = Path(__file__).resolve().parent
DB_PATH = PROJECT_DIR / "attendance.db"

REGISTRATION_SCRIPT = PROJECT_DIR / "registration" / "register_student.py"
CAPTURE_SCRIPT = PROJECT_DIR / "recognisation" / "capture_faces.py"
RECOGNITION_SCRIPT = PROJECT_DIR / "recognisation" / "recognize_faces.py"
TRAIN_SCRIPT = PROJECT_DIR / "recognisation" / "train_model.py"

FACE_DIR = PROJECT_DIR / "data" / "faces"
MODEL_DIR = PROJECT_DIR / "recognisation" / "models"
MODEL_PATH = MODEL_DIR / "lbph_model.yml"
LABELS_PATH = MODEL_DIR / "labels.json"
CASCADE_PATH = MODEL_DIR / "haarcascade_frontalface_default.xml"

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")


class AttendanceDashboard(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Smart Attendance Management System")
        self.geometry("1280x800")
        self.minsize(1080, 700)
        self.configure(fg_color="#F4F7FB")
        self.sidebar_buttons = {}
        self.current_page = "Overview"
        self._setup_database_support()
        self._setup_table_style()
        self._build_layout()
        self.after(150, self.check_admin_login)

    # ---------------- DATABASE ----------------
    def db_connect(self):
        if not DB_PATH.exists():
            raise FileNotFoundError(
                f"Database not found:\n{DB_PATH}\n\n"
                "Keep dashboard.py in your main project folder."
            )
        return sqlite3.connect(str(DB_PATH), timeout=10)

    def _setup_database_support(self):
        with self.db_connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
            """)

    def setting_get(self, key):
        with self.db_connect() as conn:
            row = conn.execute(
                "SELECT setting_value FROM app_settings WHERE setting_key=?",
                (key,)
            ).fetchone()
        return row[0] if row else None

    def setting_set(self, key, value):
        with self.db_connect() as conn:
            conn.execute("""
                INSERT INTO app_settings(setting_key, setting_value)
                VALUES(?, ?)
                ON CONFLICT(setting_key)
                DO UPDATE SET setting_value=excluded.setting_value
            """, (key, value))

    def get_stats(self):
        today = date.today().isoformat()
        with self.db_connect() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM students")
            total = cur.fetchone()[0] or 0
            cur.execute("""
                SELECT COUNT(DISTINCT student_id)
                FROM attendance
                WHERE date=? AND LOWER(status)='present'
            """, (today,))
            present = cur.fetchone()[0] or 0
        absent = max(total - present, 0)
        rate = round(present * 100 / total) if total else 0
        return total, present, absent, rate

    def get_students(self, search=""):
        with self.db_connect() as conn:
            cur = conn.cursor()
            if search:
                term = f"%{search}%"
                cur.execute("""
                    SELECT id, student_id, name, email
                    FROM students
                    WHERE student_id LIKE ? OR name LIKE ? OR COALESCE(email,'') LIKE ?
                    ORDER BY name
                """, (term, term, term))
            else:
                cur.execute("""
                    SELECT id, student_id, name, email
                    FROM students ORDER BY name
                """)
            return cur.fetchall()

    def get_attendance(self, search=""):
        with self.db_connect() as conn:
            cur = conn.cursor()
            query = """
                SELECT a.id, a.student_id,
                       COALESCE(s.name, 'Former/Unknown Student'),
                       a.date, a.time, a.status
                FROM attendance a
                LEFT JOIN students s ON s.student_id=a.student_id
            """
            if search:
                term = f"%{search}%"
                query += """
                    WHERE a.student_id LIKE ? OR COALESCE(s.name,'') LIKE ?
                       OR a.date LIKE ? OR a.status LIKE ?
                """
                cur.execute(query + " ORDER BY a.date DESC, a.time DESC, a.id DESC",
                            (term, term, term, term))
            else:
                cur.execute(query + " ORDER BY a.date DESC, a.time DESC, a.id DESC")
            return cur.fetchall()

    # ---------------- LAYOUT ----------------
    def _build_layout(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(self, width=238, corner_radius=0, fg_color="#163A70")
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        ctk.CTkLabel(
            self.sidebar, text="SMART\nATTENDANCE",
            font=("Arial", 23, "bold"), text_color="white", justify="left"
        ).pack(anchor="w", padx=20, pady=(25, 2))
        ctk.CTkLabel(
            self.sidebar, text="MANAGEMENT SYSTEM",
            font=("Arial", 10, "bold"), text_color="#BBD2F2"
        ).pack(anchor="w", padx=20, pady=(0, 22))

        items = [
            ("Overview", "▦"), ("Register Student", "＋"),
            ("Capture Face", "◉"), ("Start Recognition", "◎"),
            ("Attendance Records", "▤"), ("Student List", "♙"),
            ("Export Reports", "⇩"), ("Attendance Reports", "▥"),
            ("Train Model", "⚙"), ("Settings", "⚙"),
            ("Admin Security", "♜")
        ]
        for name, symbol in items:
            btn = ctk.CTkButton(
                self.sidebar, text=f"{symbol}   {name}", anchor="w",
                height=40, corner_radius=8, fg_color="transparent",
                hover_color="#28558D", text_color="white",
                font=("Arial", 12, "bold"),
                command=lambda n=name: self.handle_menu(n)
            )
            btn.pack(fill="x", padx=12, pady=3)
            self.sidebar_buttons[name] = btn

        ctk.CTkButton(
            self.sidebar, text="↻   Refresh", anchor="w", height=39,
            fg_color="#2463A6", hover_color="#2D75BD",
            command=self.refresh_current_page
        ).pack(fill="x", padx=12, pady=(15, 5))
        ctk.CTkButton(
            self.sidebar, text="⏻   Exit Application", anchor="w",
            height=39, fg_color="#9D3340", hover_color="#7D2631",
            command=self.exit_application
        ).pack(side="bottom", fill="x", padx=12, pady=18)

        self.main_area = ctk.CTkFrame(self, fg_color="#F4F7FB", corner_radius=0)
        self.main_area.grid(row=0, column=1, sticky="nsew")
        self.main_area.grid_columnconfigure(0, weight=1)
        self.main_area.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self.main_area, height=76, corner_radius=0, fg_color="white")
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        self.page_title = ctk.CTkLabel(
            header, text="Overview", font=("Arial", 23, "bold"), text_color="#163A70"
        )
        self.page_title.pack(side="left", padx=27, pady=20)
        self.date_label = ctk.CTkLabel(
            header, text=date.today().strftime("%d %B %Y"),
            font=("Arial", 12), text_color="#64748B"
        )
        self.date_label.pack(side="right", padx=25)

        self.page_area = ctk.CTkFrame(self.main_area, fg_color="transparent")
        self.page_area.grid(row=1, column=0, sticky="nsew", padx=22, pady=20)
        self.page_area.grid_columnconfigure(0, weight=1)
        self.page_area.grid_rowconfigure(0, weight=1)

    def _setup_table_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Treeview", rowheight=30, font=("Arial", 10),
                        background="white", fieldbackground="white")
        style.configure("Treeview.Heading", font=("Arial", 10, "bold"),
                        background="#E6EEF8", foreground="#163A70")
        style.map("Treeview", background=[("selected", "#CFE2F8")])

    def clear_page(self):
        for widget in self.page_area.winfo_children():
            widget.destroy()

    def show_page(self, name):
        self.current_page = name
        self.page_title.configure(text=name)
        self.date_label.configure(text=date.today().strftime("%d %B %Y"))
        self.clear_page()
        for key, btn in self.sidebar_buttons.items():
            btn.configure(fg_color="#28558D" if key == name else "transparent")

        pages = {
            "Overview": self.page_overview,
            "Attendance Records": self.page_attendance,
            "Student List": self.page_students,
            "Export Reports": self.page_exports,
            "Attendance Reports": self.page_reports,
            "Settings": self.page_settings,
            "Admin Security": self.page_admin_security
        }
        if name in pages:
            pages[name]()
        else:
            ctk.CTkLabel(self.page_area, text=f"{name} is not available.",
                         text_color="#64748B").grid(row=0, column=0, pady=30)

    # ---------------- MENU / SCRIPT LAUNCH ----------------
    def handle_menu(self, name):
        scripts = {
            "Register Student": REGISTRATION_SCRIPT,
            "Capture Face": CAPTURE_SCRIPT,
            "Start Recognition": RECOGNITION_SCRIPT,
            "Train Model": TRAIN_SCRIPT
        }
        if name in scripts:
            self.launch_script(scripts[name], name)
        else:
            self.show_page(name)

    def launch_script(self, script_path, action_name=""):
        if not script_path.exists():
            messagebox.showerror(
                "Script Not Found",
                f"Could not find:\n{script_path}\n\n"
                "Check the file name and folder spelling."
            )
            return
        try:
            # Capture script uses input() for the student ID.
            # A separate Windows console makes that prompt visible.
            if action_name == "Capture Face":
                if not FACE_DIR.exists():
                    FACE_DIR.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(
                    [sys.executable, str(script_path)],
                    cwd=str(PROJECT_DIR),
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
                )
            else:
                subprocess.Popen(
                    [sys.executable, str(script_path)],
                    cwd=str(PROJECT_DIR),
                    creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
                )
        except Exception as exc:
            messagebox.showerror("Launch Error", str(exc))

    # ---------------- OVERVIEW ----------------
    def page_overview(self):
        wrap = ctk.CTkScrollableFrame(self.page_area, fg_color="transparent")
        wrap.grid(row=0, column=0, sticky="nsew")
        wrap.grid_columnconfigure((0, 1, 2, 3), weight=1)
        try:
            total, present, absent, rate = self.get_stats()
            stats = [
                ("TOTAL STUDENTS", total, "#2463A6"),
                ("PRESENT TODAY", present, "#16845B"),
                ("ABSENT TODAY", absent, "#C17A20"),
                ("ATTENDANCE RATE", f"{rate}%", "#6B55A5")
            ]
        except Exception as exc:
            stats = [("DATABASE ERROR", "!", "#B42318")]
            ctk.CTkLabel(wrap, text=str(exc), text_color="#B42318").grid(
                row=1, column=0, columnspan=4, sticky="w")
        for i, (title, value, color) in enumerate(stats):
            card = ctk.CTkFrame(wrap, fg_color="white", corner_radius=13, height=112)
            card.grid(row=0, column=i, padx=6, pady=(0, 15), sticky="nsew")
            card.grid_propagate(False)
            ctk.CTkLabel(card, text=title, font=("Arial", 10, "bold"),
                         text_color="#64748B").pack(pady=(20, 7))
            ctk.CTkLabel(card, text=str(value), font=("Arial", 27, "bold"),
                         text_color=color).pack()

        quick = ctk.CTkFrame(wrap, fg_color="white", corner_radius=13)
        quick.grid(row=1, column=0, columnspan=4, sticky="ew", pady=8)
        ctk.CTkLabel(quick, text="QUICK ACTIONS", font=("Arial", 16, "bold"),
                     text_color="#163A70").pack(anchor="w", padx=18, pady=(17, 10))
        row = ctk.CTkFrame(quick, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 15))
        actions = [
            ("Register Student", lambda: self.launch_script(REGISTRATION_SCRIPT, "Register Student")),
            ("Capture Face", lambda: self.launch_script(CAPTURE_SCRIPT, "Capture Face")),
            ("Start Recognition", lambda: self.launch_script(RECOGNITION_SCRIPT, "Start Recognition")),
            ("View Attendance", lambda: self.show_page("Attendance Records"))
        ]
        for label, command in actions:
            ctk.CTkButton(row, text=label, height=40, command=command,
                          fg_color="#2463A6", hover_color="#163A70"
                          ).pack(side="left", fill="x", expand=True, padx=5)

        recent = ctk.CTkFrame(wrap, fg_color="white", corner_radius=13)
        recent.grid(row=2, column=0, columnspan=4, sticky="ew", pady=8)
        ctk.CTkLabel(recent, text="RECENT ATTENDANCE RECORDS",
                     font=("Arial", 16, "bold"), text_color="#163A70").pack(anchor="w", padx=18, pady=(17, 8))
        try:
            rows = self.get_attendance()[:8]
            recent_text = "\n".join(
                f"{r[2]}  |  {r[1]}  |  {r[3]} {r[4]}  |  {r[5]}" for r in rows
            ) if rows else "No attendance records found yet."
        except Exception as exc:
            recent_text = f"Could not load attendance: {exc}"
        ctk.CTkLabel(recent, text=recent_text, justify="left", anchor="w",
                     font=("Consolas", 11), text_color="#334155"
                     ).pack(fill="x", padx=18, pady=(0, 18))

    # ---------------- TABLE HELPER ----------------
    def make_table(self, parent, columns, headings, widths):
        holder = ctk.CTkFrame(parent, fg_color="white", corner_radius=12)
        holder.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        holder.grid_rowconfigure(0, weight=1)
        holder.grid_columnconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=columns, show="headings")
        for col, heading, width in zip(columns, headings, widths):
            tree.heading(col, text=heading)
            tree.column(col, width=width, anchor="center")
        ybar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        xbar = ttk.Scrollbar(holder, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
        ybar.grid(row=0, column=1, sticky="ns", pady=8)
        xbar.grid(row=1, column=0, sticky="ew", padx=(8, 0))
        return tree

    # ---------------- ATTENDANCE RECORDS ----------------
    def page_attendance(self):
        self.page_area.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(self.page_area, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        search = ctk.CTkEntry(
            top, placeholder_text="Search by student ID, name, date or status...", height=38
        )
        search.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        tree = self.make_table(
            self.page_area, ("record", "sid", "name", "date", "time", "status"),
            ("Record ID", "Student ID", "Student Name", "Date", "Time", "Status"),
            (75, 145, 190, 115, 105, 95)
        )

        def load(_event=None):
            tree.delete(*tree.get_children())
            try:
                for row in self.get_attendance(search.get().strip()):
                    tree.insert("", "end", values=row)
            except Exception as exc:
                messagebox.showerror("Attendance Error", str(exc))
        search.bind("<KeyRelease>", load)
        ctk.CTkButton(top, text="Reload", width=95, command=load).grid(row=0, column=1)
        load()

    # ---------------- STUDENT LIST / EDIT / REMOVE ----------------
    def page_students(self):
        self.page_area.grid_rowconfigure(1, weight=1)
        top = ctk.CTkFrame(self.page_area, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        search = ctk.CTkEntry(
            top, placeholder_text="Search by student ID, name or email...", height=38
        )
        search.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(top, text="Reload", width=90,
                      command=lambda: load()).grid(row=0, column=1, padx=3)
        ctk.CTkButton(top, text="Edit Selected", width=125,
                      command=lambda: edit_selected()).grid(row=0, column=2, padx=3)
        ctk.CTkButton(top, text="Remove Selected", width=135,
                      fg_color="#B42318", hover_color="#8F1D15",
                      command=lambda: remove_selected()).grid(row=0, column=3, padx=3)

        tree = self.make_table(
            self.page_area, ("id", "sid", "name", "email"),
            ("Database ID", "Student ID", "Student Name", "Email"),
            (100, 180, 240, 320)
        )

        def load(_event=None):
            tree.delete(*tree.get_children())
            try:
                for row in self.get_students(search.get().strip()):
                    tree.insert("", "end", values=row)
            except Exception as exc:
                messagebox.showerror("Student List Error", str(exc))

        def selected_student():
            selection = tree.selection()
            if not selection:
                messagebox.showwarning("Select Student", "Please select a student first.")
                return None
            return tree.item(selection[0], "values")

        def edit_selected():
            row = selected_student()
            if not row:
                return
            db_id, student_id, old_name, old_email = row
            new_name = simpledialog.askstring("Edit Student", "Student name:", initialvalue=old_name, parent=self)
            if new_name is None:
                return
            new_name = new_name.strip()
            if not new_name:
                messagebox.showwarning("Invalid Name", "Student name cannot be empty.")
                return
            new_email = simpledialog.askstring("Edit Student", "Email:", initialvalue=old_email or "", parent=self)
            if new_email is None:
                return
            try:
                with self.db_connect() as conn:
                    conn.execute(
                        "UPDATE students SET name=?, email=? WHERE id=?",
                        (new_name, new_email.strip(), db_id)
                    )
                messagebox.showinfo("Updated", f"{student_id} was updated.")
                load()
            except Exception as exc:
                messagebox.showerror("Update Error", str(exc))

        def remove_selected():
            row = selected_student()
            if not row:
                return
            db_id, student_id, student_name, _email = row
            if not messagebox.askyesno(
                "Confirm Student Removal",
                f"Remove {student_name} ({student_id}) from the active student list?\n\n"
                "Historical attendance records will be preserved.\n"
                "The student's face-image folder will be moved to a backup folder."
            ):
                return
            try:
                # Move face images to a recoverable backup rather than destroying them.
                student_folder = FACE_DIR / student_id
                if student_folder.exists():
                    backup_root = PROJECT_DIR / "removed_student_faces"
                    backup_root.mkdir(exist_ok=True)
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    destination = backup_root / f"{student_id}_{stamp}"
                    shutil.move(str(student_folder), str(destination))

                with self.db_connect() as conn:
                    conn.execute("DELETE FROM students WHERE id=?", (db_id,))

                messagebox.showinfo(
                    "Student Removed",
                    f"{student_name} was removed from the active student list.\n"
                    "Attendance history was preserved.\n\n"
                    "Please retrain the LBPH model."
                )
                load()
            except Exception as exc:
                messagebox.showerror("Removal Error", str(exc))

        search.bind("<KeyRelease>", load)
        tree.bind("<Double-1>", lambda _e: edit_selected())
        load()

    # ---------------- EXPORT ----------------
    def page_exports(self):
        panel = ctk.CTkFrame(self.page_area, fg_color="white", corner_radius=14)
        panel.grid(row=0, column=0, sticky="nsew")
        ctk.CTkLabel(panel, text="EXPORT DATA", font=("Arial", 22, "bold"),
                     text_color="#163A70").pack(anchor="w", padx=24, pady=(24, 8))
        ctk.CTkLabel(panel, text="Export data for Microsoft Excel or other spreadsheet software.",
                     text_color="#64748B").pack(anchor="w", padx=24, pady=(0, 20))
        ctk.CTkButton(panel, text="Export Student List (CSV)", width=300, height=44,
                      command=self.export_students).pack(anchor="w", padx=24, pady=8)
        ctk.CTkButton(panel, text="Export Attendance (CSV)", width=300, height=44,
                      command=self.export_attendance).pack(anchor="w", padx=24, pady=8)
        ctk.CTkLabel(panel, text=f"Default save location:\n{PROJECT_DIR}",
                     justify="left", text_color="#475569").pack(anchor="w", padx=24, pady=25)

    def export_students(self):
        try:
            rows = self.get_students()
            output = filedialog.asksaveasfilename(
                parent=self, defaultextension=".csv", initialfile="students.csv",
                filetypes=[("CSV files", "*.csv")]
            )
            if not output:
                return
            with open(output, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["Database ID", "Student ID", "Name", "Email"])
                writer.writerows(rows)
            messagebox.showinfo("Export Complete", f"{len(rows)} students exported:\n{output}")
        except Exception as exc:
            messagebox.showerror("Export Error", str(exc))

    def export_attendance(self):
        try:
            rows = self.get_attendance()
            output = filedialog.asksaveasfilename(
                parent=self, defaultextension=".csv", initialfile="attendance_report.csv",
                filetypes=[("CSV files", "*.csv")]
            )
            if not output:
                return
            with open(output, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["Record ID", "Student ID", "Student Name", "Date", "Time", "Status"])
                writer.writerows(rows)
            messagebox.showinfo("Export Complete", f"{len(rows)} records exported:\n{output}")
        except Exception as exc:
            messagebox.showerror("Export Error", str(exc))

    # ---------------- REPORTS ----------------
    def page_reports(self):
        panel = ctk.CTkScrollableFrame(self.page_area, fg_color="white", corner_radius=14)
        panel.grid(row=0, column=0, sticky="nsew")
        ctk.CTkLabel(panel, text="DAILY AND MONTHLY ATTENDANCE REPORTS",
                     font=("Arial", 19, "bold"), text_color="#163A70"
                     ).pack(anchor="w", padx=22, pady=(22, 12))
        try:
            with self.db_connect() as conn:
                daily = conn.execute("""
                    SELECT date,
                           COUNT(DISTINCT CASE WHEN LOWER(status)='present' THEN student_id END),
                           COUNT(*)
                    FROM attendance GROUP BY date ORDER BY date DESC LIMIT 31
                """).fetchall()
                monthly = conn.execute("""
                    SELECT substr(date,1,7), COUNT(DISTINCT student_id), COUNT(*)
                    FROM attendance GROUP BY substr(date,1,7) ORDER BY 1 DESC LIMIT 12
                """).fetchall()
            ctk.CTkLabel(panel, text="DAILY SUMMARY (latest 31 dates)",
                         font=("Arial", 14, "bold"), text_color="#334155"
                         ).pack(anchor="w", padx=22, pady=(8, 5))
            daily_text = "\n".join(
                f"{d[0]}     Present: {d[1]}     Records: {d[2]}" for d in daily
            ) or "No daily attendance records yet."
            ctk.CTkLabel(panel, text=daily_text, font=("Consolas", 11),
                         justify="left", anchor="w", text_color="#334155"
                         ).pack(anchor="w", padx=22, pady=(0, 16))
            ctk.CTkLabel(panel, text="MONTHLY SUMMARY",
                         font=("Arial", 14, "bold"), text_color="#334155"
                         ).pack(anchor="w", padx=22, pady=(5, 5))
            monthly_text = "\n".join(
                f"{m[0]}     Students marked: {m[1]}     Records: {m[2]}" for m in monthly
            ) or "No monthly attendance records yet."
            ctk.CTkLabel(panel, text=monthly_text, font=("Consolas", 11),
                         justify="left", anchor="w", text_color="#334155"
                         ).pack(anchor="w", padx=22, pady=(0, 18))
        except Exception as exc:
            ctk.CTkLabel(panel, text=f"Report error: {exc}",
                         text_color="#B42318").pack(padx=22, pady=20)

    # ---------------- SETTINGS ----------------
    def page_settings(self):
        panel = ctk.CTkFrame(self.page_area, fg_color="white", corner_radius=14)
        panel.grid(row=0, column=0, sticky="nsew")
        ctk.CTkLabel(panel, text="SYSTEM FILE STATUS", font=("Arial", 21, "bold"),
                     text_color="#163A70").pack(anchor="w", padx=22, pady=(22, 14))
        files = [
            ("SQLite database", DB_PATH), ("LBPH trained model", MODEL_PATH),
            ("Student label mapping", LABELS_PATH), ("Haar Cascade file", CASCADE_PATH),
            ("Face capture script", CAPTURE_SCRIPT),
            ("Face recognition script", RECOGNITION_SCRIPT),
            ("Model training script", TRAIN_SCRIPT)
        ]
        for title, path in files:
            row = ctk.CTkFrame(panel, fg_color="#F6F8FC", corner_radius=8)
            row.pack(fill="x", padx=22, pady=4)
            ctk.CTkLabel(row, text=title, width=220, anchor="w",
                         font=("Arial", 11, "bold"), text_color="#334155"
                         ).pack(side="left", padx=12, pady=9)
            exists = path.exists()
            ctk.CTkLabel(row, text="FOUND" if exists else "NOT FOUND",
                         text_color="#16845B" if exists else "#B42318",
                         font=("Arial", 10, "bold")).pack(side="right", padx=12)
        ctk.CTkButton(panel, text="Test Camera (index 1)", width=220,
                      command=self.test_camera).pack(anchor="w", padx=22, pady=16)
        ctk.CTkLabel(panel,
                     text="Camera test opens a short OpenCV preview. Press Q in the preview window to close it.",
                     wraplength=850, justify="left", text_color="#64748B"
                     ).pack(anchor="w", padx=22, pady=5)

    def test_camera(self):
        try:
            import cv2
            cap = cv2.VideoCapture(1, cv2.CAP_DSHOW)
            if not cap.isOpened():
                cap.release()
                messagebox.showerror("Camera Test", "Could not open camera index 1.")
                return
            messagebox.showinfo("Camera Test", "Camera opened. A preview window will appear.\nPress Q to close it.")
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                cv2.imshow("Camera Test - Press Q to close", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
            cap.release()
            cv2.destroyAllWindows()
        except Exception as exc:
            messagebox.showerror("Camera Test Error", str(exc))

    # ---------------- ADMIN SECURITY / LOGIN ----------------
    def check_admin_login(self):
        saved = self.setting_get("admin_password_hash")
        if not saved:
            messagebox.showinfo(
                "First-time Admin Setup",
                "No admin password is set. Please create one to protect this dashboard."
            )
            if not self.set_admin_password(first_setup=True):
                self.destroy()
                return
        else:
            if not self.login_dialog():
                self.destroy()
                return
        self.show_page("Overview")

    def login_dialog(self):
        dialog = ctk.CTkToplevel(self)
        dialog.title("Administrator Login")
        dialog.geometry("390x260")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()
        dialog.protocol("WM_DELETE_WINDOW", lambda: (dialog.destroy(), setattr(dialog, "accepted", False)))
        dialog.accepted = False

        ctk.CTkLabel(dialog, text="ADMIN LOGIN", font=("Arial", 22, "bold"),
                     text_color="#163A70").pack(pady=(28, 8))
        ctk.CTkLabel(dialog, text="Enter your dashboard password",
                     text_color="#64748B").pack(pady=(0, 12))
        entry = ctk.CTkEntry(dialog, show="*", width=280, height=38,
                             placeholder_text="Admin password")
        entry.pack(pady=8)
        entry.focus_set()

        def verify():
            password = entry.get()
            if self.verify_password(password):
                dialog.accepted = True
                dialog.destroy()
            else:
                messagebox.showerror("Login Failed", "Incorrect admin password.", parent=dialog)
                entry.delete(0, "end")
        ctk.CTkButton(dialog, text="Login", width=150, command=verify).pack(pady=18)
        self.wait_window(dialog)
        return dialog.accepted

    def verify_password(self, password):
        saved = self.setting_get("admin_password_hash")
        if not saved or ":" not in saved:
            return False
        try:
            salt_hex, digest_hex = saved.split(":", 1)
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(digest_hex)
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200000)
            return secrets.compare_digest(actual, expected)
        except Exception:
            return False

    def page_admin_security(self):
        panel = ctk.CTkFrame(self.page_area, fg_color="white", corner_radius=14)
        panel.grid(row=0, column=0, sticky="nsew")
        ctk.CTkLabel(panel, text="ADMIN SECURITY", font=("Arial", 21, "bold"),
                     text_color="#163A70").pack(anchor="w", padx=22, pady=(22, 10))
        ctk.CTkLabel(
            panel,
            text="The dashboard requires an administrator password at startup. You can change it below. "
                 "The password is stored as a salted PBKDF2 hash in the local app_settings table.",
            wraplength=850, justify="left", text_color="#64748B"
        ).pack(anchor="w", padx=22, pady=(0, 18))
        ctk.CTkButton(panel, text="Change Admin Password", width=260, height=44,
                      command=self.change_admin_password).pack(anchor="w", padx=22, pady=8)

    def set_admin_password(self, first_setup=False):
        password = simpledialog.askstring(
            "Set Admin Password", "Create a password (at least 8 characters):",
            show="*", parent=self
        )
        if password is None or len(password) < 8:
            if password is not None:
                messagebox.showwarning("Password Too Short", "Use at least 8 characters.")
            return False
        confirm = simpledialog.askstring(
            "Confirm Password", "Enter the password again:", show="*", parent=self
        )
        if confirm != password:
            messagebox.showerror("Password Mismatch", "The passwords did not match.")
            return False
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200000)
        self.setting_set("admin_password_hash", salt.hex() + ":" + digest.hex())
        messagebox.showinfo("Password Saved", "Administrator password has been saved.")
        return True

    def change_admin_password(self):
        old = simpledialog.askstring("Verify Admin", "Enter current admin password:", show="*", parent=self)
        if old is None:
            return
        if not self.verify_password(old):
            messagebox.showerror("Incorrect Password", "Current password is incorrect.")
            return
        self.set_admin_password()

    # ---------------- REFRESH / EXIT ----------------
    def refresh_current_page(self):
        self.show_page(self.current_page)

    def exit_application(self):
        if messagebox.askyesno("Exit", "Close Smart Attendance System?"):
            self.destroy()


if __name__ == "__main__":
    app = AttendanceDashboard()
    app.mainloop()
