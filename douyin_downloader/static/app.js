const URL_REGEX = /https?:\/\/(?:[a-zA-Z0-9-]+\.)*(?:douyin\.com|iesdouyin\.com)\/[^\s"'<>，。！？、）】\]]+/gi;

const state = {
  parsedItems: [], // [{ok, source_url, media?, error?}]
  activeJobs: new Map(), // job_id -> job
  pollTimer: null,
  canOpenFolder: false,
  inDocker: false,
};

const els = {
  downloadDirText: document.getElementById("downloadDirText"),
  openFolderBtn: document.getElementById("openFolderBtn"),
  linkInput: document.getElementById("linkInput"),
  detectedCount: document.getElementById("detectedCount"),
  pasteBtn: document.getElementById("pasteBtn"),
  clearInputBtn: document.getElementById("clearInputBtn"),
  parseBtn: document.getElementById("parseBtn"),
  saveServerBtn: document.getElementById("saveServerBtn"),
  directLocalBtn: document.getElementById("directLocalBtn"),
  alertBox: document.getElementById("alertBox"),
  parsedSection: document.getElementById("parsedSection"),
  parsedSummary: document.getElementById("parsedSummary"),
  parsedList: document.getElementById("parsedList"),
  localDownloadAllBtn: document.getElementById("localDownloadAllBtn"),
  serverDownloadAllBtn: document.getElementById("serverDownloadAllBtn"),
  clearParsedBtn: document.getElementById("clearParsedBtn"),
  jobsSection: document.getElementById("jobsSection"),
  jobsSummary: document.getElementById("jobsSummary"),
  jobsList: document.getElementById("jobsList"),
  historySummary: document.getElementById("historySummary"),
  historyEmpty: document.getElementById("historyEmpty"),
  historyList: document.getElementById("historyList"),
  refreshHistoryBtn: document.getElementById("refreshHistoryBtn"),
  previewModal: document.getElementById("previewModal"),
  modalBackdrop: document.getElementById("modalBackdrop"),
  closeModalBtn: document.getElementById("closeModalBtn"),
  modalTitle: document.getElementById("modalTitle"),
  previewVideo: document.getElementById("previewVideo"),
};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "未知大小";
  const units = ["B", "KB", "MB", "GB"];
  let val = bytes;
  for (const unit of units) {
    if (val < 1024 || unit === "GB") {
      return unit === "B" ? `${Math.round(val)} B` : `${val.toFixed(2)} ${unit}`;
    }
    val /= 1024;
  }
  return `${val.toFixed(2)} GB`;
}

function formatDuration(sec) {
  if (!sec || sec <= 0) return "";
  const total = Math.round(sec);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m > 0 ? `${m}分${String(s).padStart(2, "0")}秒` : `${s}秒`;
}

function proxyCover(url) {
  if (!url) return "";
  return `/api/proxy-image?url=${encodeURIComponent(url)}`;
}

function showAlert(msg, type = "error") {
  if (!msg) {
    els.alertBox.className = "alert hidden";
    els.alertBox.textContent = "";
    return;
  }
  els.alertBox.className = `alert alert-${type}`;
  els.alertBox.textContent = msg;
}

function triggerBrowserDownload(url, filename = "") {
  const link = document.createElement("a");
  link.href = url;
  if (filename) {
    link.download = filename;
  }
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  setTimeout(() => link.remove(), 1000);
}

function updateDetectedBadge() {
  const text = els.linkInput.value || "";
  const matches = text.match(URL_REGEX) || [];
  const unique = new Set(matches.map((m) => m.replace(/[.,;:!?)\]\}，。；：！？）】》]+$/, "")));
  if (unique.size > 0) {
    els.detectedCount.textContent = `已识别 ${unique.size} 个抖音链接`;
    els.detectedCount.className = "badge badge-accent";
  } else if (/^\s*\d{15,25}\s*$/m.test(text)) {
    els.detectedCount.textContent = "已识别作品 ID";
    els.detectedCount.className = "badge badge-accent";
  } else {
    els.detectedCount.textContent = "尚未检测到链接";
    els.detectedCount.className = "badge badge-neutral";
  }
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `请求失败 (${resp.status})`);
  }
  return data;
}

