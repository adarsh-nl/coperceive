// SPDX-License-Identifier: Apache-2.0
/**
 * What the Edit boxes card of one scene leaves for the card of the next: whether it is shown,
 * the scene and patch to open from the list of scenes, what was typed and not applied (kept per
 * scene and patch), and the failure of a change whose answer came after its scene was left. It
 * lives while the library is open. No React and no DOM.
 */
import type { AddFields, BoxFields, FieldErrors } from "./annotationEdit";

/** The fields of the selected box: `box` names it and its sample (boxName), and `signature` is
 *  the sample and the whole box as it was drawn when the fields were filled. */
export type Form = { box: string; signature: string; fields: BoxFields; initial: BoxFields; errors: FieldErrors };
/** What a person typed into the card and did not apply. */
export type Typed = { note: string; form: Form | null; adding: AddFields | null };
/** The scene chosen in the list, the patch to open there (null: none) and what to say then.
 *  `suggestedId` fills the field for a new patch; it starts nothing. */
export type Wanted = { sceneId: string; patchId: string | null; said: string; suggestedId: string };

const FIELD_NAMES: Record<keyof BoxFields, string> = {
  cx: "x",
  cy: "y",
  cz: "z",
  length: "length",
  width: "width",
  height: "height",
  yaw: "yaw",
  category: "class",
};

const changedFields = ({ fields, initial }: Form) =>
  (Object.keys(FIELD_NAMES) as (keyof BoxFields)[]).filter((name) => fields[name] !== initial[name]);

/** One box at one sample, whatever its values are; `key` is its edit key. */
export const boxName = (timeUs: number, agentId: string, key: string | null) => JSON.stringify([timeUs, agentId, key]);

/** What to say when the chosen box is the one `form` was typed for but has other values now, so
 *  that its fields were filled again; null when nothing typed was left out. */
export function outdatedText(form: Form | null, box: string, signature: string): string | null {
  if (!form || form.box !== box || form.signature === signature) return null;
  const typed = changedFields(form).map((name) => `${FIELD_NAMES[name]} ${form.fields[name] || "(empty)"}, was ${form.initial[name]}`);
  if (typed.length === 0) return null;
  return `This box changed after you typed here, so the fields show it as it is now. You had typed: ${typed.join("; ")}. Type it again if it still holds.`;
}

/** Whether the server refused a change, so that nothing was written. After any other failure
 *  it can have been written. */
export const isRefused = (status: number) => status >= 400 && status < 500;

/** What to say about a change or a new patch whose answer came after its scene was left. Only
 *  a refusal (4xx) says that nothing was written. */
export function lateText(what: "change" | "start", sceneId: string, patchId: string, { status, message }: { status: number; message: string }): string {
  const refused = isRefused(status);
  if (what === "start") {
    return refused
      ? `Patch ${patchId} was not started in scene ${sceneId}: ${message} Open that scene to try again.`
      : `The app could not confirm that patch ${patchId} was started in scene ${sceneId}: ${message} Open that scene to see whether it lists the patch.`;
  }
  return refused
    ? `A change in scene ${sceneId}, patch ${patchId}, was not written: ${message} Open that scene and its patch to make it again.`
    : `The app could not confirm a change in scene ${sceneId}, patch ${patchId}, which may have been written: ${message} Open that scene and its patch, and check the history before you make it again.`;
}

/** The parts that hold something not applied, or null when there are none. */
export function typedLeft(note: string, form: Form | null, adding: AddFields | null): Typed | null {
  const changed = form !== null && changedFields(form).length > 0;
  if (note.trim() === "" && !changed && adding === null) return null;
  return { note, form: changed ? form : null, adding };
}

/** What is back in the card, in words. */
export function typedText({ note, form, adding }: Typed): string {
  const parts: string[] = [];
  if (form) {
    const [timeUs] = JSON.parse(form.box) as [number];
    parts.push(`the fields of a box at ${timeUs} µs (choose that box again to see what you typed)`);
  }
  if (adding) parts.push("the form of a new box");
  if (note.trim() !== "") parts.push("the note");
  return `What you typed here and did not apply is back: ${parts.join(", ")}.`;
}

const key = (sceneId: string, patchId: string) => JSON.stringify([sceneId, patchId]);

export class CardHandover {
  private wanted: Wanted | null = null;
  private readonly typed = new Map<string, Typed>();
  private said: readonly string[] = [];
  private shown = false;
  private readonly listeners = new Set<() => void>();

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  /** The failures to show, oldest first. */
  readonly notices = (): readonly string[] => this.said;

  /** Whether the person has the card open: false until Show, and as it was left after a change of scene. */
  readonly isShown = (): boolean => this.shown;

  show(shown: boolean): void {
    this.shown = shown;
    this.tell();
  }

  private tell(): void {
    for (const listener of this.listeners) listener();
  }

  private say(said: readonly string[]): void {
    this.said = said;
    this.tell();
  }

  notice(text: string): void {
    this.say([...this.said, text]);
  }

  clearNotices(): void {
    this.say([]);
  }

  want(wanted: Wanted): void {
    this.wanted = wanted;
  }

  /** What was asked to be opened in `sceneId`, once. */
  take(sceneId: string): Wanted | null {
    const { wanted } = this;
    if (wanted?.sceneId !== sceneId) return null;
    this.wanted = null;
    return wanted;
  }

  /** The card of `sceneId` is new on screen: a wish for another scene is over. */
  arrived(sceneId: string): void {
    if (this.wanted?.sceneId !== sceneId) this.wanted = null;
  }

  keepTyped(sceneId: string, patchId: string, typed: Typed | null): void {
    if (typed) this.typed.set(key(sceneId, patchId), typed);
    else this.typed.delete(key(sceneId, patchId));
  }

  takeTyped(sceneId: string, patchId: string): Typed | null {
    const kept = this.typed.get(key(sceneId, patchId)) ?? null;
    this.typed.delete(key(sceneId, patchId));
    return kept;
  }

  /** A change was written after its scene was left: what it was made from is applied. */
  applied(sceneId: string, patchId: string, part: "form" | "adding" | null): void {
    const kept = this.typed.get(key(sceneId, patchId));
    if (!kept) return;
    const form = part === "form" ? null : kept.form;
    this.keepTyped(sceneId, patchId, typedLeft("", form, part === "adding" ? null : kept.adding));
  }
}
