// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { apiBase } from "../api/client";
import { readLibraryBasis, readLibraryScene } from "./annotationApi";
import { CardHandover } from "./cardHandover";
import { SceneRanking } from "./libraryRanking";

/** What the Edit boxes cards of a library share while the page is open. */
export type SceneLibrary = { ranking: SceneRanking; handover: CardHandover };

function create(server: string, shown: boolean): { server: string; library: SceneLibrary } {
  const ranking = new SceneRanking({ scene: readLibraryScene, basis: readLibraryBasis });
  ranking.show(shown);
  return { server, library: { ranking, handover: new CardHandover() } };
}

/**
 * The library's list and hand-over, which outlive the card of one scene. A run stops when the
 * card is not offered any more (`offered` false), because its Stop button is gone with it.
 * Another server is another library with objects of its own: an answer that comes late for a
 * card of the old one goes to the old ones, which nobody shows.
 */
export function useSceneLibrary(offered: boolean, token: string): SceneLibrary {
  const server = `${apiBase()} ${token}`;
  const [held, setHeld] = useState(() => create(server, false));
  if (held.server !== server) setHeld(create(server, held.library.ranking.snapshot().shown));
  const { library } = held;
  // Another program, or the main window, can have changed a patch or prepared a scene again.
  useEffect(() => {
    if (!offered) return;
    const { ranking } = library;
    const check = () => {
      if (ranking.snapshot().shown) void ranking.check(token);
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
