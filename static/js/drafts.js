/**
 * Unfinished forms survive a reload, an expired sign-in, and phones that close the page while the camera
 * or WhatsApp is open. They are kept in this browser tab only.
 */
import { workspace } from "./workspace.js";

export class Draft {
  #timer = 0;

  /** @param {() => object | null} read what to keep, or null if there is nothing worth keeping */
  constructor(name, container, read) {
    this.name = name;
    this.read = read;
    container.addEventListener("input", () => this.saveSoon());
    container.addEventListener("change", () => this.saveSoon());
    document.addEventListener("visibilitychange", () => {
      if (document.hidden && this.#timer) this.#save();
    });
  }

  get #key() {
    return `draft:${this.name}:${workspace.user?.username ?? ""}`;
  }

  saveSoon() {
    clearTimeout(this.#timer);
    this.#timer = setTimeout(() => this.#save(), 400);
  }

  #save() {
    this.#timer = 0;
    const content = this.read();
    try {
      if (content) sessionStorage.setItem(this.#key, JSON.stringify(content));
      else sessionStorage.removeItem(this.#key);
    } catch {
      // Storage is full or switched off. The form works all the same.
    }
  }

  load() {
    try {
      return JSON.parse(sessionStorage.getItem(this.#key));
    } catch {
      return null;
    }
  }

  clear() {
    clearTimeout(this.#timer);
    this.#timer = 0;
    try {
      sessionStorage.removeItem(this.#key);
    } catch {
      // See above.
    }
  }
}
