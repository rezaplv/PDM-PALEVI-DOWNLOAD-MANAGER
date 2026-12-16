const badge = document.getElementById("status-badge");
const currentUrlEl = document.getElementById("current-url");
const btnVideo = document.getElementById("btn-video");
const btnAudio = document.getElementById("btn-audio");
const btnOpen = document.getElementById("btn-open");
const chkIntercept = document.getElementById("chk-intercept");
const chkFloating = document.getElementById("chk-floating");
const streamsCard = document.getElementById("streams-card");
const streamsList = document.getElementById("streams-list");
const feedback = document.getElementById("feedback");

let activeUrl = "";

function setFeedback(text, isError = false) {
  feedback.textContent = text || "";
  feedback.style.color = isError ? "#b91c1c" : "#166534";
}

function formatSize(bytes) {
  if (!bytes || bytes <= 0) return "";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
}

function hostRequest(payload) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ type: "host-request", payload }, (res) => {
      resolve(res || { ok: false, error: "Gagal menghubungi background" });
    });
  });
}

function dispatchDownload(payload) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ type: "dispatch-download", payload }, (res) => {
      resolve(res || { ok: false, error: "Gagal menghubungi background" });
    });
  });
}

function renderStreams(streams) {
  if (!Array.isArray(streams) || !streams.length) {
    streamsCard.style.display = "none";
    return;
  }
  streamsCard.style.display = "block";
  streamsList.textContent = "";
  for (const s of streams) {
    const row = document.createElement("div");
    row.className = "stream-item";

    const meta = document.createElement("div");
    meta.className = "stream-meta";

    const name = document.createElement("div");
    name.className = "stream-name";
    name.textContent = s.filename || "media";
    name.title = s.url;

    const sub = document.createElement("div");
    sub.className = "stream-sub";
    const parts = [s.kind === "stream" ? "HLS/DASH" : s.mime || "Media"];
    const sz = formatSize(s.size);
    if (sz) parts.push(sz);
    sub.textContent = parts.join(" · ");

    meta.append(name, sub);

    const btn = document.createElement("button");
    btn.className = "btn btn-primary btn-small";
    btn.textContent = "Unduh";
    btn.addEventListener("click", async () => {
      const res = await dispatchDownload({
        url: s.url,
        referer: activeUrl,
        media: s.kind === "stream",
        audio: false,
      });
      if (res.ok) {
        setFeedback("Media dikirim ke PDM.");
      } else {
        setFeedback(res.error || "Gagal mengirim ke PDM.", true);
      }
    });

    row.append(meta, btn);
    streamsList.appendChild(row);
  }
}

async function init() {
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
    const tab = tabs && tabs[0];
    activeUrl = (tab && tab.url) || "";
    const valid = /^https?:\/\//i.test(activeUrl);
    currentUrlEl.textContent = valid ? activeUrl : "(Bukan halaman http/https)";
    btnVideo.disabled = !valid;
    btnAudio.disabled = !valid;

    if (tab && typeof tab.id === "number") {
      chrome.runtime.sendMessage(
        { type: "get-tab-streams", tabId: tab.id },
        (res) => renderStreams(res && res.streams)
      );
    }
  });

  chrome.runtime.sendMessage({ type: "get-settings" }, (settings) => {
    if (settings) {
      chkIntercept.checked = Boolean(settings.interceptDownloads);
      chkFloating.checked = Boolean(settings.floatingVideoButton);
    }
  });

  const ping = await hostRequest({ action: "ping" });
  if (ping && ping.ok) {
    if (ping.running) {
      badge.textContent = "Aktif & Terhubung";
      badge.className = "badge badge-ok";
    } else {
      badge.textContent = "Siap (Auto-start)";
      badge.className = "badge badge-ok";
    }
  } else {
    badge.textContent = "Buka PDM sekali";
    badge.className = "badge badge-err";
    setFeedback(
      "Jalankan \"Palevi Download Manager.bat\" sekali agar Native Host otomatis terdaftar.",
      true
    );
  }
}

btnVideo.addEventListener("click", async () => {
  if (!activeUrl) return;
  const res = await dispatchDownload({
    url: activeUrl,
    referer: activeUrl,
    media: true,
    audio: false,
  });
  if (res.ok) {
    setFeedback("Video dikirim ke PDM.");
  } else {
    setFeedback(res.error || "Gagal mengirim ke PDM.", true);
  }
});

btnAudio.addEventListener("click", async () => {
  if (!activeUrl) return;
  const res = await dispatchDownload({
    url: activeUrl,
    referer: activeUrl,
    media: true,
    audio: true,
  });
  if (res.ok) {
    setFeedback("Permintaan audio dikirim ke PDM.");
  } else {
    setFeedback(res.error || "Gagal mengirim ke PDM.", true);
  }
});

btnOpen.addEventListener("click", async () => {
  const res = await hostRequest({ action: "focus" });
  if (res.ok) {
    setFeedback("Membuka PDM...");
  } else {
    setFeedback(res.error || "Gagal membuka PDM.", true);
  }
});

chkIntercept.addEventListener("change", () => {
  chrome.runtime.sendMessage({
    type: "set-settings",
    settings: { interceptDownloads: chkIntercept.checked },
  });
});

chkFloating.addEventListener("change", () => {
  chrome.runtime.sendMessage({
    type: "set-settings",
    settings: { floatingVideoButton: chkFloating.checked },
  });
});

init();
