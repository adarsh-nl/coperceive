// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState } from "react";
import type { ViewLocation } from "../viewer/viewLocation";
import { errorText } from "./errors";
import { IDENTIFIER_INPUT_PROPS } from "./identifierProps";
import { askQueryTranslation, askSceneSearch, type SceneSearchAnswer } from "./local";
import {
  MAX_SENTENCE_INPUT,
  MODEL_SERVER_EXAMPLE,
  PLAIN_ENGLISH_GUIDE_URL,
  loadPlainEnglish,
  savePlainEnglish,
  translationNotice,
  windowStorage,
  type PlainEnglishSetting,
  type SettingStore,
  type TranslationNotice,
} from "./plainEnglish";
import {
  MAX_HITS_SHOWN,
  MAX_QUERY_INPUT,
  NOT_LISTED,
  QUERY_EXAMPLES,
  QUERY_GUIDE_URL,
  buildProgress,
  firstMatchLabel,
  hitTarget,
  indexNotice,
  matchLabel,
  summaryLine,
  type SceneIndexState,
} from "./sceneSearchModel";
import type { LibrarySceneInfo } from "./types";

interface Props {
  /** The library folder. The Library gives this component a new `key` when it changes, so nothing found in another folder is kept. */
  libraryRoot: string;
  /** The scenes the Library lists: a hit opens the row it names. */
  scenes: readonly LibrarySceneInfo[];
  /** The Library's own way to open a scene, with the place to open it at. */
  onOpenScene: (scenePath: string, viewLocation?: ViewLocation) => void;
  /** How an answer is asked for; tests pass their own. */
  ask?: typeof askSceneSearch;
  /** How a sentence in plain English is translated; tests pass their own. */
  translate?: typeof askQueryTranslation;
  /** Where the plain-English setting is kept; tests pass their own. */
  storage?: SettingStore | null;
}

type Failure = { path: string; reason: string };

/**
 * The Library's search box: a query in the scene query language, the scenes and moments
 * that match, and the state of the scene index with a button to build it. A search never
 * builds the index; a build runs in steps, each answered, until nothing is left to read.
 */
