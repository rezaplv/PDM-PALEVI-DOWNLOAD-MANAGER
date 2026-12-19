// Service worker ekstensi PDM (Manifest V3) bergaya IDM:
// 1. Auto-capture unduhan browser secara default + meneruskan Cookie & User-Agent.
// 2. Menyadap stream video/audio (HLS .m3u8, DASH .mpd, MP4/WebM) per tab.
// 3. Melayani tombol mengambang "Unduh Video" (content.js) & menu klik-kanan.

const HOST_NAME = "com.turbodl.host";

const DEFAULT_SETTINGS = {
  interceptDownloads: true,
  floatingVideoButton: true,
  minSizeBytes: 256 * 1024, // 256 KB
};

const KNOWN_FILE_EXT_RE =
  /\.(zip|rar|7z|tar|gz|bz2|xz|zst|iso|cab|exe|msi|apk|dmg|deb|rpm|appx|mp4|mkv|avi|mov|wmv|flv|webm|m4v|mp3|wav|flac|aac|ogg|m4a|opus|pdf|doc|docx|xls|xlsx|ppt|pptx|epub)(\?|#|$)/i;

const STREAM_MANIFEST_RE = /\.(m3u8|mpd)(\?|#|$)/i;
const DIRECT_MEDIA_EXT_RE = /\.(mp4|mkv|webm|flv|mov|m4v|mp3|m4a|flac|ogg|opus)(\?|#|$)/i;
const FRAGMENT_SKIP_RE =
  /(\.(ts|m4s|m4f|cmfv|cmfa|aac|vtt|srt)(\?|#|$)|[/_-](seg|frag|chunk)[-_]?\d+|[?&](bytestart|range)=)/i;

// Map<tabId, Array<{url, kind, mime, size, filename, timestamp}>>
const tabStreams = new Map();

function sendToHost(payload) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendNativeMessage(HOST_NAME, payload, (response) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
          return;
        }
        resolve(response || { ok: false, error: "Tidak ada balasan dari host" });
      });
    } catch (err) {
      resolve({ ok: false, error: String(err) });
    }
  });
}

function getSettings() {
  return new Promise((resolve) => {
    chrome.storage.local.get(DEFAULT_SETTINGS, (items) => {
      resolve(Object.assign({}, DEFAULT_SETTINGS, items || {}));
    });
  });
}

function getCookieHeader(url) {
  return new Promise((resolve) => {
    if (!chrome.cookies || !/^https?:\/\//i.test(url)) {
      resolve("");
      return;
    }
    try {
      chrome.cookies.getAll({ url }, (cookies) => {
        if (chrome.runtime.lastError || !Array.isArray(cookies) || !cookies.length) {
          resolve("");
          return;
        }
        const joined = cookies.map((c) => `${c.name}=${c.value}`).join("; ");
        resolve(joined);
      });
    } catch (_) {
      resolve("");
    }
  });
}

async function buildAuthHeaders(url) {
  const headers = {};
  if (typeof navigator !== "undefined" && navigator.userAgent) {
    headers["User-Agent"] = navigator.userAgent;
  }
  const cookie = await getCookieHeader(url);
  if (cookie) {
    headers["Cookie"] = cookie;
  }
  return headers;
}

async function dispatchDownload({
  url,
  referer = "",
  filename = "",
  media = false,
  audio = false,
}) {
  if (!url || !/^https?:\/\//i.test(url)) {
    return { ok: false, error: "URL tidak valid" };
  }
  const headers = await buildAuthHeaders(url);
  // Bila URL stream/unduhan berbeda subdomain dengan halaman referer (mis. CDN),
  // sertakan cookie referer hanya bila domain target tidak punya cookie sendiri.
  if (!headers["Cookie"] && referer && /^https?:\/\//i.test(referer)) {
    try {
      const uHost = new URL(url).hostname.split(".").slice(-2).join(".");
      const rHost = new URL(referer).hostname.split(".").slice(-2).join(".");
      if (uHost && uHost === rHost) {
        const refCookie = await getCookieHeader(referer);
        if (refCookie) {
          headers["Cookie"] = refCookie;
        }
      }
    } catch (_) {
      // Abaikan URL tidak valid.
    }
  }
  const cleanName = (filename || "").split(/[\\/]/).pop() || "";
  return sendToHost({
    action: "add",
    url,
    referer,
    filename: cleanName,
    media: Boolean(media),
    audio: Boolean(audio),
    headers,
  });
}

