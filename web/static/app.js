(() => {
  "use strict";

  const PAGE_TITLES = {
    overview: "Overview",
    register: "Register Student",
    capture: "Capture Face",
    recognize: "Live Recognition",
    attendance: "Attendance Records",
    students: "Student List",
    reports: "Reports & Export",
    train: "Train Model",
    settings: "System & Security",
  };

  const ADMIN_ONLY_PAGES = new Set(["register", "capture", "students", "train", "settings"]);

  let currentPage = "overview";
  let authMode = "login"; // "login" | "guest" | "setup"
  let currentRole = null; // "admin" | "guest" | null
  let guestAvailable = false;
  let capStream = null;
  let recStream = null;
  let recTimer = null;
  let recInFlight = false;
  const sessionSeen = new Map();

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  let toastTimer = null;
  function showToast(msg, type = "info") {
    const el = $("toast");
    el.textContent = msg;
    el.className = "toast" + (type === "error" ? " error" : type === "success" ? " success" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  async function api(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      ...options,
    });
    if (resp.status === 401 && !url.startsWith("/api/auth/")) {
      stopAllCameras();
      await checkAuth();
      throw new Error("Session expired. Please log in again.");
    }
    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const msg = (data && (data.detail || data.message)) || `Request failed (${resp.status})`;
      const err = new Error(msg);
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function updateTodayLabel() {
    $("today-label").textContent = new Date().toLocaleDateString(undefined, {
      day: "2-digit",
      month: "long",
      year: "numeric",
    });
  }

  // ---------------- AUTH ----------------
  function applyRoleUI(role) {
    const isGuest = role === "guest";
    document.querySelectorAll(".admin-only").forEach((el) => {
      el.classList.toggle("hidden", isGuest);
    });
    $("role-badge").classList.toggle("hidden", !isGuest);
    if (isGuest && ADMIN_ONLY_PAGES.has(currentPage)) {
      currentPage = "overview";
    }
  }

  function renderAuthCard(mode, guestEnabled, checkinEnabled) {
    authMode = mode;
    guestAvailable = !!guestEnabled;
    $("auth-error").classList.add("hidden");
    $("auth-password").value = "";
    $("auth-password-confirm").value = "";

    const toggleBtn = $("btn-auth-mode-toggle");
    $("link-public-checkin").classList.toggle("hidden", !checkinEnabled);

    if (authMode === "setup") {
      $("auth-title").textContent = "First-Time Admin Setup";
      $("auth-desc").textContent = "Create an administrator password (at least 8 characters) to secure this system.";
      $("auth-confirm-group").classList.remove("hidden");
      $("auth-submit").textContent = "Create Password";
      toggleBtn.classList.add("hidden");
    } else if (authMode === "guest") {
      $("auth-title").textContent = "Guest Demo Login";
      $("auth-desc").textContent = "Enter the guest password for read-only dashboard & check-in access.";
      $("auth-confirm-group").classList.add("hidden");
      $("auth-submit").textContent = "Enter Guest Demo";
      toggleBtn.textContent = "Switch to Admin Login";
      toggleBtn.classList.remove("hidden");
    } else {
      $("auth-title").textContent = "Admin Login";
      $("auth-desc").textContent = "Enter your administrator password to continue.";
      $("auth-confirm-group").classList.add("hidden");
      $("auth-submit").textContent = "Login";
      if (guestAvailable) {
        toggleBtn.textContent = "Switch to Guest Demo Login";
        toggleBtn.classList.remove("hidden");
      } else {
        toggleBtn.classList.add("hidden");
      }
    }
    setTimeout(() => $("auth-password").focus(), 60);
  }

  async function checkAuth() {
    try {
      const st = await api("/api/auth/status");
      if (st.authenticated) {
        currentRole = st.role || "admin";
        $("auth-screen").classList.add("hidden");
        $("app-shell").classList.remove("hidden");
        applyRoleUI(currentRole);
        updateTodayLabel();
        navigate(currentPage);
        return;
      }
      currentRole = null;
      $("app-shell").classList.add("hidden");
      $("auth-screen").classList.remove("hidden");
      renderAuthCard(st.needs_setup ? "setup" : "login", st.guest_enabled, st.public_checkin_enabled);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("btn-auth-mode-toggle").addEventListener("click", () => {
    const next = authMode === "guest" ? "login" : "guest";
    renderAuthCard(next, guestAvailable, !$("link-public-checkin").classList.contains("hidden"));
  });

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("auth-error");
    errEl.classList.add("hidden");
    const password = $("auth-password").value;

    if (authMode === "setup") {
      const confirm = $("auth-password-confirm").value;
      if (password.length < 8) {
        errEl.textContent = "Password must be at least 8 characters.";
        errEl.classList.remove("hidden");
        return;
      }
      if (password !== confirm) {
        errEl.textContent = "Passwords do not match.";
        errEl.classList.remove("hidden");
        return;
      }
    }

    try {
      let endpoint = "/api/auth/login";
      if (authMode === "setup") endpoint = "/api/auth/setup";
      if (authMode === "guest") endpoint = "/api/auth/guest-login";
      await api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      await checkAuth();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  $("btn-logout").addEventListener("click", async () => {
    stopAllCameras();
    try {
      await api("/api/auth/logout", { method: "POST" });
    } finally {
      await checkAuth();
    }
  });

  // ---------------- NAVIGATION ----------------
  function navigate(page) {
    if (!PAGE_TITLES[page]) page = "overview";
    if (currentRole === "guest" && ADMIN_ONLY_PAGES.has(page)) page = "overview";
    if (currentPage === "capture" && page !== "capture") stopCaptureCamera();
    if (currentPage === "recognize" && page !== "recognize") stopRecognition();

    currentPage = page;
    $("page-title").textContent = PAGE_TITLES[page];
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.page === page);
    });
    document.querySelectorAll(".page").forEach((sec) => {
      sec.classList.toggle("hidden", sec.id !== `page-${page}`);
    });
    $("sidebar").classList.remove("open");

    if (page === "overview") loadOverview();
    if (page === "capture") loadCaptureStudents();
    if (page === "attendance") loadAttendance();
    if (page === "students") loadStudents();
    if (page === "reports") loadReports();
    if (page === "train") loadModelStatus();
    if (page === "settings") loadSettings();
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => navigate(btn.dataset.page));
  });
  document.querySelectorAll("[data-goto]").forEach((btn) => {
    btn.addEventListener("click", () => navigate(btn.dataset.goto));
  });
  $("btn-refresh").addEventListener("click", () => navigate(currentPage));
  $("btn-menu").addEventListener("click", () => $("sidebar").classList.toggle("open"));

  // ---------------- OVERVIEW ----------------
  async function loadOverview() {
    try {
      const [stats, recent] = await Promise.all([
        api("/api/stats"),
        api("/api/attendance?limit=8"),
      ]);
      $("stat-total").textContent = stats.total_students;
      $("stat-present").textContent = stats.present_today;
      $("stat-absent").textContent = stats.absent_today;
      $("stat-rate").textContent = `${stats.attendance_rate}%`;
      $("overview-model-status").textContent = stats.model_ready
        ? `Model ready (${stats.trained_students} trained student(s)).`
        : "Model not trained yet. Capture student faces and open Train Model.";

      const tbody = $("overview-recent-body");
      if (!recent.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">No attendance records yet.</td></tr>';
        return;
      }
      tbody.innerHTML = recent
        .map(
          (r) => `
          <tr>
            <td>${escapeHtml(r.name)}</td>
            <td>${escapeHtml(r.student_id)}</td>
            <td>${escapeHtml(r.date)}</td>
            <td>${escapeHtml(r.time)}</td>
            <td>${escapeHtml(r.subject_name || "—")}</td>
            <td><span class="badge badge-green">${escapeHtml(r.status)}</span></td>
          </tr>`
        )
        .join("");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------------- REGISTER STUDENT ----------------
  $("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("register-msg");
    msg.classList.add("hidden");
    const payload = {
      student_id: $("reg-id").value.trim(),
      name: $("reg-name").value.trim(),
      email: $("reg-email").value.trim(),
    };
    try {
      await api("/api/students", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      msg.textContent = `Student ${payload.name} (${payload.student_id}) registered successfully!`;
      msg.className = "alert alert-success";
      $("register-form").reset();
      showToast("Student registered", "success");
    } catch (err) {
      msg.textContent = err.message;
      msg.className = "alert alert-error";
    }
  });

  // ---------------- STUDENT LIST ----------------
  let stuSearchTimer = null;
  $("stu-search").addEventListener("input", () => {
    clearTimeout(stuSearchTimer);
    stuSearchTimer = setTimeout(loadStudents, 220);
  });
  $("btn-stu-reload").addEventListener("click", loadStudents);

  async function loadStudents() {
    try {
      const q = encodeURIComponent($("stu-search").value.trim());
      const rows = await api(`/api/students?search=${q}`);
      const tbody = $("stu-body");
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted">No students found.</td></tr>';
        return;
      }
      tbody.innerHTML = rows
        .map(
          (s) => `
          <tr>
            <td><strong>${escapeHtml(s.student_id)}</strong></td>
            <td>${escapeHtml(s.name)}</td>
            <td>${escapeHtml(s.email || "—")}</td>
            <td><span class="badge ${s.face_images >= 10 ? "badge-green" : "badge-blue"}">${s.face_images} / 30</span></td>
            <td>
              <button class="btn btn-sm btn-secondary btn-edit-stu"
                data-id="${s.id}"
                data-sid="${escapeHtml(s.student_id)}"
                data-name="${escapeHtml(s.name)}"
                data-email="${escapeHtml(s.email)}">Edit</button>
              <button class="btn btn-sm btn-danger btn-del-stu"
                data-id="${s.id}"
                data-name="${escapeHtml(s.name)}"
                data-sid="${escapeHtml(s.student_id)}">Remove</button>
            </td>
          </tr>`
        )
        .join("");

      tbody.querySelectorAll(".btn-edit-stu").forEach((btn) => {
        btn.addEventListener("click", () => {
          $("edit-db-id").value = btn.dataset.id;
          $("edit-sid").value = btn.dataset.sid;
          $("edit-name").value = btn.dataset.name;
          $("edit-email").value = btn.dataset.email;
          $("edit-modal").classList.remove("hidden");
        });
      });

      tbody.querySelectorAll(".btn-del-stu").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const ok = confirm(
            `Remove ${btn.dataset.name} (${btn.dataset.sid})?\n\nAttendance history will be preserved and face images will be archived.`
          );
          if (!ok) return;
          try {
            const res = await api(`/api/students/${btn.dataset.id}`, { method: "DELETE" });
            showToast(res.message, "success");
            loadStudents();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      });
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("edit-cancel").addEventListener("click", () => $("edit-modal").classList.add("hidden"));
  $("edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("edit-db-id").value;
    try {
      await api(`/api/students/${id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("edit-name").value.trim(),
          email: $("edit-email").value.trim(),
        }),
      });
      $("edit-modal").classList.add("hidden");
      showToast("Student updated", "success");
      loadStudents();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // ---------------- ATTENDANCE RECORDS ----------------
  let attSearchTimer = null;
  $("att-search").addEventListener("input", () => {
    clearTimeout(attSearchTimer);
    attSearchTimer = setTimeout(loadAttendance, 220);
  });
  $("btn-att-reload").addEventListener("click", loadAttendance);

  async function loadAttendance() {
    try {
      const q = encodeURIComponent($("att-search").value.trim());
      const rows = await api(`/api/attendance?search=${q}`);
      const tbody = $("att-body");
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="7" class="muted">No attendance records found.</td></tr>';
        return;
      }
      tbody.innerHTML = rows
        .map(
          (r) => `
          <tr>
            <td>${escapeHtml(r.id)}</td>
            <td>${escapeHtml(r.student_id)}</td>
            <td>${escapeHtml(r.name)}</td>
            <td>${escapeHtml(r.date)}</td>
            <td>${escapeHtml(r.time)}</td>
            <td>${escapeHtml(r.subject_name || "—")}</td>
            <td><span class="badge badge-green">${escapeHtml(r.status)}</span></td>
          </tr>`
        )
        .join("");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------------- REPORTS ----------------
  async function loadReports() {
    try {
      const data = await api("/api/reports");
      $("rep-daily-body").innerHTML = data.daily.length
        ? data.daily
            .map(
              (d) => `<tr><td>${escapeHtml(d.date)}</td><td>${d.present_count}</td><td>${d.record_count}</td></tr>`
            )
            .join("")
        : '<tr><td colspan="3" class="muted">No daily records yet.</td></tr>';

      $("rep-monthly-body").innerHTML = data.monthly.length
        ? data.monthly
            .map(
              (m) => `<tr><td>${escapeHtml(m.month)}</td><td>${m.student_count}</td><td>${m.record_count}</td></tr>`
            )
            .join("")
        : '<tr><td colspan="3" class="muted">No monthly records yet.</td></tr>';
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------------- TRAIN MODEL ----------------
  async function loadModelStatus() {
    try {
      const st = await api("/api/model/status");
      $("train-summary").innerHTML = `
        <div class="status-box"><div class="label">Model Status</div><div class="value">${st.model_loaded ? "READY" : "NOT TRAINED"}</div></div>
        <div class="status-box"><div class="label">Trained Students</div><div class="value">${st.trained_students}</div></div>
        <div class="status-box"><div class="label">Total Face Images</div><div class="value">${st.total_face_images}</div></div>
        <div class="status-box"><div class="label">Last Loaded</div><div class="value" style="font-size:14px;">${escapeHtml(st.model_loaded_at || "—")}</div></div>
      `;
      $("train-folders-body").innerHTML = st.face_folders.length
        ? st.face_folders
            .map((f) => `<tr><td>${escapeHtml(f.student_id)}</td><td>${f.images}</td></tr>`)
            .join("")
        : '<tr><td colspan="2" class="muted">No captured face folders yet.</td></tr>';
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("btn-train-model").addEventListener("click", async () => {
    const btn = $("btn-train-model");
    btn.disabled = true;
    $("train-status").textContent = "Training LBPH model...";
    try {
      const res = await api("/api/model/train", { method: "POST" });
      $("train-status").textContent = `Trained ${res.total_students} student(s) with ${res.total_images} image(s).`;
      showToast("Model trained successfully!", "success");
      loadModelStatus();
    } catch (err) {
      $("train-status").textContent = err.message;
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // ---------------- SETTINGS & PASSWORD ----------------
  let publicCheckinEnabled = true;

  function renderPublicCheckinState(enabled) {
    publicCheckinEnabled = !!enabled;
    const badge = $("public-checkin-badge");
    const btn = $("btn-toggle-checkin");
    badge.textContent = publicCheckinEnabled ? "ENABLED" : "DISABLED";
    badge.className = "badge " + (publicCheckinEnabled ? "badge-green" : "badge-red");
    btn.textContent = publicCheckinEnabled ? "Disable Check-In Page" : "Enable Check-In Page";
  }

  async function loadSettings() {
    try {
      const st = await api("/api/settings/status");
      const rows = [
        ["SQLite Database", st.database_exists, st.database_exists ? "FOUND" : "MISSING"],
        ["LBPH Trained Model", st.model_exists, st.model_exists ? "FOUND" : "NOT TRAINED"],
        ["Labels JSON", st.labels_exists, st.labels_exists ? "FOUND" : "MISSING"],
        ["Haar Cascade", st.cascade_exists, st.cascade_exists ? "FOUND" : "MISSING"],
        ["OpenCV Version", true, st.opencv_version],
        ["OpenCV Face Module (LBPH)", st.opencv_face_module, st.opencv_face_module ? "AVAILABLE" : "MISSING"],
        ["SESSION_SECRET Env Var", st.session_secret_configured, st.session_secret_configured ? "SET" : "EPHEMERAL"],
        ["Guest Demo Login", st.guest_enabled, st.guest_enabled ? "ENABLED" : "DISABLED"],
        ["Public Check-In (/checkin)", st.public_checkin_enabled, st.public_checkin_enabled ? "ENABLED" : "DISABLED"],
      ];
      $("settings-status-list").innerHTML = rows
        .map(
          ([label, ok, text]) => `
          <div class="status-row">
            <span class="name">${escapeHtml(label)}</span>
            <span class="badge ${ok ? "badge-green" : "badge-red"}">${escapeHtml(text)}</span>
          </div>`
        )
        .join("");

      $("share-checkin-url").value = `${window.location.origin}/checkin`;
      renderPublicCheckinState(st.public_checkin_enabled);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  $("btn-copy-checkin").addEventListener("click", async () => {
    const url = $("share-checkin-url").value;
    try {
      await navigator.clipboard.writeText(url);
      showToast("Check-in link copied!", "success");
    } catch {
      $("share-checkin-url").select();
      document.execCommand("copy");
      showToast("Check-in link copied!", "success");
    }
  });

  $("btn-toggle-checkin").addEventListener("click", async () => {
    try {
      const res = await api("/api/settings/public-checkin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !publicCheckinEnabled }),
      });
      renderPublicCheckinState(res.public_checkin_enabled);
      showToast(res.message, "success");
      loadSettings();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("guest-pw-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("guest-pw-msg");
    msg.classList.add("hidden");
    const pw = $("guest-pw-input").value.trim();
    if (pw.length < 6) {
      msg.textContent = "Guest password must be at least 6 characters.";
      msg.className = "alert alert-error";
      return;
    }
    try {
      const res = await api("/api/auth/guest-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: pw }),
      });
      msg.textContent = res.message;
      msg.className = "alert alert-success";
      $("guest-pw-form").reset();
      showToast("Guest password updated", "success");
      loadSettings();
    } catch (err) {
      msg.textContent = err.message;
      msg.className = "alert alert-error";
    }
  });

  $("btn-disable-guest").addEventListener("click", async () => {
    const msg = $("guest-pw-msg");
    msg.classList.add("hidden");
    try {
      const res = await api("/api/auth/guest-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: "" }),
      });
      msg.textContent = res.message;
      msg.className = "alert alert-success";
      showToast("Guest login disabled", "success");
      loadSettings();
    } catch (err) {
      msg.textContent = err.message;
      msg.className = "alert alert-error";
    }
  });

  $("change-pw-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("pw-msg");
    msg.classList.add("hidden");
    const current_password = $("pw-current").value;
    const new_password = $("pw-new").value;
    const confirm = $("pw-confirm").value;
    if (new_password !== confirm) {
      msg.textContent = "New passwords do not match.";
      msg.className = "alert alert-error";
      return;
    }
    try {
      await api("/api/auth/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password, new_password }),
      });
      msg.textContent = "Password updated successfully.";
      msg.className = "alert alert-success";
      $("change-pw-form").reset();
      showToast("Password updated", "success");
    } catch (err) {
      msg.textContent = err.message;
      msg.className = "alert alert-error";
    }
  });

  // ---------------- WEBCAM HELPERS ----------------
  function stopAllCameras() {
    stopCaptureCamera();
    stopRecognition();
  }

  async function openWebcam(videoEl) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error(
        "Webcam API unavailable. Open this app via HTTPS (or http://localhost) in a modern browser."
      );
    }
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
      audio: false,
    });
    videoEl.srcObject = stream;
    await videoEl.play();
    return stream;
  }

  function grabFrameBlob(videoEl, quality = 0.85) {
    const w = videoEl.videoWidth || 640;
    const h = videoEl.videoHeight || 480;
    const tmp = document.createElement("canvas");
    tmp.width = w;
    tmp.height = h;
    const ctx = tmp.getContext("2d");
    ctx.drawImage(videoEl, 0, 0, w, h);
    return new Promise((resolve) => tmp.toBlob(resolve, "image/jpeg", quality));
  }

  // ---------------- CAPTURE FACE ----------------
  async function loadCaptureStudents() {
    try {
      const students = await api("/api/students");
      const sel = $("capture-student-select");
      const prev = sel.value;
      sel.innerHTML =
        '<option value="">-- Select Student --</option>' +
        students
          .map(
            (s) =>
              `<option value="${escapeHtml(s.student_id)}" data-count="${s.face_images}">${escapeHtml(s.name)} (${escapeHtml(s.student_id)}) — ${s.face_images}/30</option>`
          )
          .join("");
      if (prev && students.some((s) => s.student_id === prev)) {
        sel.value = prev;
      }
      updateCapCount();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function updateCapCount() {
    const sel = $("capture-student-select");
    const opt = sel.selectedOptions[0];
    $("cap-count").textContent = opt && opt.dataset.count ? opt.dataset.count : "0";
  }

  $("capture-student-select").addEventListener("change", updateCapCount);

  $("btn-cap-start").addEventListener("click", async () => {
    try {
      capStream = await openWebcam($("cap-video"));
      $("cap-placeholder").classList.add("hidden");
      $("btn-cap-start").disabled = true;
      $("btn-cap-stop").disabled = false;
      $("btn-cap-snap").disabled = false;
      $("cap-feedback").textContent = "Camera active. Press Space or Capture Face.";
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  function stopCaptureCamera() {
    if (capStream) {
      capStream.getTracks().forEach((t) => t.stop());
      capStream = null;
    }
    const video = $("cap-video");
    if (video) video.srcObject = null;
    const canvas = $("cap-canvas");
    if (canvas) canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
    if ($("cap-placeholder")) $("cap-placeholder").classList.remove("hidden");
    if ($("btn-cap-start")) $("btn-cap-start").disabled = false;
    if ($("btn-cap-stop")) $("btn-cap-stop").disabled = true;
    if ($("btn-cap-snap")) $("btn-cap-snap").disabled = true;
  }

  $("btn-cap-stop").addEventListener("click", stopCaptureCamera);

  async function captureOneFace() {
    const sid = $("capture-student-select").value;
    if (!sid) {
      showToast("Select a student first.", "error");
      return;
    }
    if (!capStream) return;

    const btn = $("btn-cap-snap");
    btn.disabled = true;
    try {
      const blob = await grabFrameBlob($("cap-video"), 0.9);
      const fd = new FormData();
      fd.append("student_id", sid);
      fd.append("image", blob, "frame.jpg");

      const res = await fetch("/api/faces/capture", {
        method: "POST",
        body: fd,
        credentials: "same-origin",
      });
      const data = await res.json();
      $("cap-count").textContent = data.count ?? $("cap-count").textContent;
      $("cap-feedback").textContent = data.message || "";

      const opt = $("capture-student-select").selectedOptions[0];
      if (opt && typeof data.count === "number") {
        opt.dataset.count = String(data.count);
        opt.textContent = opt.textContent.replace(/—\s*\d+\/30$/, `— ${data.count}/30`);
      }

      const canvas = $("cap-canvas");
      const video = $("cap-video");
      canvas.width = video.videoWidth || 640;
      canvas.height = video.videoHeight || 480;
      const ctx = canvas.getContext("2d");
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (data.box) {
        ctx.strokeStyle = "#22C55E";
        ctx.lineWidth = 3;
        ctx.strokeRect(data.box.x, data.box.y, data.box.w, data.box.h);
        setTimeout(() => ctx.clearRect(0, 0, canvas.width, canvas.height), 900);
      }

      if (res.ok && data.saved) {
        showToast(data.message, "success");
      } else {
        showToast(data.message || "Could not capture face", "error");
      }
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      if (capStream) btn.disabled = false;
    }
  }

  $("btn-cap-snap").addEventListener("click", captureOneFace);

  $("btn-cap-clear").addEventListener("click", async () => {
    const sid = $("capture-student-select").value;
    if (!sid) {
      showToast("Select a student first.", "error");
      return;
    }
    if (!confirm(`Archive all captured face images for ${sid}?`)) return;
    try {
      const res = await api(`/api/faces/${encodeURIComponent(sid)}`, { method: "DELETE" });
      showToast(res.message, "success");
      loadCaptureStudents();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.addEventListener("keydown", (e) => {
    if (
      currentPage === "capture" &&
      capStream &&
      e.code === "Space" &&
      !["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(document.activeElement.tagName)
    ) {
      e.preventDefault();
      captureOneFace();
    }
  });

  // ---------------- LIVE RECOGNITION ----------------
  $("rec-threshold").addEventListener("input", () => {
    $("rec-threshold-val").textContent = $("rec-threshold").value;
  });

  $("btn-rec-start").addEventListener("click", async () => {
    try {
      sessionSeen.clear();
      $("rec-log-list").innerHTML = "";
      recStream = await openWebcam($("rec-video"));
      $("rec-placeholder").classList.add("hidden");
      $("btn-rec-start").disabled = true;
      $("btn-rec-stop").disabled = false;
      $("rec-status-line").textContent = "Scanning faces...";
      recTimer = setInterval(runRecognitionTick, 850);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  function stopRecognition() {
    if (recTimer) {
      clearInterval(recTimer);
      recTimer = null;
    }
    recInFlight = false;
    if (recStream) {
      recStream.getTracks().forEach((t) => t.stop());
      recStream = null;
    }
    const video = $("rec-video");
    if (video) video.srcObject = null;
    const canvas = $("rec-canvas");
    if (canvas) canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
    if ($("rec-placeholder")) $("rec-placeholder").classList.remove("hidden");
    if ($("btn-rec-start")) $("btn-rec-start").disabled = false;
    if ($("btn-rec-stop")) $("btn-rec-stop").disabled = true;
    if ($("rec-status-line")) $("rec-status-line").textContent = "Idle";
  }

  $("btn-rec-stop").addEventListener("click", stopRecognition);

  async function runRecognitionTick() {
    if (!recStream || recInFlight) return;
    const video = $("rec-video");
    if (!video.videoWidth) return;

    recInFlight = true;
    try {
      const blob = await grabFrameBlob(video, 0.8);
      const fd = new FormData();
      fd.append("image", blob, "frame.jpg");
      fd.append("threshold", $("rec-threshold").value);
      fd.append("subject_name", $("rec-subject").value.trim());
      fd.append("professor", $("rec-professor").value.trim());
      fd.append("class_day", $("rec-day").value.trim());
      fd.append("class_time", $("rec-time").value.trim());

      const data = await api("/api/recognize", { method: "POST", body: fd });
      drawRecognitionBoxes(data);
    } catch (err) {
      $("rec-status-line").textContent = err.message;
    } finally {
      recInFlight = false;
    }
  }

  function drawRecognitionBoxes(data) {
    const canvas = $("rec-canvas");
    const width = data.frame_width || 640;
    const height = data.frame_height || 480;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, width, height);

    if (!data.model_ready) {
      $("rec-status-line").textContent = "Model not trained. Go to Train Model first.";
    } else {
      $("rec-status-line").textContent = `Active — ${data.faces.length} face(s) in view`;
    }

    ctx.font = "bold 15px Arial, sans-serif";
    for (const face of data.faces) {
      let color = "#EF4444";
      if (face.status === "PRESENT - ATTENDANCE SAVED") color = "#22C55E";
      else if (face.status === "ALREADY MARKED PRESENT") color = "#F59E0B";

      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      ctx.strokeRect(face.x, face.y, face.w, face.h);

      const labelTop = face.student_id ? `${face.name} (${face.student_id})` : face.name;
      const topY = Math.max(face.y - 8, 20);
      ctx.fillStyle = "rgba(15, 23, 42, 0.72)";
      ctx.fillRect(face.x, topY - 17, Math.max(ctx.measureText(labelTop).width + 10, face.w), 22);
      ctx.fillStyle = color;
      ctx.fillText(labelTop, face.x + 5, topY - 1);

      const confTxt = face.confidence !== null ? ` [${face.confidence}]` : "";
      const botText = `${face.status}${confTxt}`;
      const botY = Math.min(face.y + face.h + 18, height - 6);
      ctx.fillStyle = "rgba(15, 23, 42, 0.72)";
      ctx.fillRect(face.x, botY - 15, Math.max(ctx.measureText(botText).width + 10, face.w), 20);
      ctx.fillStyle = color;
      ctx.fillText(botText, face.x + 5, botY);

      if (face.recognized && face.student_id) {
        const key = `${face.student_id}|${face.status}`;
        if (!sessionSeen.has(key)) {
          sessionSeen.set(key, true);
          const li = document.createElement("li");
          const timeStr = new Date().toLocaleTimeString();
          li.innerHTML = `<strong>${escapeHtml(face.name)}</strong> (${escapeHtml(face.student_id)})<br /><span class="muted">${escapeHtml(face.status)} • ${escapeHtml(timeStr)}</span>`;
          $("rec-log-list").prepend(li);
        }
      }
    }
  }

  // ---------------- INIT ----------------
  checkAuth();
})();
