const state = {
  batchMode: false,
  parsedItems: [], // [{ok, source_url, media?, export_url?, preview_url?, filename?, error?, selected}]
  activeJobs: new Map(),
  pollTimer: null,
  canOpenFolder: false,
  inDocker: false,
  lastParsedText: "",
};

const els = {
  downloadDirText: document.getElementById("downloadDirText"),
  openFolderBtn: document.getElementById("openFolderBtn"),
  historyCountPill: document.getElementById("historyCountPill"),
  singleInputRow: document.getElementById("singleInputRow"),
  singleLinkInput: document.getElementById("singleLinkInput"),
  pasteInlineBtn: document.getElementById("pasteInlineBtn"),
  clearBtn: document.getElementById("clearBtn"),
  batchInputWrap: document.getElementById("batchInputWrap"),
  batchLinkInput: document.getElementById("batchLinkInput"),
  exitBatchBtn: document.getElementById("exitBatchBtn"),
  parseBtn: document.getElementById("parseBtn"),
  batchBtn: document.getElementById("batchBtn"),
  batchBtnText: document.getElementById("batchBtnText"),
  alertBox: document.getElementById("alertBox"),
  resultArea: document.getElementById("resultArea"),
  downloadLocalBtn: document.getElementById("downloadLocalBtn"),
  saveServerBtn: document.getElementById("saveServerBtn"),
  reparseBtn: document.getElementById("reparseBtn"),
  selectionHint: document.getElementById("selectionHint"),
  previewContainer: document.getElementById("previewContainer"),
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
  modalVideo: document.getElementById("modalVideo"),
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

function getCurrentInputText() {
  return (state.batchMode ? els.batchLinkInput.value : els.singleLinkInput.value).trim();
}

function setBatchMode(enabled) {
  state.batchMode = enabled;
  els.batchInputWrap.classList.toggle("hidden", !enabled);
  els.singleInputRow.classList.toggle("hidden", enabled);
  els.batchBtnText.textContent = enabled ? "开始批量解析" : "批量解析";
  if (enabled) {
    if (els.singleLinkInput.value.trim() && !els.batchLinkInput.value.trim()) {
      els.batchLinkInput.value = els.singleLinkInput.value.trim();
    }
    els.batchLinkInput.focus();
  } else {
    els.singleLinkInput.focus();
  }
}

function triggerBrowserDownload(url, filename = "") {
  const link = document.createElement("a");
  link.href = url;
  if (filename) link.download = filename;
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  setTimeout(() => link.remove(), 1200);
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

function setParsingLoading(loading) {
  els.parseBtn.disabled = loading;
  els.batchBtn.disabled = loading;
  els.reparseBtn.disabled = loading;
  els.parseBtn.querySelector("span").textContent = loading ? "正在解析中..." : "解析链接";
}

function getSelectedItems() {
  return state.parsedItems.filter((item) => item.ok && item.selected);
}

function updateActionBarState() {
  const okItems = state.parsedItems.filter((item) => item.ok);
  const selected = getSelectedItems();
  const hasSelected = selected.length > 0;

  els.downloadLocalBtn.disabled = !hasSelected;
  els.saveServerBtn.disabled = !hasSelected;

  if (okItems.length > 1) {
    els.selectionHint.classList.remove("hidden");
    els.selectionHint.textContent = `已解析 ${okItems.length} 个作品，当前已勾选 ${selected.length} 个（点击画面左上角勾选框可切换）`;
    els.downloadLocalBtn.querySelector("span").textContent = `下载到本地 (${selected.length})`;
    els.saveServerBtn.querySelector("span").textContent = `保存到服务器目录 (${selected.length})`;
  } else {
    els.selectionHint.classList.add("hidden");
    els.downloadLocalBtn.querySelector("span").textContent = "下载到本地";
    els.saveServerBtn.querySelector("span").textContent = "保存到服务器目录";
  }
}

function renderParsedResults() {
  if (!state.parsedItems.length) {
    els.resultArea.classList.add("hidden");
    els.previewContainer.innerHTML = "";
    return;
  }

  els.resultArea.classList.remove("hidden");
  updateActionBarState();

  els.previewContainer.innerHTML = state.parsedItems
    .map((item, idx) => {
      if (!item.ok) {
        return `
          <div class="preview-item error-item">
            <div class="row-tags"><span class="badge badge-danger">解析失败</span></div>
            <p class="preview-title">${escapeHtml(item.source_url)}</p>
            <div class="preview-meta"><span>${escapeHtml(item.error)}</span></div>
          </div>`;
      }

      const m = item.media;
      const isImages = m.media_type === "images";
      const checkedClass = item.selected ? "checked" : "";
      const selectedClass = item.selected ? "selected" : "";

      const checkButton = `
        <button class="select-check ${checkedClass}" data-toggle-idx="${idx}" type="button" title="选择/取消选择">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">
            <polyline points="20 6 9 17 4 12" />
          </svg>
        </button>`;

      const qualityBadge = `<span class="stage-badge">${escapeHtml(m.quality_label || "原画质 无水印")}</span>`;

      let stageHtml = "";
      if (isImages) {
        const imgsHtml = (m.images || [])
          .map(
            (img, i) =>
              `<img src="${proxyCover(img.url)}" alt="图 ${i + 1}" loading="lazy" />`
          )
          .join("");
        const bgmHtml = m.music_url
          ? `<div class="gallery-bgm"><span>背景音乐：${escapeHtml(m.music_title || "原声")}</span></div>`
          : "";
        stageHtml = `
          <div class="gallery-stage">
            ${checkButton}
            ${qualityBadge}
            <div class="gallery-grid">${imgsHtml}</div>
            ${bgmHtml}
          </div>`;
      } else {
        const posterAttr = m.cover_url ? `poster="${proxyCover(m.cover_url)}"` : "";
        stageHtml = `
          <div class="video-stage">
            ${checkButton}
            ${qualityBadge}
            <video controls playsinline preload="metadata" ${posterAttr} src="${escapeHtml(item.preview_url)}">
              您的浏览器不支持视频播放
            </video>
          </div>`;
      }

      const durText = !isImages && m.duration_sec ? `<span>时长：${formatDuration(m.duration_sec)}</span>` : "";
      const sizeText = m.estimated_size ? `<span>大小：约 ${formatBytes(m.estimated_size)}</span>` : "";
      const imgCountText = isImages ? `<span>共 ${m.image_count} 张原图</span>` : "";

      return `
        <article class="preview-item ${selectedClass}" data-card-idx="${idx}">
          ${stageHtml}
          <div class="preview-footer">
            <div class="preview-info">
              <p class="preview-title">${escapeHtml(m.title || "无标题作品")}</p>
              <div class="preview-meta">
                <span>作者：${escapeHtml(m.author)}</span>
                <span>${escapeHtml(m.quality_label || "原画")}</span>
                ${durText}
                ${sizeText}
                ${imgCountText}
              </div>
            </div>
            <div class="preview-item-actions">
              <button class="mini-btn mini-btn-blue" data-local-one="${idx}" type="button">
                ${isImages ? "打包下载本地" : "下载到本地"}
              </button>
              <button class="mini-btn mini-btn-green" data-server-one="${idx}" type="button">
                存到服务器
              </button>
            </div>
          </div>
        </article>`;
    })
    .join("");
}

async function runParse(rawText) {
  const text = (rawText !== undefined ? rawText : getCurrentInputText()).trim();
  if (!text) {
    showAlert("请先粘贴抖音分享文案或视频链接。");
    return;
  }

  state.lastParsedText = text;
  showAlert("");
  setParsingLoading(true);
  try {
    const data = await apiFetch("/api/parse", {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    state.parsedItems = (data.results || []).map((r) => ({ ...r, selected: Boolean(r.ok) }));
    renderParsedResults();

    const okCount = state.parsedItems.filter((x) => x.ok).length;
    if (okCount === 0) {
      showAlert("未能成功解析该链接，请查看下方具体错误原因。");
    } else {
      els.resultArea.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  } catch (err) {
    showAlert(err.message);
  } finally {
    setParsingLoading(false);
  }
}

async function triggerLocalDownloadForItem(item) {
  showAlert("");
  if (item.export_url) {
    triggerBrowserDownload(item.export_url, item.filename || "");
    showAlert(`已弹出浏览器下载：${item.filename || "原画文件"}（可在浏览器或手机下载管理查看）`, "success");
    return;
  }
  try {
    const data = await apiFetch("/api/export/prepare", {
      method: "POST",
      body: JSON.stringify({ media: item.media }),
    });
    item.export_url = data.download_url;
    item.filename = data.filename;
    triggerBrowserDownload(data.download_url, data.filename);
    showAlert(`已弹出浏览器下载：${data.filename}`, "success");
  } catch (err) {
    showAlert(err.message);
  }
}

async function triggerLocalDownloadSelected() {
  const selected = getSelectedItems();
  if (!selected.length) {
    showAlert("请至少勾选一个已解析的作品。");
    return;
  }
  if (selected.length === 1) {
    await triggerLocalDownloadForItem(selected[0]);
    return;
  }
  showAlert(`正在依次触发 ${selected.length} 个文件的浏览器下载，若浏览器提示拦截多文件请点击允许。`, "info");
  selected.forEach((item, idx) => {
    setTimeout(() => {
      if (item.export_url) {
        triggerBrowserDownload(item.export_url, item.filename || "");
      }
    }, idx * 550);
  });
}

async function startServerDownload(mediaList) {
  if (!mediaList.length) {
    showAlert("请至少勾选一个已解析的作品。");
    return;
  }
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
    showAlert(`已加入服务器下载队列（${mediaList.length} 项），将自动保存到内置 downloads 目录。`, "success");
  } catch (err) {
    showAlert(err.message);
  }
}

function renderJobs() {
  const jobs = Array.from(state.activeJobs.values()).sort((a, b) => b.created_at - a.created_at);
  if (!jobs.length) {
    els.jobsSection.classList.add("hidden");
    return;
  }

  els.jobsSection.classList.remove("hidden");
  const running = jobs.filter((j) => ["queued", "downloading", "verifying"].includes(j.status)).length;
  els.jobsSummary.textContent = running > 0 ? `正在保存到服务器 (${running} 个任务进行中)...` : `已完成全部 ${jobs.length} 个任务`;

  els.jobsList.innerHTML = jobs
    .map((j) => {
      const statusBadge =
        j.status === "done"
          ? `<span class="badge badge-green">已存到服务器</span>`
          : j.status === "error"
          ? `<span class="badge badge-danger">失败</span>`
          : j.status === "verifying"
          ? `<span class="badge badge-blue">画质校验中</span>`
          : `<span class="badge badge-blue">下载中 ${j.percent.toFixed(0)}%</span>`;

      const speed = j.speed_bps > 0 ? `${formatBytes(j.speed_bps)}/s` : "";
      const detail =
        j.status === "done"
          ? `已保存：${formatBytes(j.file_size)}`
          : j.status === "error"
          ? escapeHtml(j.error)
          : `${formatBytes(j.downloaded_bytes)} / ${formatBytes(j.total_bytes)}${speed ? " · " + speed : ""}`;

      let specBadge = "";
      if (j.inspection && j.inspection.width) {
        specBadge = `<span class="badge badge-gray">实测 ${j.inspection.width}×${j.inspection.height} ${escapeHtml(j.inspection.codec.toUpperCase())}</span>`;
      }

      const actions =
        j.status === "done" && j.relative_path
          ? `
            <a class="mini-btn mini-btn-blue" href="/api/media/${encodeURI(j.relative_path)}?download=1">下载到本地</a>
            ${state.canOpenFolder ? `<button class="mini-btn" data-open-rel="${escapeHtml(j.relative_path)}" type="button">打开位置</button>` : ""}
          `
          : "";

      return `
        <div class="row-card">
          <div class="row-thumb">
            ${j.cover_url ? `<img src="${proxyCover(j.cover_url)}" alt="封面" />` : `<span>${j.media_type === "images" ? "图文" : "视频"}</span>`}
          </div>
          <div class="row-body">
            <div class="row-tags">
              ${statusBadge}
              <span class="badge badge-gray">${escapeHtml(j.quality_label || "原画")}</span>
              ${specBadge}
            </div>
            <p class="row-title">${escapeHtml(j.author)} · ${escapeHtml(j.title || j.aweme_id)}</p>
            <div class="row-meta"><span>${detail}</span></div>
            <div class="progress-track">
              <div class="progress-fill ${j.status === "done" ? "done" : ""}" style="width: ${j.status === "done" ? 100 : Math.max(j.percent, j.status === "downloading" ? 5 : 0)}%"></div>
            </div>
          </div>
          <div class="row-actions">${actions}</div>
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
      if (["queued", "downloading", "verifying"].includes(job.status)) {
        anyActive = true;
      }
    }
    renderJobs();
    if (newlyFinished) loadHistory();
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

async function loadHistory() {
  try {
    const data = await apiFetch("/api/history");
    const items = data.items || [];
    els.historyCountPill.textContent = String(items.length);
    els.historySummary.textContent = items.length
      ? `共 ${items.length} 条记录（均可直接下载到本地设备）`
      : "已保存到内置 downloads 目录，可随时下载到手机或电脑";
    els.historyEmpty.classList.toggle("hidden", items.length > 0);

    els.historyList.innerHTML = items
      .map((item) => {
        const insp = item.inspection;
        const specText =
          insp && insp.width
            ? `${insp.width}×${insp.height} · ${insp.codec.toUpperCase()} · ${insp.fps}fps`
            : item.quality_label || "";
        const missingTag = item.exists ? "" : `<span class="badge badge-danger">文件已移动或删除</span>`;

        return `
          <div class="row-card">
            <div class="row-thumb">
              ${item.cover_url ? `<img src="${proxyCover(item.cover_url)}" alt="封面" loading="lazy" />` : `<span>${item.media_type === "images" ? "图文" : "视频"}</span>`}
            </div>
            <div class="row-body">
              <div class="row-tags">
                <span class="badge badge-gray">${item.media_type === "images" ? "图文" : "视频"}</span>
                ${specText ? `<span class="badge badge-green">${escapeHtml(specText)}</span>` : ""}
                ${missingTag}
              </div>
              <p class="row-title">${escapeHtml(item.author)} · ${escapeHtml(item.title || item.aweme_id)}</p>
              <div class="row-meta">
                <span>大小：${formatBytes(item.file_size)}</span>
                <span>时间：${escapeHtml(item.downloaded_at)}</span>
              </div>
            </div>
            <div class="row-actions">
              ${item.exists && item.relative_path ? `<a class="mini-btn mini-btn-blue" href="/api/media/${encodeURI(item.relative_path)}?download=1">下载到本地</a>` : ""}
              ${item.exists && item.media_type === "video" && item.relative_path ? `<button class="mini-btn" data-play-rel="${escapeHtml(item.relative_path)}" data-play-title="${escapeHtml(item.author + " - " + (item.title || item.aweme_id))}" type="button">播放</button>` : ""}
              ${item.exists && state.canOpenFolder ? `<button class="mini-btn" data-open-rel="${escapeHtml(item.relative_path)}" type="button">打开位置</button>` : ""}
              <button class="mini-btn" data-del-history="${escapeHtml(item.id)}" type="button">移除</button>
            </div>
          </div>`;
      })
      .join("");
  } catch (_) {}
}

function openVideoModal(relativePath, title) {
  els.modalTitle.textContent = title || "视频预览";
  els.modalVideo.src = `/api/media/${encodeURI(relativePath)}`;
  els.previewModal.classList.remove("hidden");
  els.modalVideo.play().catch(() => {});
}

function closeVideoModal() {
  els.modalVideo.pause();
  els.modalVideo.removeAttribute("src");
  els.modalVideo.load();
  els.previewModal.classList.add("hidden");
}

// Event Listeners
els.parseBtn.addEventListener("click", () => runParse());

els.batchBtn.addEventListener("click", () => {
  if (!state.batchMode) {
    setBatchMode(true);
  } else {
    runParse(els.batchLinkInput.value);
  }
});

els.exitBatchBtn.addEventListener("click", () => setBatchMode(false));

els.singleLinkInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    runParse();
  }
});

els.pasteInlineBtn.addEventListener("click", async () => {
  try {
    const clip = await navigator.clipboard.readText();
    if (clip) {
      els.singleLinkInput.value = clip;
      els.singleLinkInput.focus();
    }
  } catch (_) {
    showAlert("浏览器未授权读取剪贴板，请在输入框中直接粘贴（Ctrl+V / 长按粘贴）。", "info");
    els.singleLinkInput.focus();
  }
});

els.clearBtn.addEventListener("click", () => {
  els.singleLinkInput.value = "";
  els.batchLinkInput.value = "";
  state.parsedItems = [];
  renderParsedResults();
  showAlert("");
  (state.batchMode ? els.batchLinkInput : els.singleLinkInput).focus();
});

els.downloadLocalBtn.addEventListener("click", triggerLocalDownloadSelected);

els.saveServerBtn.addEventListener("click", () => {
  const mediaList = getSelectedItems().map((x) => x.media);
  startServerDownload(mediaList);
});

els.reparseBtn.addEventListener("click", () => {
  runParse(state.lastParsedText || getCurrentInputText());
});

els.openFolderBtn.addEventListener("click", () => openFolder(""));
els.refreshHistoryBtn.addEventListener("click", loadHistory);

document.addEventListener("click", async (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;

  if (btn.dataset.toggleIdx !== undefined) {
    const idx = Number(btn.dataset.toggleIdx);
    const item = state.parsedItems[idx];
    if (item && item.ok) {
      item.selected = !item.selected;
      btn.classList.toggle("checked", item.selected);
      const card = btn.closest(".preview-item");
      if (card) card.classList.toggle("selected", item.selected);
      updateActionBarState();
    }
    return;
  }

  if (btn.dataset.localOne !== undefined) {
    const item = state.parsedItems[Number(btn.dataset.localOne)];
    if (item && item.ok) await triggerLocalDownloadForItem(item);
    return;
  }

  if (btn.dataset.serverOne !== undefined) {
    const item = state.parsedItems[Number(btn.dataset.serverOne)];
    if (item && item.ok) await startServerDownload([item.media]);
    return;
  }

  if (btn.dataset.openRel !== undefined) {
    await openFolder(btn.dataset.openRel);
    return;
  }

  if (btn.dataset.playRel !== undefined) {
    openVideoModal(btn.dataset.playRel, btn.dataset.playTitle);
    return;
  }

  if (btn.dataset.delHistory !== undefined) {
    try {
      await apiFetch(`/api/history/${encodeURIComponent(btn.dataset.delHistory)}`, {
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
})();
