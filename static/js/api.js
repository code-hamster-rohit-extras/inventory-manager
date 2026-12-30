/** Requests to the server. */
import { ask, busy } from "./ui.js";

const READ_TIMEOUT = 45_000;
const WRITE_TIMEOUT = 75_000; // the server gives up after 60 seconds
const KEEP_KEY_MS = 5 * 60_000;
const EXPECT_EVENT_MS = 2 * 60_000;
const RETRY_SAVE = "Try again when you are online: what was already saved is not saved twice.";

export class ApiError extends Error {
  expected = true;

  constructor(message, status = 0, details = {}) {
    super(message);
    this.status = status;
    this.code = details.code || "";
    this.details = details;
  }
}

// ---------- What this page knows ----------

let newestEvent = { id: "", at: 0 };

/** The latest changes that are part of what the page shows. */
export const shownEvents = new Set();

/** Remembers a change, so that every server that answers from now on has to know it too. */
export function expectEvent(id) {
  newestEvent = { id, at: Date.now() };
}

// ---------- Saving once ----------

/**
 * Saves that never got an answer. They may have worked, so sending the same content again uses the same
 * key, and the server recognises it instead of saving it twice.
 */
const unanswered = new Map();

function randomKey() { // crypto.randomUUID does not exist on http://192.168...
  return [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function keyFor(content) {
  const known = unanswered.get(content);
  const entry = known && Date.now() - known.at < KEEP_KEY_MS ? known : { key: randomKey(), at: Date.now() };
  unanswered.set(content, entry);
  return entry.key;
}

function describe(path, method, body) {
  const content = body instanceof FormData
    ? [...body].map(([name, value]) => (value instanceof File ? [name, value.name, value.size] : [name, value]))
    : body;
  return `${method} ${path} ${JSON.stringify(content)}`;
}

// ---------- Sending ----------

/** `read` takes what is needed from the response, while the time limit still applies. */
async function send(path, { method = "GET", body, label = "", quiet = false } = {}, read) {
  const writes = method !== "GET";
  const content = writes ? describe(path, method, body) : "";
  const isJson = body && !(body instanceof FormData);
  const headers = {};
  if (writes) headers["Idempotency-Key"] = keyFor(content);
  if (isJson) headers["Content-Type"] = "application/json";
  if (newestEvent.id && Date.now() - newestEvent.at < EXPECT_EVENT_MS) headers["X-Min-Event"] = newestEvent.id;

  const done = quiet ? () => {} : busy(label);
  const limit = new AbortController();
  const timer = setTimeout(() => limit.abort(), writes ? WRITE_TIMEOUT : READ_TIMEOUT);
  try {
    const response = await fetch(path, { method, headers, body: isJson ? JSON.stringify(body) : body, cache: "no-store", signal: limit.signal });
    if (response.status < 500) unanswered.delete(content);
    if (!response.ok) throw await toError(response, writes);
    const result = await read(response);
    const event = response.headers.get("X-Store-Event");
    if (event && writes) expectEvent(event);
    if (event && !quiet) shownEvents.add(event);
    return result;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    const reason = limit.signal.aborted ? "The server did not answer in time." : "There is no connection to the server.";
    throw new ApiError(`${reason} ${writes ? RETRY_SAVE : "Check the internet connection and try again."}`);
  } finally {
    clearTimeout(timer);
    done();
  }
}

async function toError(response, writes) {
  const details = await response.json().catch(() => ({}));
  if (response.status === 401) document.dispatchEvent(new Event("signed-out"));
  let message = details.detail;
  if (!message && response.status === 413) message = "These files are too large to be sent at once. Send fewer at a time.";
  if (!message) message = `The server could not answer (error ${response.status}). ${writes ? RETRY_SAVE : "Try again in a moment."}`;
  return new ApiError(message, response.status, details);
}

/** The server's answer. `label` covers the page while waiting, `quiet` shows nothing. */
export function api(path, options) {
  return send(path, options, (response) => response.json());
}

/** Saves. When the server objects with `code`, the user can insist, which sends `flag` along. */
export async function saveOrAsk(path, body, { code, flag, title, confirm, label }) {
  try {
    return await api(path, { method: "POST", body, label });
  } catch (error) {
    if (error.code !== code) throw error;
    if (!(await ask({ title, text: error.message, confirm, danger: true }))) return null;
    return api(path, { method: "POST", body: { ...body, [flag]: true }, label });
  }
}

/** Address with the parameters that are not empty. */
export function withQuery(path, parameters) {
  const given = Object.entries(parameters).filter(([, value]) => value !== "" && value !== null && value !== undefined);
  return given.length ? `${path}?${new URLSearchParams(given)}` : path;
}

// ---------- Files ----------

export function fetchFile(path, label = "Preparing the file…") {
  return send(path, { label }, async (response) => {
    const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] ?? "download";
    const content = await response.blob();
    return new File([content], name, { type: content.type });
  });
}

export function saveFile(file) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
}

/** Fetched first, so that an error is shown here instead of replacing the app with an error page. */
export async function download(path, label) {
  saveFile(await fetchFile(path, label));
}