async function loadConfig() {
  try {
    const cfg = await apiFetch("/api/config");
    state.inDocker = Boolean(cfg.in_docker);
    state.canOpenFolder = Boolean(cfg.can_open_folder);
    els.downloadDirText.textContent = cfg.download_dir || "downloads";
    els.downloadDirText.title = cfg.download_dir || "downloads";
    els.openFolderBtn.classList.toggle("hidden", !state.canOpenFolder);
  } catch (_) {}
}

async function openFolder(relativePath = "") {
  try {
    await apiFetch("/api/open-folder", {
      method: "POST",
      body: JSON.stringify({ relative_path: relativePath }),
    });
  } catch (err) {
    showAlert(err.message);
  }
}

function setLoading(isLoading, activeAction = "") {
  els.parseBtn.disabled = isLoading;
  els.saveServerBtn.disabled = isLoading;
  els.directLocalBtn.disabled = isLoading;
  els.parseBtn.textContent = isLoading && activeAction === "parse" ? "解析中..." : "解析预览";
  els.saveServerBtn.textContent = isLoading && activeAction === "server" ? "处理中..." : "存到服务器";
  els.directLocalBtn.textContent = isLoading && activeAction === "local" ? "准备下载..." : "下载到本地";
}

function renderParsed() {
  if (!state.parsedItems.length) {
    els.parsedSection.classList.add("hidden");
    return;
  }

  els.parsedSection.classList.remove("hidden");
  const okItems = state.parsedItems.filter((x) => x.ok);
  els.parsedSummary.textContent = `共 ${state.parsedItems.length} 条，成功 ${okItems.length} 条`;
  els.localDownloadAllBtn.disabled = okItems.length === 0;
  els.serverDownloadAllBtn.disabled = okItems.length === 0;

  els.parsedList.innerHTML = state.parsedItems
    .map((item, idx) => {
      if (!item.ok) {
        return `
          <div class="media-card error-card">
            <div class="media-body">
              <div class="media-tags"><span class="badge badge-danger">解析失败</span></div>
              <p class="media-title">${escapeHtml(item.source_url)}</p>
              <div class="media-meta">${escapeHtml(item.error)}</div>
            </div>
          </div>`;
      }
      const m = item.media;
      const isImages = m.media_type === "images";
      const thumbHtml = m.cover_url
        ? `<img src="${proxyCover(m.cover_url)}" alt="封面" loading="lazy" />`
        : `<span>无封面</span>`;
      const durText = !isImages && m.duration_sec ? `<span>时长 ${formatDuration(m.duration_sec)}</span>` : "";
      const sizeText = m.estimated_size ? `<span>约 ${formatBytes(m.estimated_size)}</span>` : "";
      return `
        <div class="media-card">
          <div class="thumb-wrap">${thumbHtml}</div>
          <div class="media-body">
            <div class="media-tags">
              <span class="badge badge-dark">${isImages ? "无水印图文" : "无水印视频"}</span>
              <span class="badge badge-accent">${escapeHtml(m.quality_label || "原画质")}</span>
            </div>
            <p class="media-title">${escapeHtml(m.title || "无标题作品")}</p>
            <div class="media-meta">
              <span>作者：${escapeHtml(m.author)}</span>
              ${durText}
              ${sizeText}
            </div>
          </div>
          <div class="media-actions">
            <button class="btn btn-primary btn-sm" data-local-idx="${idx}" type="button">
              ${isImages ? "打包下载本地" : "下载到本地"}
            </button>
            <button class="btn btn-secondary btn-sm" data-server-idx="${idx}" type="button">
              存到服务器
            </button>
          </div>
        </div>`;
    })
    .join("");
}

