// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { apiBase } from "../api/client";
import { readLibraryBasis, readLibraryScene } from "./annotationApi";
import { CardHandover } from "./cardHandover";
import { SceneRanking } from "./libraryRanking";

/** What the Edit boxes cards of a library share while the page is open. */
export type SceneLibrary = { ranking: SceneRanking; handover: CardHandover };

/** An empty library; the card and its list are open or closed as they were in `before`. */
function create(server: string, before?: SceneLibrary): { server: string; library: SceneLibrary } {
  const ranking = new SceneRanking({ scene: readLibraryScene, basis: readLibraryBasis });
  const handover = new CardHandover();
  if (before) {
    ranking.show(before.ranking.snapshot().shown);
    handover.show(before.handover.isShown());
  }
  return { server, library: { ranking, handover } };
}

/**
 * The library's list and hand-over, which outlive the card of one scene. A run stops when the
 * card is not offered any more (`offered` false), because its Stop button is gone with it.
 * Another server is another library with objects of its own: an answer that comes late for a
 * card of the old one goes to the old ones, which nobody shows.
 */
export function useSceneLibrary(offered: boolean, token: string): SceneLibrary {
  const server = `${apiBase()} ${token}`;
  const [held, setHeld] = useState(() => create(server));
  if (held.server !== server) setHeld(create(server, held.library));
  const { library } = held;
  // Another program, or the main window, can have changed a patch or prepared a scene again.
  useEffect(() => {
    if (!offered) return;
    const { ranking, handover } = library;
    // A closed card asks for nothing; its Show button asks then.
    const check = () => {
      if (handover.isShown() && ranking.snapshot().shown) void ranking.check(token);
    };
    check();
    window.addEventListener("focus", check);
    return () => {
      window.removeEventListener("focus", check);
      ranking.pause();
    };
  }, [library, offered, token]);
  return library;
}
