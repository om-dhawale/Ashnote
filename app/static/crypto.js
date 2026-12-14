const encoder = new TextEncoder();
const decoder = new TextDecoder();

const IV_BYTES = 12;
const AES_KEY_BITS = 128;
const VALID_KEY_BYTES = new Set([16, 32]);

function toBase64Url(bytes) {
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function fromBase64Url(str) {
  const padded = str.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((str.length + 3) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

export function isWebCryptoAvailable() {
  return Boolean(window.crypto && window.crypto.subtle);
}

export function parseKeyFromHash(hash) {
  const raw = (hash || "").replace(/^#/, "").trim();
  if (!raw) return "";
  if (raw.startsWith("key=")) {
    return raw.slice(4).trim();
  }
  return raw;
}

async function encryptFrame(meta, contentBytes) {
  const key = await window.crypto.subtle.generateKey(
    { name: "AES-GCM", length: AES_KEY_BITS },
    true,
    ["encrypt", "decrypt"]
  );
  const rawKey = new Uint8Array(await window.crypto.subtle.exportKey("raw", key));
  const keyString = toBase64Url(rawKey);

  const metaBytes = encoder.encode(JSON.stringify(meta));

  // Plaintext frame: [4-byte BE metaLen][metaBytes][contentBytes]
  const plaintext = new Uint8Array(4 + metaBytes.length + contentBytes.length);
  const view = new DataView(plaintext.buffer);
  view.setUint32(0, metaBytes.length, false);
  plaintext.set(metaBytes, 4);
  plaintext.set(contentBytes, 4 + metaBytes.length);

  const iv = window.crypto.getRandomValues(new Uint8Array(IV_BYTES));
  const encrypted = new Uint8Array(
    await window.crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, plaintext)
  );

  // Wire frame: [12-byte IV][AES-GCM ciphertext + tag]
  const packed = new Uint8Array(IV_BYTES + encrypted.length);
  packed.set(iv, 0);
  packed.set(encrypted, IV_BYTES);

  return { packed, keyString };
}

export async function encryptTextNote(text) {
  return encryptFrame({ v: 1, kind: "text" }, encoder.encode(text));
}

export async function encryptFile(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  return encryptFrame(
    {
      v: 1,
      kind: "file",
      name: file.name || "secret.bin",
      mime: file.type || "application/octet-stream",
    },
    bytes
  );
}

export async function decryptPayload(packedBytes, keyString) {
  const rawKey = fromBase64Url(keyString);
  if (!VALID_KEY_BYTES.has(rawKey.length)) {
    throw new Error("Invalid decryption key length.");
  }

  if (packedBytes.length <= IV_BYTES) {
    throw new Error("Encrypted payload is malformed.");
  }

  const key = await window.crypto.subtle.importKey(
    "raw",
    rawKey,
    { name: "AES-GCM" },
    false,
    ["decrypt"]
  );

  const iv = packedBytes.subarray(0, IV_BYTES);
  const ciphertext = packedBytes.subarray(IV_BYTES);
  const plaintext = new Uint8Array(
    await window.crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, ciphertext)
  );

  if (plaintext.length < 4) {
    throw new Error("Decrypted payload is malformed.");
  }

  const view = new DataView(plaintext.buffer, plaintext.byteOffset, plaintext.byteLength);
  const metaLen = view.getUint32(0, false);
  if (4 + metaLen > plaintext.length) {
    throw new Error("Decrypted metadata is malformed.");
  }

  const meta = JSON.parse(decoder.decode(plaintext.subarray(4, 4 + metaLen)));
  const contentBytes = plaintext.subarray(4 + metaLen);

  if (meta.kind === "text") {
    return { kind: "text", text: decoder.decode(contentBytes) };
  }

  if (meta.kind === "file") {
    return {
      kind: "file",
      name: typeof meta.name === "string" && meta.name ? meta.name : "secret.bin",
      mime: typeof meta.mime === "string" && meta.mime ? meta.mime : "application/octet-stream",
      bytes: contentBytes,
    };
  }

  throw new Error("Unsupported payload type.");
}
