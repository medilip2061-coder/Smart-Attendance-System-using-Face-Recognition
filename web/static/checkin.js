(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  let stream = null;
  let timer = null;
  let inFlight = false;
  const seen = new Set();

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  async function checkPublicStatus() {
    try {
      const resp = await fetch("/api/public/status");
      const st = await resp.json();
      if (!st.enabled) {
        $("ci-disabled-msg").classList.remove("hidden");
        $("btn-ci-start").disabled = true;
        $("ci-status").textContent = "Disabled";
        return false;
      }
      if (!st.model_ready) {
        $("ci-banner").textContent =
          "The recognition model is not trained yet. Please ask the admin to capture faces and train the model.";
        $("ci-status").textContent = "Model not trained";
      } else {
        $("ci-status").textContent = `Ready (${st.trained_students} registered student(s))`;
      }
      return true;
    } catch (err) {
      $("ci-status").textContent = "Unable to connect to server";
      return false;
    }
  }

  function grabFrameBlob(videoEl, quality = 0.8) {
    const w = videoEl.videoWidth || 640;
    const h = videoEl.videoHeight || 480;
    const tmp = document.createElement("canvas");
    tmp.width = w;
    tmp.height = h;
    tmp.getContext("2d").drawImage(videoEl, 0, 0, w, h);
    return new Promise((resolve) => tmp.toBlob(resolve, "image/jpeg", quality));
  }

  function stopCamera() {
    if (timer) {
      clearInterval(timer);
      timer = null;
    }
    inFlight = false;
    if (stream) {
      stream.getTracks().forEach((t) => t.stop());
      stream = null;
    }
    $("ci-video").srcObject = null;
    const canvas = $("ci-canvas");
    canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height);
    $("ci-placeholder").classList.remove("hidden");
    $("btn-ci-start").disabled = false;
    $("btn-ci-stop").disabled = true;
    $("ci-status").textContent = "Stopped";
  }

  $("btn-ci-start").addEventListener("click", async () => {
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error("Webcam API requires HTTPS or localhost in a modern browser.");
      }
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
        audio: false,
      });
      $("ci-video").srcObject = stream;
      await $("ci-video").play();
      $("ci-placeholder").classList.add("hidden");
      $("btn-ci-start").disabled = true;
      $("btn-ci-stop").disabled = false;
      $("ci-status").textContent = "Scanning...";
      timer = setInterval(scanTick, 900);
    } catch (err) {
      $("ci-status").textContent = err.message;
      const resEl = $("ci-result");
      resEl.className = "checkin-result error";
      resEl.textContent = err.message;
      resEl.classList.remove("hidden");
    }
  });

  $("btn-ci-stop").addEventListener("click", stopCamera);

  async function scanTick() {
    if (!stream || inFlight) return;
    const video = $("ci-video");
    if (!video.videoWidth) return;

    inFlight = true;
    try {
      const blob = await grabFrameBlob(video, 0.8);
      const fd = new FormData();
      fd.append("image", blob, "frame.jpg");
      fd.append("subject_name", $("ci-subject").value.trim());
      fd.append("class_time", $("ci-time").value.trim());

      const resp = await fetch("/api/public/checkin", { method: "POST", body: fd });
      const data = await resp.json();
      if (!resp.ok) {
        $("ci-status").textContent = data.detail || "Check-in failed";
        return;
      }
      drawResults(data);
    } catch (err) {
      $("ci-status").textContent = "Network error while scanning";
    } finally {
      inFlight = false;
    }
  }

  function drawResults(data) {
    const canvas = $("ci-canvas");
    const width = data.frame_width || 640;
    const height = data.frame_height || 480;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, width, height);

    if (!data.model_ready) {
      $("ci-status").textContent = "Model not trained yet";
      return;
    }

    $("ci-status").textContent = `Scanning (${data.faces.length} face(s))`;
    ctx.font = "bold 15px Arial, sans-serif";

    for (const face of data.faces) {
      let color = "#EF4444";
      if (face.status === "PRESENT - ATTENDANCE SAVED") color = "#22C55E";
      else if (face.status === "ALREADY MARKED PRESENT") color = "#F59E0B";

      ctx.strokeStyle = color;
      ctx.lineWidth = 3;
      ctx.strokeRect(face.x, face.y, face.w, face.h);

      const topText = face.student_id ? `${face.name} (${face.student_id})` : face.name;
      const topY = Math.max(face.y - 8, 20);
      ctx.fillStyle = "rgba(15, 23, 42, 0.72)";
      ctx.fillRect(face.x, topY - 17, Math.max(ctx.measureText(topText).width + 10, face.w), 22);
      ctx.fillStyle = color;
      ctx.fillText(topText, face.x + 5, topY - 1);

      const botY = Math.min(face.y + face.h + 18, height - 6);
      ctx.fillStyle = "rgba(15, 23, 42, 0.72)";
      ctx.fillRect(face.x, botY - 15, Math.max(ctx.measureText(face.status).width + 10, face.w), 20);
      ctx.fillStyle = color;
      ctx.fillText(face.status, face.x + 5, botY);

      if (face.recognized && face.student_id) {
        const resEl = $("ci-result");
        resEl.classList.remove("hidden");
        resEl.className =
          "checkin-result " + (face.status === "PRESENT - ATTENDANCE SAVED" ? "success" : "info");
        resEl.innerHTML = `<strong>${escapeHtml(face.name)}</strong> (${escapeHtml(face.student_id)}) — ${escapeHtml(face.status)}`;

        const key = `${face.student_id}|${face.status}`;
        if (!seen.has(key)) {
          seen.add(key);
          const li = document.createElement("li");
          li.innerHTML = `<strong>${escapeHtml(face.name)}</strong> (${escapeHtml(face.student_id)})<br /><span class="muted">${escapeHtml(face.status)} • ${escapeHtml(new Date().toLocaleTimeString())}</span>`;
          $("ci-log").prepend(li);
        }
      }
    }
  }

  checkPublicStatus();
})();