// ---- Menu Klik-Kanan Browser ---------------------------------------------

function registerContextMenus() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "turbodl-download-link",
      title: "Unduh dengan PDM",
      contexts: ["link", "image", "audio", "video"],
    });
    chrome.contextMenus.create({
      id: "turbodl-download-video",
      title: "Unduh Video dengan PDM (yt-dlp)",
      contexts: ["page", "link", "video"],
    });
    chrome.contextMenus.create({
      id: "turbodl-download-audio",
      title: "Unduh Audio saja dengan PDM",
      contexts: ["page", "link", "video", "audio"],
    });
  });
}

chrome.runtime.onInstalled.addListener(() => {
  registerContextMenus();
});

chrome.runtime.onStartup.addListener(() => {
  registerContextMenus();
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const pageUrl = (tab && tab.url) || info.pageUrl || "";
  const targetUrl = info.linkUrl || info.srcUrl || pageUrl;
  if (!targetUrl || !/^https?:\/\//i.test(targetUrl)) {
    return;
  }
  await dispatchDownload({
    url: targetUrl,
    referer: pageUrl,
    media: info.menuItemId === "turbodl-download-video",
    audio: info.menuItemId === "turbodl-download-audio",
  });
});

// ---- Intersepsi Unduhan Otomatis (Seperti IDM) ---------------------------

const recentIntercepts = new Map();

chrome.downloads.onCreated.addListener(async (item) => {
  if (item.byExtensionId === chrome.runtime.id) {
    return;
  }
  // Jangan tangkap riwayat unduhan lama/selesai yang dipulihkan saat startup browser.
  if (item.state && item.state !== "in_progress") {
    return;
  }
  const settings = await getSettings();
  if (!settings.interceptDownloads) {
    return;
  }
  const url = item.finalUrl || item.url || "";
  if (!/^https?:\/\//i.test(url)) {
    return;
  }
  // Jangan ambil alih fitur "Save Page As" (Ctrl+S) milik browser.
  const mime = (item.mime || "").toLowerCase();
  if (mime === "text/html" || mime === "application/xhtml+xml") {
    return;
  }
  const hasKnownExt =
    KNOWN_FILE_EXT_RE.test(url) || KNOWN_FILE_EXT_RE.test(item.filename || "");
  const sizeKnown = typeof item.fileSize === "number" && item.fileSize > 0;
  if (!hasKnownExt && (!sizeKnown || item.fileSize < settings.minSizeBytes)) {
    return;
  }
  if (sizeKnown && item.fileSize < settings.minSizeBytes && !hasKnownExt) {
    return;
  }

  // Deduplikasi URL yang sama dalam 2.5 detik agar tidak memicu jendela ganda.
  const now = Date.now();
  const prevTs = recentIntercepts.get(url) || 0;
  if (now - prevTs < 2500) {
    return;
  }
  recentIntercepts.set(url, now);
  if (recentIntercepts.size > 30) {
    for (const [k, ts] of recentIntercepts.entries()) {
      if (now - ts > 10000) recentIntercepts.delete(k);
    }
  }

  const reply = await dispatchDownload({
    url,
    referer: item.referrer || "",
    filename: item.filename || "",
    media: false,
    audio: false,
  });

  if (reply && reply.ok) {
    try {
      chrome.downloads.cancel(item.id, () => {
        chrome.downloads.erase({ id: item.id });
      });
    } catch (_) {
      // Abaikan bila unduhan sudah selesai/dibatalkan.
    }
  }
});

// ---- Penyadap Stream Video/Audio (HLS / DASH / MP4) ----------------------

