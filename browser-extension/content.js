// Tombol mengambang "Unduh Video (PDM)" di atas pemutar <video> seperti IDM.
// Memakai Shadow DOM tertutup agar tidak mengganggu tampilan halaman web.

(() => {
  if (window.__turbodlContentInjected) {
    return;
  }
  window.__turbodlContentInjected = true;

  const YTDLP_HOST_RE =
    /(^|\.)(youtube\.com|youtu\.be|tiktok\.com|instagram\.com|facebook\.com|fb\.watch|twitter\.com|x\.com|vimeo\.com|twitch\.tv|dailymotion\.com|bilibili\.com|reddit\.com|soundcloud\.com|streamable\.com)$/i;

  let enabled = true;
  let dismissedForPage = false;
  let activeVideo = null;
  let hideTimer = null;
  let rootHost = null;
  let pill = null;
  let statusText = null;

  chrome.runtime.sendMessage({ type: "get-settings" }, (settings) => {
    if (settings && typeof settings.floatingVideoButton === "boolean") {
      enabled = settings.floatingVideoButton;
      if (!enabled) {
        hidePill();
      }
    }
  });

  chrome.storage.onChanged.addListener((changes) => {
    if (changes.floatingVideoButton) {
      enabled = Boolean(changes.floatingVideoButton.newValue);
      if (!enabled) {
        hidePill();
      }
    }
  });

  function ensureUi() {
    if (rootHost) {
      return;
    }
    rootHost = document.createElement("div");
    rootHost.id = "turbodl-video-overlay-host";
    rootHost.style.cssText =
      "all:initial;position:fixed;z-index:2147483646;top:0;left:0;width:0;height:0;pointer-events:none;";
    const shadow = rootHost.attachShadow({ mode: "closed" });

    const style = document.createElement("style");
    style.textContent = `
      .pill {
        position: fixed;
        display: none;
        align-items: center;
        gap: 5px;
        padding: 5px 8px;
        border-radius: 8px;
        background: rgba(15, 23, 42, 0.90);
        border: 1px solid rgba(148, 163, 184, 0.35);
        box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
        backdrop-filter: blur(6px);
        font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
        font-size: 12px;
        color: #f8fafc;
        pointer-events: auto;
        user-select: none;
      }
      .pill.visible {
        display: inline-flex;
      }
      button {
        all: unset;
        cursor: pointer;
        padding: 4px 8px;
        border-radius: 5px;
        font-weight: 600;
        font-size: 11.5px;
        line-height: 1.2;
        transition: background 0.15s ease;
      }
      .btn-dl {
        background: #2563eb;
        color: #ffffff;
      }
      .btn-dl:hover {
        background: #1d4ed8;
      }
      .btn-aud {
        background: rgba(255, 255, 255, 0.12);
        color: #e2e8f0;
      }
      .btn-aud:hover {
        background: rgba(255, 255, 255, 0.22);
      }
      .btn-close {
        padding: 2px 6px;
        color: #94a3b8;
        font-size: 13px;
      }
      .btn-close:hover {
        color: #ffffff;
      }
      .msg {
        font-size: 11px;
        color: #86efac;
        padding: 0 4px;
        display: none;
      }
      .msg.err {
        color: #fca5a5;
      }
    `;

    pill = document.createElement("div");
    pill.className = "pill";

    const btnVideo = document.createElement("button");
    btnVideo.className = "btn-dl";
    btnVideo.textContent = "⬇ Unduh Video";
    btnVideo.title = "Unduh video ini dengan PDM";

    const btnAudio = document.createElement("button");
    btnAudio.className = "btn-aud";
    btnAudio.textContent = "Audio";
    btnAudio.title = "Unduh audio saja (MP3/M4A)";

    statusText = document.createElement("span");
    statusText.className = "msg";

    const btnClose = document.createElement("button");
    btnClose.className = "btn-close";
    btnClose.textContent = "×";
    btnClose.title = "Sembunyikan di halaman ini";

    btnVideo.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      triggerVideoDownload(false);
    });

    btnAudio.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      triggerVideoDownload(true);
    });

    btnClose.addEventListener("click", (e) => {
      e.stopPropagation();
      e.preventDefault();
      dismissedForPage = true;
      hidePill();
    });

    pill.addEventListener("mouseenter", () => {
      if (hideTimer) {
        clearTimeout(hideTimer);
        hideTimer = null;
      }
    });
    pill.addEventListener("mouseleave", () => {
      scheduleHide(2200);
    });

    pill.append(btnVideo, btnAudio, statusText, btnClose);
    shadow.append(style, pill);
    (document.documentElement || document.body).appendChild(rootHost);
  }

  function showToast(text, isError = false) {
    if (!statusText) return;
    statusText.textContent = text;
    statusText.className = isError ? "msg err" : "msg";
    statusText.style.display = "inline";
    setTimeout(() => {
      if (statusText) {
        statusText.style.display = "none";
      }
    }, 3000);
  }

  function positionPillFor(video) {
    if (!pill || !video) return false;
    if (document.fullscreenElement) return false;
    const rect = video.getBoundingClientRect();
    if (rect.width < 180 || rect.height < 110) {
      return false;
    }
    if (rect.bottom < 40 || rect.top > window.innerHeight - 40) {
      return false;
    }
    const top = Math.max(8, rect.top + 8);
    const rightSpace = Math.max(8, window.innerWidth - rect.right + 8);
    pill.style.top = `${Math.round(top)}px`;
    pill.style.right = `${Math.round(rightSpace)}px`;
    return true;
  }

  function showForVideo(video) {
    if (!enabled || dismissedForPage) return;
    ensureUi();
    activeVideo = video;
    if (!positionPillFor(video)) {
      hidePill();
      return;
    }
    pill.classList.add("visible");
    scheduleHide(3800);
  }

  function hidePill() {
    if (pill) {
      pill.classList.remove("visible");
    }
  }

  function scheduleHide(ms) {
    if (hideTimer) {
      clearTimeout(hideTimer);
    }
    hideTimer = setTimeout(hidePill, ms);
  }

  async function resolveBestTarget(video, audioOnly) {
    const pageUrl = window.location.href;
    const host = window.location.hostname || "";
    const directSrc =
      (video && (video.currentSrc || video.src)) ||
      (video && video.querySelector("source") && video.querySelector("source").src) ||
      "";

    // Situs yang didukung penuh yt-dlp (YouTube, TikTok, Instagram, dll.):
    // gunakan URL halaman agar mendapat judul asli & kualitas terbaik.
    if (YTDLP_HOST_RE.test(host)) {
      return { url: pageUrl, referer: pageUrl, media: true, audio: audioOnly };
    }

    // Sumber video langsung (mis. https://cdn.../video.mp4, bukan blob:):
    // bila bukan audio-only, pakai pengunduh multi-koneksi HTTP Range PDM!
    if (/^https?:\/\//i.test(directSrc)) {
      const isStream = /\.(m3u8|mpd)(\?|#|$)/i.test(directSrc);
      return {
        url: directSrc,
        referer: pageUrl,
        media: isStream || audioOnly,
        audio: audioOnly,
      };
    }

    // Jika memakai blob: (MSE/HLS/DASH), tanyakan stream yang disadap background.js.
    const sniffed = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "get-tab-streams" }, (res) => {
        resolve((res && res.streams) || []);
      });
    });

    if (sniffed.length > 0) {
      const best = sniffed[0];
      return {
        url: best.url,
        referer: pageUrl,
        media: best.kind === "stream" || audioOnly,
        audio: audioOnly,
      };
    }

    // Fallback terakhir: biarkan yt-dlp mencoba mengekstrak URL halaman.
    return { url: pageUrl, referer: pageUrl, media: true, audio: audioOnly };
  }

  async function triggerVideoDownload(audioOnly) {
    const target = await resolveBestTarget(activeVideo, audioOnly);
    chrome.runtime.sendMessage(
      { type: "dispatch-download", payload: target },
      (res) => {
        if (res && res.ok) {
          showToast("✓ Dikirim ke PDM");
        } else {
          showToast(
            (res && res.error) || "Buka PDM sekali untuk mengaktifkan host",
            true
          );
        }
      }
    );
  }

  document.addEventListener(
    "mouseover",
    (e) => {
      const t = e.target;
      if (t && t.tagName === "VIDEO") {
        showForVideo(t);
        return;
      }
      // Beberapa pemutar (YouTube, custom player) menaruh div transparan di atas <video>.
      if (!enabled || dismissedForPage) return;
      const videos = document.getElementsByTagName("video");
      for (let i = 0; i < videos.length; i++) {
        const v = videos[i];
        const r = v.getBoundingClientRect();
        if (
          r.width >= 180 &&
          r.height >= 110 &&
          e.clientX >= r.left &&
          e.clientX <= r.right &&
          e.clientY >= r.top &&
          e.clientY <= r.bottom
        ) {
          showForVideo(v);
          break;
        }
      }
    },
    { passive: true }
  );

  document.addEventListener(
    "play",
    (e) => {
      if (e.target && e.target.tagName === "VIDEO") {
        showForVideo(e.target);
      }
    },
    true
  );

  window.addEventListener(
    "scroll",
    () => {
      if (activeVideo && pill && pill.classList.contains("visible")) {
        if (!positionPillFor(activeVideo)) {
          hidePill();
        }
      }
    },
    { passive: true }
  );
})();