function renderJobs() {
  const jobs = Array.from(state.activeJobs.values()).sort((a, b) => b.created_at - a.created_at);
  if (!jobs.length) {
    els.jobsSection.classList.add("hidden");
    return;
  }

  els.jobsSection.classList.remove("hidden");
  const running = jobs.filter((j) => j.status === "queued" || j.status === "downloading" || j.status === "verifying").length;
  els.jobsSummary.textContent = running > 0 ? `正在保存到服务器 (${running} 个任务)...` : `共 ${jobs.length} 个任务`;

  els.jobsList.innerHTML = jobs
    .map((j) => {
      const statusBadge =
        j.status === "done"
          ? `<span class="badge badge-success">已存到服务器</span>`
          : j.status === "error"
          ? `<span class="badge badge-danger">失败</span>`
          : j.status === "verifying"
          ? `<span class="badge badge-accent">画质校验中</span>`
          : `<span class="badge badge-accent">下载中 ${j.percent.toFixed(0)}%</span>`;

      const speed = j.speed_bps > 0 ? `${formatBytes(j.speed_bps)}/s` : "";
      const progressText =
        j.status === "done"
          ? `已保存：${formatBytes(j.file_size)}`
          : j.status === "error"
          ? escapeHtml(j.error)
          : `${formatBytes(j.downloaded_bytes)} / ${formatBytes(j.total_bytes)}${j.total_items > 1 ? ` · 第 ${j.current_item}/${j.total_items} 项` : ""}`;

      let specBadge = "";
      if (j.inspection && j.inspection.width) {
        specBadge = `<span class="badge badge-neutral">实测 ${j.inspection.width}×${j.inspection.height} · ${escapeHtml(j.inspection.codec.toUpperCase())}</span>`;
      }

      const actionsHtml =
        j.status === "done" && j.relative_path
          ? `
            <a class="btn btn-primary btn-sm" href="/api/media/${encodeURI(j.relative_path)}?download=1">下载到本地</a>
            ${j.media_type === "video" ? `<button class="btn btn-secondary btn-sm" data-play-rel="${escapeHtml(j.relative_path)}" data-play-title="${escapeHtml(j.author + " - " + (j.title || j.aweme_id))}" type="button">预览播放</button>` : ""}
            ${state.canOpenFolder ? `<button class="btn btn-ghost btn-sm" data-open-rel="${escapeHtml(j.relative_path)}" type="button">打开位置</button>` : ""}
          `
          : "";

      return `
        <div class="media-card ${j.status === "error" ? "error-card" : ""}">
          <div class="thumb-wrap">
            ${j.cover_url ? `<img src="${proxyCover(j.cover_url)}" alt="封面" />` : `<span>${j.media_type === "images" ? "图文" : "视频"}</span>`}
          </div>
          <div class="media-body">
            <div class="media-tags">
              ${statusBadge}
              <span class="badge badge-neutral">${escapeHtml(j.quality_label || "原画")}</span>
              ${specBadge}
            </div>
            <p class="media-title">${escapeHtml(j.author)} · ${escapeHtml(j.title || j.aweme_id)}</p>
            <div class="progress-wrap">
              <div class="progress-track">
                <div class="progress-fill ${j.status === "done" ? "done" : ""}" style="width: ${j.status === "done" ? 100 : Math.max(j.percent, j.status === "downloading" ? 4 : 0)}%"></div>
              </div>
              <div class="progress-info">
                <span>${progressText}</span>
                <span>${speed}</span>
              </div>
            </div>
          </div>
          <div class="media-actions">${actionsHtml}</div>
        </div>`;
    })
    .join("");
}