function updateBadge(tabId) {
  if (tabId < 0) return;
  const list = tabStreams.get(tabId) || [];
  const text = list.length ? String(list.length) : "";
  try {
    chrome.action.setBadgeText({ tabId, text });
    if (list.length) {
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#2563eb" });
    }
  } catch (_) {
    // Tab mungkin sudah ditutup.
  }
}

function guessStreamLabel(url, mime) {
  try {
    const pathname = new URL(url).pathname;
    const raw = decodeURIComponent(pathname.split("/").pop() || "");
    if (raw && raw.length <= 64) {
      return raw;
    }
  } catch (_) {
    // Abaikan
  }
  return mime || "stream";
}

function recordStream(tabId, entry) {
  if (tabId < 0) return;
  const list = tabStreams.get(tabId) || [];
  if (list.some((x) => x.url === entry.url)) {
    return;
  }
  list.unshift(entry);
  if (list.length > 8) {
    list.length = 8;
  }
  tabStreams.set(tabId, list);
  updateBadge(tabId);
}

if (chrome.webRequest && chrome.webRequest.onHeadersReceived) {
  chrome.webRequest.onHeadersReceived.addListener(
    (details) => {
      if (details.tabId < 0 || details.statusCode >= 400) {
        return;
      }
      const url = details.url || "";
      if (!/^https?:\/\//i.test(url) || FRAGMENT_SKIP_RE.test(url)) {
        return;
      }

      let mime = "";
      let size = 0;
      let hasContentRange = false;
      for (const h of details.responseHeaders || []) {
        const name = (h.name || "").toLowerCase();
        if (name === "content-type") {
          mime = (h.value || "").split(";")[0].trim().toLowerCase();
        } else if (name === "content-length") {
          size = parseInt(h.value || "0", 10) || 0;
        } else if (name === "content-range") {
          hasContentRange = true;
          const m = /\/(\d+)$/.exec(h.value || "");
          if (m) {
            size = parseInt(m[1], 10) || size;
          }
        }
      }

      const isManifest =
        STREAM_MANIFEST_RE.test(url) ||
        mime === "application/vnd.apple.mpegurl" ||
        mime === "application/x-mpegurl" ||
        mime === "audio/mpegurl" ||
        mime === "application/dash+xml";

      const isDirectMedia =
        mime.startsWith("video/") ||
        mime.startsWith("audio/") ||
        DIRECT_MEDIA_EXT_RE.test(url);

      if (!isManifest && !isDirectMedia) {
        return;
      }
      // Abaikan klip iklan/suara notifikasi sangat kecil (< 350 KB) pada media langsung.
      if (!isManifest && size > 0 && size < 350 * 1024 && !hasContentRange) {
        return;
      }

      recordStream(details.tabId, {
        url,
        kind: isManifest ? "stream" : "direct",
        mime,
        size,
        filename: guessStreamLabel(url, mime),
        timestamp: Date.now(),
      });
    },
    {
      urls: ["<all_urls>"],
      types: ["media", "xmlhttprequest", "other"],
    },
    ["responseHeaders"]
  );
}

chrome.tabs.onRemoved.addListener((tabId) => {
  tabStreams.delete(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading" && changeInfo.url) {
    tabStreams.delete(tabId);
    updateBadge(tabId);
  }
});

// ---- Komunikasi dengan popup.js & content.js -----------------------------

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) {
    return false;
  }
  if (message.type === "host-request") {
    sendToHost(message.payload).then(sendResponse);
    return true;
  }
  if (message.type === "dispatch-download") {
    dispatchDownload(message.payload || {}).then(sendResponse);
    return true;
  }
  if (message.type === "get-tab-streams") {
    const tabId =
      typeof message.tabId === "number"
        ? message.tabId
        : sender && sender.tab
        ? sender.tab.id
        : -1;
    sendResponse({ streams: tabStreams.get(tabId) || [] });
    return false;
  }
  if (message.type === "get-settings") {
    getSettings().then(sendResponse);
    return true;
  }
  if (message.type === "set-settings") {
    chrome.storage.local.set(message.settings || {}, () => {
      getSettings().then(sendResponse);
    });
    return true;
  }
  return false;
});
