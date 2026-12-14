import { encryptFile, encryptTextNote, isWebCryptoAvailable } from "/static/crypto.js";

const MAX_FILE_BYTES = 10 * 1024 * 1024;

const form = document.getElementById("note-form");
const tabText = document.getElementById("tab-text");
const tabFile = document.getElementById("tab-file");
const textField = document.getElementById("text-field");
const fileField = document.getElementById("file-field");

const secretText = document.getElementById("secret-text");
const charCount = document.getElementById("char-count");
const secretFile = document.getElementById("secret-file");
const fileDrop = document.getElementById("file-drop");
const fileDropTitle = document.getElementById("file-drop-title");
const fileDropMeta = document.getElementById("file-drop-meta");

const ttlSelect = document.getElementById("ttl-select");
const viewsSelect = document.getElementById("views-select");
const customViewsWrap = document.getElementById("custom-views-wrap");
const customViewsInput = document.getElementById("custom-views");
const submitBtn = document.getElementById("submit-btn");
const errorBanner = document.getElementById("error-banner");
const cryptoWarning = document.getElementById("crypto-warning");

const resultPanel = document.getElementById("result-panel");
const shareUrlInput = document.getElementById("share-url");
const copyBtn = document.getElementById("copy-btn");
const resetBtn = document.getElementById("reset-btn");
const resultMeta = document.getElementById("result-meta");

let mode = "text";
let selectedFile = null;

if (!isWebCryptoAvailable()) {
  cryptoWarning.classList.remove("hidden");
  submitBtn.disabled = true;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function showError(message) {
  errorBanner.textContent = message;
  errorBanner.classList.remove("hidden");
}

function clearError() {
  errorBanner.textContent = "";
  errorBanner.classList.add("hidden");
}

function setMode(nextMode) {
  mode = nextMode;
  clearError();
  const isText = mode === "text";
  tabText.classList.toggle("is-active", isText);
  tabText.setAttribute("aria-selected", String(isText));
  tabFile.classList.toggle("is-active", !isText);
  tabFile.setAttribute("aria-selected", String(!isText));
  textField.classList.toggle("hidden", !isText);
  fileField.classList.toggle("hidden", isText);
}

function pickFile(file) {
  clearError();
  if (!file) {
    selectedFile = null;
    fileDropTitle.textContent = "Choose a file or drop it here";
    fileDropMeta.textContent = "Encrypted in your browser before upload";
    return;
  }
  if (file.size === 0) {
    selectedFile = null;
    showError("Cannot share an empty (0-byte) file.");
    return;
  }
  if (file.size > MAX_FILE_BYTES) {
    selectedFile = null;
    showError(`File is too large (${formatBytes(file.size)}). Max size is 10 MB.`);
    return;
  }
  selectedFile = file;
  fileDropTitle.textContent = file.name;
  fileDropMeta.textContent = `${formatBytes(file.size)} · Ready to encrypt`;
}

tabText.addEventListener("click", () => setMode("text"));
tabFile.addEventListener("click", () => setMode("file"));

secretText.addEventListener("input", () => {
  charCount.textContent = `${secretText.value.length} chars`;
});

secretFile.addEventListener("change", () => {
  pickFile(secretFile.files?.[0] ?? null);
});

fileDrop.addEventListener("dragover", (event) => {
  event.preventDefault();
  fileDrop.classList.add("is-dragover");
});

fileDrop.addEventListener("dragleave", () => {
  fileDrop.classList.remove("is-dragover");
});

fileDrop.addEventListener("drop", (event) => {
  event.preventDefault();
  fileDrop.classList.remove("is-dragover");
  const file = event.dataTransfer?.files?.[0] ?? null;
  if (file) {
    pickFile(file);
  }
});

viewsSelect.addEventListener("change", () => {
  const isCustom = viewsSelect.value === "custom";
  customViewsWrap.classList.toggle("hidden", !isCustom);
  if (isCustom) {
    customViewsInput.focus();
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearError();

  if (mode === "text" && !secretText.value) {
    showError("Please enter a note before creating a link.");
    return;
  }

  if (mode === "file" && !selectedFile) {
    showError("Please choose a file (up to 10 MB) before creating a link.");
    return;
  }

  const ttlSeconds = Number.parseInt(ttlSelect.value, 10);
  const maxViews =
    viewsSelect.value === "custom"
      ? Number.parseInt(customViewsInput.value, 10)
      : Number.parseInt(viewsSelect.value, 10);

  if (!Number.isInteger(maxViews) || maxViews < 1 || maxViews > 100) {
    showError("Max views must be between 1 and 100.");
    return;
  }

  submitBtn.disabled = true;
  submitBtn.textContent = "Encrypting...";

  try {
    const { packed, keyString } =
      mode === "file"
        ? await encryptFile(selectedFile)
        : await encryptTextNote(secretText.value);

    const params = new URLSearchParams({
      ttl_seconds: String(ttlSeconds),
      max_views: String(maxViews),
    });

    const response = await fetch(`/api/notes?${params.toString()}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: packed,
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.detail || `Server error (${response.status})`);
    }

    const data = await response.json();
    const shareUrl = `${window.location.origin}/n/${data.id}#${keyString}`;

    shareUrlInput.value = shareUrl;
    const expiresLabel = new Date(data.expires_at * 1000).toLocaleString();
    const viewLabel = data.max_views === 1 ? "1 view" : `${data.max_views} views`;
    resultMeta.textContent = `Expires ${expiresLabel} · ${viewLabel}`;

    form.classList.add("hidden");
    resultPanel.classList.remove("hidden");
    secretText.value = "";
    charCount.textContent = "0 chars";
    secretFile.value = "";
    pickFile(null);
  } catch (err) {
    showError(err.message || "Failed to create encrypted note.");
  } finally {
    submitBtn.disabled = !isWebCryptoAvailable();
    submitBtn.textContent = "Encrypt & Create Link";
  }
});

copyBtn.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(shareUrlInput.value);
    copyBtn.textContent = "Copied!";
    setTimeout(() => {
      copyBtn.textContent = "Copy Link";
    }, 1800);
  } catch {
    shareUrlInput.select();
  }
});

resetBtn.addEventListener("click", () => {
  clearError();
  shareUrlInput.value = "";
  resultPanel.classList.add("hidden");
  form.classList.remove("hidden");
  if (mode === "text") {
    secretText.focus();
  }
});