export default function SceneSearch({
  libraryRoot,
  scenes,
  onOpenScene,
  ask = askSceneSearch,
  translate = askQueryTranslation,
  storage = windowStorage(),
}: Props) {
  const inputId = useId();
  const labelId = useId();
  const helpId = useId();
  const errorId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const buildRef = useRef<HTMLButtonElement>(null);
  const mounted = useRef(true);
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState<string | null>(null);
  const [answer, setAnswer] = useState<SceneSearchAnswer | null>(null);
  const [index, setIndex] = useState<SceneIndexState | null>(null);
  const [failed, setFailed] = useState<readonly Failure[]>([]);
  const [busy, setBusy] = useState<"search" | "build" | "state" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const sceneCount = scenes.length;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // The state of the index is asked when the box appears and when scenes come or go.
  useEffect(() => {
    let current = true;
    ask("state")
      .then((reply) => {
        if (current) setIndex(reply.index);
      })
      .catch((error: unknown) => {
        if (current) setProblem(errorText(error));
      });
    return () => {
      current = false;
    };
  }, [ask, sceneCount]);

  /** One request with the busy state around it; false when it failed or the box is gone. */
  const during = async (kind: "search" | "build" | "state", work: () => Promise<void>): Promise<boolean> => {
    setBusy(kind);
    setProblem(null);
    try {
      await work();
      return mounted.current;
    } catch (error) {
      if (mounted.current) setProblem(errorText(error));
      return false;
    } finally {
      if (mounted.current) setBusy(null);
    }
  };

  const search = (text: string) =>
    during("search", async () => {
      let reply: SceneSearchAnswer;
      try {
        reply = await ask("search", text);
      } catch (error) {
        // Nothing of an earlier search stays under the problem: it would read as this query's result.
        if (mounted.current) {
          setAnswer(null);
          setSearched(null);
        }
        throw error;
      }
      if (!mounted.current) return;
      setSearched(text);
      setAnswer(reply);
      setIndex(reply.index);
    });

  const build = async () => {
    setFailed([]);
    const finished = await during("build", async () => {
      for (;;) {
        const reply = await ask("build");
        if (!mounted.current) return;
        setIndex(reply.index);
        setFailed(reply.build?.failed ?? []);
        // Each step reads at least one scene while there is more; a step that read none ends the build.
        if (!reply.build?.more || reply.build.indexed === 0) return;
      }
    });
    if (!finished) return;
    // The button goes when the index is current. If the keyboard was on it, it moves to the box.
    const focus = document.activeElement;
    if (!focus || focus === document.body || focus === buildRef.current) inputRef.current?.focus();
    if (searched !== null) await search(searched);
  };

  const check = () =>
    during("state", async () => {
      const reply = await ask("state");
      if (mounted.current) setIndex(reply.index);
    });

  const notice = index ? indexNotice(index) : null;
  const progress = busy === "build" && index ? buildProgress(index, failed.length) : null;
  const result = answer?.result ?? null;
  const error = answer?.error ?? null;
  const notes = answer?.notes ?? [];

  return (
    <section className="c-scene-search">
      <PlainEnglish
        translate={translate}
        storage={storage}
        onQuery={(text) => {
          // The query is shown and can be changed; only Search runs it.
          setQuery(text);
          inputRef.current?.focus();
        }}
      />
      <form
        role="search"
        aria-labelledby={labelId}
        onSubmit={(event) => {
          event.preventDefault();
          if (busy === null) void search(query);
        }}
      >
        <label id={labelId} htmlFor={inputId} className="c-scene-search-label">
          Search scenes
        </label>
        <div className="c-scene-search-row">
          {/* A query is a formal text: no capitals, corrections or completions from the platform. */}
          <input
            {...IDENTIFIER_INPUT_PROPS}
            ref={inputRef}
            id={inputId}
            type="text"
            className="c-scene-search-input c-mono"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            maxLength={MAX_QUERY_INPUT}
            aria-describedby={error ? `${helpId} ${errorId}` : helpId}
            aria-invalid={error ? true : undefined}
          />
          <button type="submit" className="c-secondary" disabled={busy !== null}>
            {busy === "search" ? "Searching…" : "Search"}
          </button>
        </div>
        <p id={helpId} className="c-scene-search-help">
          Find scenes, and the moments in them, that match a query. For example <code>{QUERY_EXAMPLES[0]}</code> or{" "}
          <code>{QUERY_EXAMPLES[1]}</code>.{" "}
          <a href={QUERY_GUIDE_URL} target="_blank" rel="noreferrer">
            How to write a query
          </a>
        </p>
      </form>

      {problem ? (
        <p role="alert" className="c-scene-search-problem">
          {problem}
        </p>
      ) : null}

      {error ? (
        <div id={errorId} role="alert" className="c-scene-search-problem">
          <p>{error.message}</p>
          {/* The query with a caret under the problem, as the command prints it. */}
          <pre className="c-scene-search-pointer">{error.pointer}</pre>
        </div>
      ) : null}

      {answer && !result && !error ? (
        <p role="status" className="c-scene-search-summary">
          Nothing was searched, because the scene index cannot be used yet.
        </p>
      ) : null}

      {notice || progress ? (
        <div className="c-scene-search-notice">
          <p role="status">
            {progress
              ? `Building the scene index: ${progress.done} of ${progress.total} scenes read.`
              : notice?.text}
          </p>
          {progress && progress.total > 0 ? (
            <progress max={progress.total} value={progress.done} aria-label="Scene index build" />
          ) : null}
          {progress || notice?.button ? (
            <button
              ref={buildRef}
              type="button"
              className="c-secondary"
              disabled={busy !== null}
              onClick={() => void (notice?.button?.request === "state" ? check() : build())}
            >
              {progress ? "Building…" : notice?.button?.label}
            </button>
          ) : null}
        </div>
      ) : null}

      {failed.length > 0 ? (
        <div className="c-scene-search-problem">
          <p>
            {failed.length === 1 ? "1 scene" : `${failed.length} scenes`} could not be indexed and cannot be found by a
            search. Check that each folder is complete, then update the index.
          </p>
          <ul>
            {failed.map((row) => (
              <li key={row.path}>
                <span className="c-mono">{row.path}</span>: {row.reason}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {result ? (
        <>
          <p role="status" className="c-scene-search-summary">
            {summaryLine(result)}
          </p>
          {notes.length > 0 ? (
            <ul className="c-scene-search-notes" aria-label="Notes on this result">
              {notes.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          ) : null}
          {result.hits.length > 0 ? (
            <ul className="c-scene-hits" aria-label="Matching scenes">
              {result.hits.slice(0, MAX_HITS_SHOWN).map((hit) => {
                const target = hitTarget(hit, scenes, libraryRoot);
                const facts = (
                  <>
                    <span className="c-mono c-scene-hit-name">{hit.scene_id}</span>
                    <span className="c-scene-hit-path">{hit.path}</span>
                    <span>{matchLabel(hit)}</span>
                    <span>{firstMatchLabel(hit)}</span>
                  </>
                );
                return (
                  <li key={hit.path}>
                    {target ? (
                      <button
                        type="button"
                        className="c-scene-hit"
                        onClick={() => onOpenScene(target.path, target.location)}
                      >
                        {facts}
                        <span className="c-scene-hit-open">Open</span>
                      </button>
                    ) : (
                      <div className="c-scene-hit">
                        {facts}
                        <span>{NOT_LISTED}</span>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

/**
 * The optional plain-English part, above the query box and off by default: a sentence, the
 * address of a language model server on this computer and its model name. Translate asks for
 * a query and puts it into the query box; it never searches.
 */
function PlainEnglish({
  translate,
  storage,
  onQuery,
}: {
  translate: typeof askQueryTranslation;
  storage: SettingStore | null;
  onQuery: (query: string) => void;
}) {
  const sentenceId = useId();
  const endpointId = useId();
  const modelId = useId();
  const helpId = useId();
  const mounted = useRef(true);
  const [setting, setSetting] = useState<PlainEnglishSetting>(() => loadPlainEnglish(storage));
  const [sentence, setSentence] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<TranslationNotice | null>(null);
  // Whether the part is on now, for an answer that arrives later: one that arrives after the
  // user turned the part off is dropped, so it never fills the query box or moves the keyboard.
  const isOn = useRef(setting.on);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const change = (next: Partial<PlainEnglishSetting>) => {
    const merged = { ...setting, ...next };
    isOn.current = merged.on;
    setSetting(merged);
    savePlainEnglish(storage, merged);
  };

  const run = async () => {
    setBusy(true);
    setNotice(null);
    try {
      const answer = await translate(sentence, setting.endpoint.trim(), setting.model.trim());
      if (!mounted.current || !isOn.current) return;
      if (answer.query !== null) onQuery(answer.query);
      setNotice(translationNotice(answer));
    } catch (error) {
      if (mounted.current && isOn.current) setNotice({ text: errorText(error), problem: true, pointer: null });
    } finally {
      if (mounted.current) setBusy(false);
    }
  };

  return (
    <div className="c-scene-translate">
      <button
        type="button"
        className="c-secondary c-scene-translate-toggle"
        aria-pressed={setting.on}
        onClick={() => {
          setNotice(null);
          change({ on: !setting.on });
        }}
      >
        Describe in plain English
      </button>
      {setting.on ? (
        <form
          className="c-scene-translate-form"
          aria-label="Describe in plain English"
          onSubmit={(event) => {
            event.preventDefault();
            if (!busy) void run();
          }}
        >
          <label htmlFor={sentenceId} className="c-scene-search-label">
            Describe the scenes
          </label>
          <div className="c-scene-search-row">
            <input
              id={sentenceId}
              type="text"
              className="c-scene-search-input"
              value={sentence}
              onChange={(event) => setSentence(event.target.value)}
              maxLength={MAX_SENTENCE_INPUT}
              aria-describedby={helpId}
            />
            <button type="submit" className="c-secondary" disabled={busy}>
              {busy ? "Translating…" : "Translate"}
            </button>
          </div>
          <div className="c-scene-search-row">
            <label htmlFor={endpointId}>Model server</label>
            <input
              {...IDENTIFIER_INPUT_PROPS}
              id={endpointId}
              type="text"
              className="c-scene-search-input c-mono c-scene-translate-field"
              value={setting.endpoint}
              onChange={(event) => change({ endpoint: event.target.value })}
              aria-describedby={helpId}
            />
            <label htmlFor={modelId}>Model name, if the server needs one</label>
            <input
              {...IDENTIFIER_INPUT_PROPS}
              id={modelId}
              type="text"
              className="c-scene-search-input c-mono c-scene-translate-field"
              value={setting.model}
              onChange={(event) => change({ model: event.target.value })}
            />
          </div>
          <p id={helpId} className="c-scene-search-help">
            A language model server on this computer turns the sentence into a query. Its address is http://127.0.0.1
            and a port, for example <code>{MODEL_SERVER_EXAMPLE}</code>. It receives the sentence and a description of the
            query language, and nothing about your scenes. The query goes into the box below; nothing is searched until
            you choose Search.{" "}
            <a href={PLAIN_ENGLISH_GUIDE_URL} target="_blank" rel="noreferrer">
              How to set up a local model
            </a>
          </p>
          {notice?.problem ? (
            <div role="alert" className="c-scene-search-problem">
              <p>{notice.text}</p>
              {notice.pointer ? <pre className="c-scene-search-pointer">{notice.pointer}</pre> : null}
            </div>
          ) : null}
          {notice && !notice.problem ? <p role="status">{notice.text}</p> : null}
        </form>
      ) : null}
    </div>
  );
}
