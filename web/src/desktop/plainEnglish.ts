// SPDX-License-Identifier: Apache-2.0
/**
 * The optional plain-English part of the Library's search box: its setting and its words,
 * apart from the component (SceneSearch.tsx). It is off by default. Nothing is sent until the
 * user turns it on, enters the address of a language model server on this computer and
 * chooses Translate, and the query that comes back goes into the search box to be read,
 * changed and run by the user. The address is checked where the request is sent
 * (coperceive/search/llm.py); the page does not need to check it too.
 */
import type { SceneQueryTranslation } from "./local";

/** Where the setting is kept, in this window's own storage. */
export const PLAIN_ENGLISH_KEY = "coperceive-plain-english";
/** The form of the address, as the help under the fields shows it. */
export const MODEL_SERVER_EXAMPLE = "http://127.0.0.1:8080";
/** The guide's section on the local model. */
export const PLAIN_ENGLISH_GUIDE_URL =
  "https://adarsh-nl.github.io/coperceive/docs/guides/search-scenes/#plain-english-with-a-local-model";
/** The longest sentence the command accepts. */
export const MAX_SENTENCE_INPUT = 2000;

export interface PlainEnglishSetting {
  /** Shown and usable; false until the user turns it on. */
  on: boolean;
  /** The model server, `http://127.0.0.1:PORT`. */
  endpoint: string;
  /** The model's name, for a server that needs one. */
  model: string;
}

export const PLAIN_ENGLISH_OFF: PlainEnglishSetting = { on: false, endpoint: "", model: "" };

export type SettingStore = Pick<Storage, "getItem" | "setItem">;

/** The saved setting; off, with no address, when nothing usable is saved. */
export function loadPlainEnglish(storage: SettingStore | null): PlainEnglishSetting {
  try {
    const saved: unknown = JSON.parse(storage?.getItem(PLAIN_ENGLISH_KEY) ?? "null");
    if (!saved || typeof saved !== "object") return PLAIN_ENGLISH_OFF;
    const { on, endpoint, model } = saved as Record<string, unknown>;
    return {
      on: on === true,
      endpoint: typeof endpoint === "string" ? endpoint : "",
      model: typeof model === "string" ? model : "",
    };
  } catch {
    return PLAIN_ENGLISH_OFF;
  }
}

/** Keeps the setting; a storage that refuses it leaves the setting for this window only. */
export function savePlainEnglish(storage: SettingStore | null, setting: PlainEnglishSetting): void {
  try {
    storage?.setItem(PLAIN_ENGLISH_KEY, JSON.stringify(setting));
  } catch {
    // Nothing to do: the fields keep their values while the window is open.
  }
}

/** This window's storage, or null where there is none. */
export function windowStorage(): SettingStore | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

export interface TranslationNotice {
  text: string;
  /** Shown as a problem: there is no query, or the query has a mistake. */
  problem: boolean;
  /** The query with a caret under its mistake, as the command prints it. */
  pointer: string | null;
}

/** What the box says after a translation: where the query went, or why there is none. */
export function translationNotice(answer: SceneQueryTranslation): TranslationNotice {
  if (answer.problem !== null || answer.query === null) {
    const text = answer.problem ?? "The model server sent no query. Try again, or write the query yourself.";
    return { text, problem: true, pointer: null };
  }
  if (answer.error !== null) {
    return {
      text: `The model's query is in the search box, but it has a mistake. Correct it, then choose Search. ${answer.error.message}`,
      problem: true,
      pointer: answer.error.pointer,
    };
  }
  return {
    text: "The model's query is in the search box. Check it, change it if needed, then choose Search.",
    problem: false,
    pointer: null,
  };
}
