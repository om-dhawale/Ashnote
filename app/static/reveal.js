import { decryptPayload, isWebCryptoAvailable, parseKeyFromHash } from "/static/crypto.js";

const promptPanel = document.getElementById("prompt-panel");
const notePanel = document.getElementById("note-panel");
const missingPanel = document.getElementById("missing-panel");

const revealBtn = document.getElementById("reveal-btn");
const revealError = document.getElementById("reveal-error");
const decryptedTitle = document.getElementById("decrypted-title");
const viewsBanner = document.getElementById("views-banner");
const noteContent = document.getElementById("note-content");
const filePanel = document.getElementById("file-panel");
const fileNameEl = document.getElementById("file-name");
const fileSizeEl = document.getElementById("file-size");
const copyNoteBtn = document.getElementById("copy-note-btn");
const downloadFileBtn = document.getElementById("download-file-btn");

const keyString = parseKeyFromHash(window.location.hash);
const noteId = window.location.pathname.replace(/^\/(?:n\/)?/, "").replace(/\/+$/, "");

let fileDownloadUrl = null;
let fileDownloadName = "secret.bin";

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function showRevealError(message) {
  revealError.textContent = message;
  revealError.classList.remove("hidden");
}

function triggerFileDownload() {
  if (!fileDownloadUrl) return;
  const link = document.createElement("a");
  link.href = fileDownloadUrl;
  link.download = fileDownloadName;
  document.body.appendChild(link);
  link.click();
  link.remove();
}

window.addEventListener("beforeunload", () => {
  if (fileDownloadUrl) {
    URL.revokeObjectURL(fileDownloadUrl);
    fileDownloadUrl = null;
  }
});

if (!isWebCryptoAvailable()) {
  showRevealError("Browser decryption requires HTTPS or localhost.");
  revealBtn.disabled = true;
} else if (!keyString) {
  showRevealError("Decryption key is missing from this URL (#key). Check that you copied the full link.");
  revealBtn.disabled = true;
}

revealBtn.addEventListener("click", async () => {
  revealBtn.disabled = true;
  revealBtn.textContent = "Decrypting...";
  revealError.classList.add("hidden");

  try {
    const response = await fetch(`/api/notes/${encodeURIComponent(noteId)}/consume`, {
      method: "POST",
    });

    if (response.status === 404) {
      promptPanel.classList.add("hidden");
      missingPanel.classList.remove("hidden");
      return;
    }

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.detail || `Unable to fetch note (${response.status})`);
    }

    const viewsRemaining = Number.parseInt(
      response.headers.get("X-Views-Remaining") ?? "0",
      10
    );
    const buffer = await response.arrayBuffer();
    const decrypted = await decryptPayload(new Uint8Array(buffer), keyString);

    viewsBanner.textContent =
      viewsRemaining === 0
        ? "This secret has self-destructed from the server (0 views remaining)."
        : `${viewsRemaining} view${viewsRemaining === 1 ? "" : "s"} remaining on the server.`;

    if (decrypted.kind === "file") {
      decryptedTitle.textContent = "Decrypted file";
      fileNameEl.textContent = decrypted.name;
      fileSizeEl.textContent = formatBytes(decrypted.bytes.length);
      fileDownloadName = decrypted.name;
      const blob = new Blob([decrypted.bytes], { type: decrypted.mime });
      fileDownloadUrl = URL.createObjectURL(blob);
      filePanel.classList.remove("hidden");
      downloadFileBtn.classList.remove("hidden");
    } else {
      decryptedTitle.textContent = "Decrypted note";
      noteContent.textContent = decrypted.text;
      noteContent.classList.remove("hidden");
      copyNoteBtn.classList.remove("hidden");
    }

    if (viewsRemaining === 0) {
      history.replaceState(null, "", window.location.pathname);
    }

    promptPanel.classList.add("hidden");
    notePanel.classList.remove("hidden");
  } catch (err) {
    showRevealError(err.message || "Failed to decrypt note. The link key may be invalid.");
    revealBtn.disabled = false;
    revealBtn.textContent = "Reveal & Decrypt Note";
  }
});

copyNoteBtn.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(noteContent.textContent);
    copyNoteBtn.textContent = "Copied!";
    setTimeout(() => {
      copyNoteBtn.textContent = "Copy Text";
    }, 1800);
  } catch {
    // Clipboard access may be restricted by browser permissions.
  }
});

downloadFileBtn.addEventListener("click", triggerFileDownload);
