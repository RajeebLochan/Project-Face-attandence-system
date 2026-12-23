/*
 * Guided enrolment photos: front, left, right, up. Each captured JPEG is placed into the
 * form's normal file input, so the server validates exactly the same upload whether it came
 * from the camera or from a chosen file. A captured photo is also checked straight away, so a
 * wrong angle can be retaken on the spot; the form submission repeats every check.
 * Camera tracks are released after the last photo, on Stop, on submit and when the page is left.
 */
(function () {
  "use strict";

  const MAX_SIDE = 1280;
  const GUIDE = {
    front: { arrow: "\u25CF", text: "Look straight at the camera" },
    left: { arrow: "\u2190", text: "Turn the head to your left" },
    right: { arrow: "\u2192", text: "Turn the head to your right" },
    up: { arrow: "\u2191", text: "Lift the chin and look up" },
  };

  document.querySelectorAll("[data-guided-capture]").forEach((root) => {
    const find = (selector) => root.querySelector(selector);
    const video = find("[data-video]");
    const placeholder = find("[data-placeholder]");
    const prompt = find("[data-prompt]");
    const promptArrow = find("[data-prompt-arrow]");
    const promptText = find("[data-prompt-text]");
    const startButton = find("[data-start]");
    const captureButton = find("[data-capture]");
    const stopButton = find("[data-stop]");
    const status = find("[data-camera-status]");
    const slots = Array.from(root.querySelectorAll("[data-slot]")).map((element) => ({
      pose: element.dataset.slot,
      element: element,
      input: element.querySelector('input[type="file"]'),
      preview: element.querySelector("[data-preview]"),
      retake: element.querySelector("[data-retake]"),
      errors: element.querySelector("[data-slot-errors]"),
      url: null,
    }));
    const front = slots.find((slot) => slot.pose === "front");
    let stream = null;
    let current = null; // the slot the next photo goes into

    function say(message) {
      status.textContent = message;
    }

    function release() {
      if (stream) {
        stream.getTracks().forEach((track) => track.stop());
        stream = null;
      }
      video.srcObject = null;
      video.hidden = true;
      prompt.hidden = true;
      captureButton.hidden = true;
      stopButton.hidden = true;
      startButton.hidden = false;
      placeholder.hidden = false;
    }

    function hasFile(slot) {
      return Boolean(slot.input.files && slot.input.files[0]);
    }

    function guide(slot) {
      current = slot;
      promptArrow.textContent = GUIDE[slot.pose].arrow;
      promptText.textContent = GUIDE[slot.pose].text;
      prompt.dataset.pose = slot.pose;
      prompt.hidden = false;
    }

    function clearSlot(slot) {
      slot.input.value = "";
      slot.preview.hidden = true;
      slot.retake.hidden = true;
    }

    function showSlot(slot, file) {
      if (slot.url) URL.revokeObjectURL(slot.url);
      slot.url = URL.createObjectURL(file);
      slot.preview.src = slot.url;
      slot.preview.alt = GUIDE[slot.pose].text;
      slot.preview.hidden = false;
      slot.retake.hidden = false;
      slot.errors.replaceChildren();
      slot.element.classList.remove("field-invalid");
    }

    function errorMessage(error) {
      if (!window.isSecureContext) return "The camera needs HTTPS (or localhost). Choose files instead.";
      if (error && (error.name === "NotAllowedError" || error.name === "SecurityError")) {
        return "Camera permission was denied. Allow it in the browser's site settings, or choose files.";
      }
      if (error && error.name === "NotFoundError") return "No camera was found. Choose files instead.";
      if (error && error.name === "NotReadableError") return "The camera is in use by another application.";
      return "The camera could not be started. Choose files instead.";
    }

    async function start(slot) {
      if (!stream) {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          say(errorMessage(null));
          return;
        }
        startButton.disabled = true;
        say("Starting camera…");
        try {
          stream = await navigator.mediaDevices.getUserMedia({
            audio: false,
            video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "user" },
          });
        } catch (error) {
          say(errorMessage(error));
          return;
        } finally {
          startButton.disabled = false;
        }
        video.srcObject = stream;
        video.hidden = false;
        placeholder.hidden = true;
        try { await video.play(); } catch (error) { /* ignore */ }
        startButton.hidden = true;
        captureButton.hidden = false;
        stopButton.hidden = false;
      }
      guide(slot || slots.find((item) => !hasFile(item)) || front);
      say(GUIDE[current.pose].text + ", then press Take photo.");
    }

    function grab() {
      const width = video.videoWidth;
      const height = video.videoHeight;
      if (!width || !height) return Promise.resolve(null);
      const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
      canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
      return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
    }

    // Why the photo must be taken again, or "" when it is fine or could not be checked now.
    async function problemWith(slot, file) {
      const form = new FormData();
      form.append("pose", slot.pose);
      form.append("photo", file);
      if (slot !== front && hasFile(front)) form.append("front", front.input.files[0]);
      try {
        const response = await fetch(root.dataset.checkUrl, {
          method: "POST",
          body: form,
          credentials: "same-origin",
          headers: { "X-CSRFToken": root.dataset.csrfToken, "Accept": "application/json" },
        });
        const data = await response.json();
        return response.status === 503 || data.status === "ok" ? "" : data.message || "";
      } catch (error) {
        return ""; // the form submission checks it again
      }
    }

    async function capture() {
      const slot = current;
      captureButton.disabled = true;
      say("Checking the photo…");
      try {
        const blob = await grab();
        if (!blob) {
          say("The camera is not ready yet. Try again.");
          return;
        }
        const file = new File([blob], slot.pose + ".jpg", { type: "image/jpeg" });
        const problem = await problemWith(slot, file);
        if (!stream) return; // stopped while checking
        if (problem) {
          say(problem);
          return;
        }
        const transfer = new DataTransfer();
        transfer.items.add(file);
        slot.input.files = transfer.files;
        showSlot(slot, file);
        if (slot === front) slots.filter((item) => item !== front).forEach(clearSlot);
        const next = slots.find((item) => !hasFile(item));
        if (next) {
          guide(next);
          say("Good. " + GUIDE[next.pose].text + ", then press Take photo.");
        } else {
          release();
          startButton.hidden = true;
          say("All four photos are ready. Submit the form, or retake any of them.");
        }
      } finally {
        captureButton.disabled = false;
      }
    }

    startButton.addEventListener("click", () => start(null));
    captureButton.addEventListener("click", capture);
    stopButton.addEventListener("click", () => {
      release();
      say("The camera is off.");
    });
    slots.forEach((slot) => {
      slot.retake.addEventListener("click", () => start(slot));
      slot.input.addEventListener("change", () => {
        if (hasFile(slot)) showSlot(slot, slot.input.files[0]);
      });
    });
    const form = root.closest("form");
    if (form) form.addEventListener("submit", release);
    window.addEventListener("pagehide", release);
  });
})();