async function pollJobs() {
  try {
    const data = await apiFetch("/api/jobs");
    let anyActive = false;
    let newlyFinished = false;
    for (const job of data.jobs || []) {
      const prev = state.activeJobs.get(job.job_id);
      if (prev && prev.status !== "done" && job.status === "done") {
        newlyFinished = true;
      }
      state.activeJobs.set(job.job_id, job);
      if (job.status === "queued" || job.status === "downloading" || job.status === "verifying") {
        anyActive = true;
      }
    }
    renderJobs();
    if (newlyFinished) {
      loadHistory();
    }
    if (!anyActive && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  } catch (_) {}
}

function ensurePolling() {
  if (!state.pollTimer) {
    state.pollTimer = setInterval(pollJobs, 500);
  }
}

async function startServerDownload(mediaList) {
  showAlert("");
  try {
    const data = await apiFetch("/api/download", {
      method: "POST",
      body: JSON.stringify({ items: mediaList }),
    });
    for (const job of data.jobs || []) {
      state.activeJobs.set(job.job_id, job);
    }
    renderJobs();
    ensurePolling();
  } catch (err) {
    showAlert(err.message);
  }
}

async function startLocalBrowserDownload(media) {
  showAlert("");
  try {
    const data = await apiFetch("/api/export/prepare", {
      method: "POST",
      body: JSON.stringify({ media }),
    });
    triggerBrowserDownload(data.download_url, data.filename);
    showAlert(`已触发浏览器下载：${data.filename}（请在浏览器下载栏或手机下载管理中查看）`, "success");
  } catch (err) {
    showAlert(err.message);
  }
}

async function startBatchLocalDownloads(mediaList) {
  if (!mediaList.length) return;
  if (mediaList.length === 1) {
    await startLocalBrowserDownload(mediaList[0]);
    return;
  }
  showAlert(`正在依次触发 ${mediaList.length} 个文件的浏览器下载，如浏览器拦截多文件下载请点击允许。`, "info");
  for (let i = 0; i < mediaList.length; i++) {
    try {
      const data = await apiFetch("/api/export/prepare", {
        method: "POST",
        body: JSON.stringify({ media: mediaList[i] }),
      });
      setTimeout(() => {
        triggerBrowserDownload(data.download_url, data.filename);
      }, i * 500);
    } catch (err) {
      showAlert(err.message);
    }
  }
}

async function handleAction(mode) {
  const text = els.linkInput.value.trim();
  if (!text) {
    showAlert("请先粘贴抖音分享文案或链接。");
    return;
  }
  showAlert("");
  setLoading(true, mode);
  try {
    const data = await apiFetch("/api/parse", {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    state.parsedItems = data.results || [];
    renderParsed();

    const okMedia = state.parsedItems.filter((x) => x.ok).map((x) => x.media);
    if (okMedia.length === 0) {
      showAlert("所有链接均解析失败，请检查下方具体原因。");
      return;
    }

    if (mode === "server") {
      await startServerDownload(okMedia);
    } else if (mode === "local") {
      await startBatchLocalDownloads(okMedia);
    }
  } catch (err) {
    showAlert(err.message);
  } finally {
    setLoading(false);
  }
}

async function loadHistory() {
  try {
    const data = await apiFetch("/api/history");
    const items = data.items || [];
    els.historySummary.textContent = items.length ? `共 ${items.length} 条记录（均可下载到本地设备）` : "已保存到内置 downloads 目录，随时可下载到本地设备";
    els.historyEmpty.classList.toggle("hidden", items.length > 0);

    els.historyList.innerHTML = items
      .map((item) => {
        const insp = item.inspection;
        const specText = insp && insp.width
          ? `${insp.width}×${insp.height} · ${insp.codec.toUpperCase()} · ${insp.fps}fps`
          : item.quality_label || "";
        const missingTag = item.exists ? "" : `<span class="badge badge-danger">文件已移动或删除</span>`;

        return `
          <div class="history-row">
            <div class="thumb-wrap">
              ${item.cover_url ? `<img src="${proxyCover(item.cover_url)}" alt="封面" loading="lazy" />` : `<span>${item.media_type === "images" ? "图文" : "视频"}</span>`}
            </div>
            <div class="media-body">
              <div class="media-tags">
                <span class="badge badge-neutral">${item.media_type === "images" ? "图文" : "视频"}</span>
                ${specText ? `<span class="badge badge-success">${escapeHtml(specText)}</span>` : ""}
                ${missingTag}
              </div>
              <p class="media-title">${escapeHtml(item.author)} · ${escapeHtml(item.title || item.aweme_id)}</p>
              <div class="media-meta">
                <span>大小：${formatBytes(item.file_size)}</span>
                <span>时间：${escapeHtml(item.downloaded_at)}</span>
              </div>
            </div>
            <div class="history-actions">
              ${item.exists && item.relative_path ? `<a class="btn btn-primary btn-sm" href="/api/media/${encodeURI(item.relative_path)}?download=1">下载到本地</a>` : ""}
              ${item.exists && item.media_type === "video" && item.relative_path ? `<button class="btn btn-secondary btn-sm" data-play-rel="${escapeHtml(item.relative_path)}" data-play-title="${escapeHtml(item.author + " - " + (item.title || item.aweme_id))}" type="button">播放</button>` : ""}
              ${item.exists && state.canOpenFolder ? `<button class="btn btn-ghost btn-sm" data-open-rel="${escapeHtml(item.relative_path)}" type="button">打开位置</button>` : ""}
              <button class="btn btn-ghost btn-sm" data-del-history="${escapeHtml(item.id)}" type="button">移除</button>
            </div>
          </div>`;
      })
      .join("");
  } catch (_) {}
}

function openVideoModal(relativePath, title) {
  els.modalTitle.textContent = title || "视频预览";
  els.previewVideo.src = `/api/media/${encodeURI(relativePath)}`;
  els.previewModal.classList.remove("hidden");
  els.previewVideo.play().catch(() => {});
}

function closeVideoModal() {
  els.previewVideo.pause();
  els.previewVideo.removeAttribute("src");
  els.previewVideo.load();
  els.previewModal.classList.add("hidden");
}

// Event Listeners
els.linkInput.addEventListener("input", updateDetectedBadge);

els.pasteBtn.addEventListener("click", async () => {
  try {
    const clip = await navigator.clipboard.readText();
    if (clip) {
      els.linkInput.value = clip;
      updateDetectedBadge();
    }
  } catch (_) {
    showAlert("浏览器未授权直接读取剪贴板，请直接在输入框中长按或按 Ctrl+V 粘贴。", "info");
    els.linkInput.focus();
  }
});

els.clearInputBtn.addEventListener("click", () => {
  els.linkInput.value = "";
  updateDetectedBadge();
  showAlert("");
  els.linkInput.focus();
});

els.parseBtn.addEventListener("click", () => handleAction("parse"));
els.saveServerBtn.addEventListener("click", () => handleAction("server"));
els.directLocalBtn.addEventListener("click", () => handleAction("local"));
els.openFolderBtn.addEventListener("click", () => openFolder(""));
els.refreshHistoryBtn.addEventListener("click", loadHistory);

els.localDownloadAllBtn.addEventListener("click", () => {
  const okMedia = state.parsedItems.filter((x) => x.ok).map((x) => x.media);
  startBatchLocalDownloads(okMedia);
});

els.serverDownloadAllBtn.addEventListener("click", () => {
  const okMedia = state.parsedItems.filter((x) => x.ok).map((x) => x.media);
  if (okMedia.length) startServerDownload(okMedia);
});

els.clearParsedBtn.addEventListener("click", () => {
  state.parsedItems = [];
  renderParsed();
});

document.addEventListener("click", async (e) => {
  const target = e.target.closest("button");
  if (!target) return;

  if (target.dataset.localIdx !== undefined) {
    const item = state.parsedItems[Number(target.dataset.localIdx)];
    if (item && item.ok) {
      await startLocalBrowserDownload(item.media);
    }
    return;
  }

  if (target.dataset.serverIdx !== undefined) {
    const item = state.parsedItems[Number(target.dataset.serverIdx)];
    if (item && item.ok) {
      await startServerDownload([item.media]);
    }
    return;
  }

  if (target.dataset.openRel !== undefined) {
    await openFolder(target.dataset.openRel);
    return;
  }

  if (target.dataset.playRel !== undefined) {
    openVideoModal(target.dataset.playRel, target.dataset.playTitle);
    return;
  }

  if (target.dataset.delHistory !== undefined) {
    try {
      await apiFetch(`/api/history/${encodeURIComponent(target.dataset.delHistory)}`, {
        method: "DELETE",
      });
      loadHistory();
    } catch (err) {
      showAlert(err.message);
    }
  }
});

els.closeModalBtn.addEventListener("click", closeVideoModal);
els.modalBackdrop.addEventListener("click", closeVideoModal);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !els.previewModal.classList.contains("hidden")) {
    closeVideoModal();
  }
});

// Init
(async () => {
  await loadConfig();
  await loadHistory();
  updateDetectedBadge();
})();
