import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { createPortal } from "react-dom";
import BundleBanner from "./BundleBanner";
import { capDevicePixelRatio } from "./dpr";
import { downloadTownMap, onTownMapProgress, isTauriEnvironment } from "../desktop/local";
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";
import { apiBase, authHeaders, errorDetail, requestError, RequestError } from "../api/client";
import {
  classColor,
  defaultAppearance,
  loadAppearance,
  saveAppearance,
  setAllFrustumImages,
  setNoFrustumImages,
  showCameraImage,
  toggleFrustumImages,
  toggleOneFrustumImage,
  type Appearance,
} from "./appearance";
import { AGENT_FALLBACK, AGENT_PALETTE, agentColors, agentInk, agentOrder, type AgentInks } from "./agentPalette";
import { BLOOM_LAYER, createBloom, enableBloom, type BloomRig } from "./bloom";
import CameraStrip, { CameraSplit, loadImage } from "./cameras";
import { createFrameCache, isAbortError, type FrameCache, type FrameSource } from "./cache";
import AnnotationEditPanel from "./AnnotationEditPanel";
import { useAnnotationEditing } from "./annotationEditSetting";
import { useSceneLibrary } from "./sceneLibrary";
import { EyeToggle, IconMoon, IconSun, Menu, Segmented, Slider, SwatchToggle } from "./controls";
import { otherSeenLabel, seenDash, seenKind, type SeenKind } from "./seenBy";
import { effectiveCinemaDrift, useViewerStyle, VIEWER_STYLE_TOKENS, type ViewerStyle } from "./viewerStyle";
import { isViewpoint, startViewpoint, useViewerDefaults } from "./viewerDefaults";
import {
  initialThemeChoice,
  resolveThemeChoice,
  saveThemeChoice,
  subscribeThemeChoice,
  systemPrefersDark,
  type ThemeChoice,
} from "./themeSetting";
import { createImagePlane, disposeImageTextures, FRUSTUM_DEPTH, FRUSTUM_TEXTURE, textureForBitmap } from "./frustumImages";
import { boxCenter, followPick, type PickRecord } from "./inspect";
import { pickFromObject, syncFrustumPicks, syncPicks } from "./picks";
import { MEASURE_HINT_ID, MeasurePanel, MeasureStageNote } from "./MeasurePanel";
import { createMeasureLayer, type MeasureLayer } from "./measureLayer";
import { pickScene } from "./scenePick";
import { MEASURE_IDLE, useMeasure, type MeasureHandlers } from "./useMeasure";
import PayloadPanel from "./PayloadPanel";
import AccuracyBytesPanel from "./AccuracyBytesPanel";
import FailuresPanel from "./FailuresPanel";
import LivePanel from "./LivePanel";
import { growTimes, isLiveScene, LIVE_SCENE_ID, LIVE_SCENE_LABEL, livePredictions, summaryPath } from "./live";
import { useLiveSession } from "./useLiveSession";
import PoseInspector from "./PoseInspector";
import { Inspector, Radar, SceneCard } from "./SidePanel";
import {
  AGENT_COLOUR_NOTE,
  AGENT_COLOUR_OPTIONS,
  SEEN_BY_FIGURE_NOTE,
  VIEWER_AGENT_COLOURS,
  figureColourFields,
  isAgentColourMode,
  type AgentColourMode,
} from "./exportColours";
import ExportDialog from "./ExportDialog";
import {
  getDatasetScenes,
  hasDesktopController,
  openFolderDialog,
  pickSavePath,
  prepareSceneInMainWindow,
  revealInFinder,
  setViewerTitle,
  saveExportedFile,
  updatePersistentState,
} from "../desktop/local";
import { getRevealLabel, getModifierKey } from "../desktop/platform";
import PaperExportPanel from "./PaperExportPanel";
import {
  defaultPaperOptions,
  paperCapsuleReport,
  paperRequestBody,
  paperSavedNote,
  type PaperCapsuleReport,
  type PaperOptions,
} from "./paperExport";
import {
  formatClock,
  indexAfter,
  isEndZone,
  neighborSpeed,
  PLAYBACK_BUFFERING_AFTER_MS,
  shouldClearBufferingOnDraw,
  shouldRunSyncStageRedraw,
  stepDrawnHoldWait,
  stepIndex,
  type Speed,
  type SyncRedrawDeps,
} from "./playback";
import {
  clampLeft,
  clampRight,
  clampStrip,
  DEFAULT_LEFT_PX,
  DEFAULT_RIGHT_PX,
  DEFAULT_STRIP_PX,
  MIN_LEFT_PX,
  MAX_LEFT_PX,
  MIN_RIGHT_PX,
  MAX_RIGHT_PX,
  MIN_STRIP_PX,
  MAX_STRIP_PX,
  RESIZE_STEP_PX,
  RESIZE_STEP_LARGE_PX,
  type LayoutSizes,
} from "./layout";
import {
  buildPredictionObjects,
  disposePredictionGroup,
  STATUS_CHIPS,
  STATUS_WORDS,
  scoreRange,
  type LayerResult,
  type StatusChip,
} from "./predictionLayer";
import PredictionsBlock, { LineSample, UnscoredControls } from "./predictions";
import DisagreementPanel from "./DisagreementPanel";
import FeatureMapsPanel from "./FeatureMapsPanel";
import {
  FUSED,
  buildFeatureMesh,
  createPlanesCache,
  disposeFeatureGroup,
  featureFailure,
  featureIndexPath,
  featureNote,
  featurePlanesPath,
  featureRanges,
  featureSamples,
  featureStop,
  isFeatureIndex,
  pickPlane,
  planeTexels,
  shownChoice,
  type FeatureIndex,
  type PlaneChoice,
} from "./featureMaps";
import FeatureFetchControls from "./FeatureFetchControls";
import { missingPlaneNote } from "./fusionWeights";
import ContributionPanel from "./ContributionPanel";
import { useContribution } from "./useContribution";
import FaultStudioPanel from "./FaultStudioPanel";
import { useFaultStudioSetting } from "./faultStudioSetting";
import type { LoadPoints } from "./useFaultPreview";
import ComparisonPanel from "./ComparisonPanel";
import { useBoxComparison } from "./useBoxComparison";
import { differenceIndex, filterByDifference, splitRows, type Difference } from "./boxComparison";
import { changeBox } from "./contribution";
import {
  buildDisagreementObjects,
  answerForFrame,
  disagreementFailure,
  disagreementMarks,
  disagreementPath,
  isDisagreementView,
  neighbourScored,
  scoredIndices,
  type DisagreementView,
} from "./disagreement";
import PanelState from "../desktop/PanelState";
import { PANEL_DEFINITIONS } from "../desktop/panelStates";
import { sameEvalProtocol } from "../desktop/runPlan";
import { useCameraStripMode } from "./cameraStripSetting";
import { useStreamingSettings } from "./streamingSettings";
import {
  createStreamBuffer,
  percentile,
  rollingMegabytesPerSecond,
  type FrameInfo,
  type StreamBuffer,
  type StreamProgress,
} from "./streamBuffer";
import { imageNote, isMapInfo, lidarNote, mapNoteFor, missingNotes, type MapInfo } from "./emptyState";
import {
  collectWebglDiagnostics,
  copyWebglDiagnostics,
  formatWebglDiagnosticsText,
  formatWebglGraphicsReadout,
  type WebglDiagnostics,
} from "./webglDiagnostics";
import { SPLIT_MAX, SPLIT_MIN } from "./appearance";
import {
  alignSeries,
  defaultOutput,
  followEvalPick,
  gtEvalDetail,
  gtKey,
  isPredictionFrame,
  isPredictionSeries,
  isRunList,
  outputKey,
  summarizeOutput,
  type CooperativeView,
  type EvalPick,
  type PredictionFrame,
  type PredictionRow,
  type PredictionSeries,
  type RunInfo,
  type RunTag,
} from "./predictionTypes";
import { formatHeading, formatSpeed, headingDeg, sparkPaths, speedMps } from "./telemetry";
import Timeline, { type Marker } from "./timeline";
import { camerasFoldCount, initialSampleIndex, neighbourScene, resolveActiveDataset } from "./sceneNav";
import {
  VIEWPOINT_LABELS,
  VIEW_LOCATION_EVENT,
  awaitedSceneNote,
  chooseRuns,
  chooseView,
  formatViewLocation,
  goToViewLocation,
  landInScene,
  parseViewLocation,
  replaceViewLocationHash,
  splitView,
  type PlaceNote,
  type ViewChoice,
  type ViewLocation,
} from "./viewLocation";
import { LINK_COPIED, copyViewLink, linkHint } from "./copyLink";
import {
  agentRole,
  boxesInView,
  compactCount,
  formatDistance,
  scaleBar,
  sweepGaps as findSweepGaps,
} from "./sceneStats";
import { sceneCapabilities, sceneViews, viewpointFor } from "./capabilities";
import {
  cameraKey,
  hasFrustum,
  isPose,
  isSummary,
  type FrameBox,
  type FrameDocument,
  type Pose,
  type SceneSummary,
  type StripCamera,
  agentLabels,
} from "./types";
import {
  applyGoal,
  approachGoal,
  orbitGoal,
  type CameraGoal,
  type Viewpoint,
} from "./viewpoints";
import { PoseLog, agentPose, goalFor, holdNote } from "./viewGoals";

type Stage = {
  points: THREE.Points;
  boxes: THREE.LineSegments;
  mapLines: THREE.LineSegments;
  frustums: THREE.Group;
  agents: THREE.Group;
  camera: THREE.PerspectiveCamera;
  controls: OrbitControls;
  solids: THREE.Group;
  requestRender: () => void;
  renderNow: () => void;
  captureView: (width: number, height: number) => string;
  setTheme: (theme: Appearance["theme"]) => void;
  setBackground: (hex: number) => void;
  bloom: BloomRig;
  labelRenderer: CSS2DRenderer;
  trails: THREE.Group;
  leaders: THREE.Group;
  labels: THREE.Group;
  trailLog: Map<string, Map<number, { x: number; y: number; z: number }>>;
  trailLines: Map<string, THREE.Line>;
  leaderLines: Map<string, THREE.Line>;
  labelNodes: Map<string, CSS2DObject>;
  clearMotion: () => void;
  picks: THREE.Group;
  frustumPicks: THREE.Group;
  images: THREE.Group;
  imagePlanes: Map<string, THREE.Mesh>;
  highlight: THREE.Mesh;
  /** The selected object's name, drawn above its box. */
  pickTag: CSS2DObject;
  /** The measure tool's line, end markers and Tab outline. */
  measure: MeasureLayer;
  /** Prediction wires per status (and per run in compare mode), ADR 0010. */
  predictions: THREE.Group;
  /** Invisible pick meshes for the drawn prediction rows. */
  predictionPicks: THREE.Group;
  /** Agent-disagreement marks; `userData.key` is the "scene|time" they describe, `userData.boxes` the one drawn. */
  disagreement: THREE.Group;
  /** The feature map of the sample on screen; `userData.key` and `userData.boxes` as for `disagreement`. */
  features: THREE.Group;
  /** Agent-contribution marks, keyed like `disagreement`. */
  contribution: THREE.Group;
  /** The fault studio's sent sweeps and pose marks, keyed like `disagreement`. */
  faultPreview: THREE.Group;
  /** Ground-truth wires a shown prediction matched, at 40% opacity. */
  dimmedBoxes: THREE.LineSegments;
  /** Ego-only wires (dashed) and other-agent wires (dotted) when colouring by who sees the box. */
  egoBoxes: THREE.LineSegments;
  otherBoxes: THREE.LineSegments;
  seenEnabled: boolean;
  seenEgo: string | null;
  seenColors: { both: string; ego: string; other: string; unknown: string };
  /** The sample the drawn point cloud and boxes come from; they must always agree. */
  shownTimes: { points: number | null; boxes: number | null };
};

type Drawn = { positions: ArrayLike<number>; anchor: { x: number; y: number; z: number } | null };

/** Which ground-truth wires to dim at which sample; stale for any other sample. */
type Dimmed = { timeUs: number; keys: ReadonlySet<string> };

const PREDICTION_FRAME_LIMIT = 256;

type PredictionCache = {
  clear: () => void;
  /** `scored`: the run is evaluated for the scene. Its rows before that are other ones. */
  load: (sceneId: string, runId: string, compareId: string, timeUs: number, token: string, scored: boolean) => Promise<PredictionFrame>;
};

/** `/predictions/{run}/frame` bodies, the same small LRU and in-flight sharing as the frame cache. */
function createPredictionCache(): PredictionCache {
  const frames = new Map<string, PredictionFrame>();
  const inflight = new Map<string, Promise<PredictionFrame>>();
  return {
    clear() {
      frames.clear();
    },
    load(sceneId, runId, compareId, timeUs, token, scored) {
      const key = `${sceneId}|${runId}|${compareId}|${timeUs}|${scored}`;
      const cached = frames.get(key);
      if (cached) {
        frames.delete(key);
        frames.set(key, cached);
        return Promise.resolve(cached);
      }
      const pending = inflight.get(key);
      if (pending) {
        return pending;
      }
      const promise = (async () => {
        const compare = compareId ? `&compare=${encodeURIComponent(compareId)}` : "";
        const response = await fetch(
          `${apiBase()}/api/scenes/${encodeURIComponent(sceneId)}/predictions/${encodeURIComponent(runId)}/frame?time_us=${timeUs}${compare}`,
          { headers: authHeaders(token) },
        );
        if (!response.ok) {
          throw new Error(await errorDetail(response));
        }
        const body = (await response.json()) as unknown;
        if (!isPredictionFrame(body)) {
          throw new Error("The prediction frame was incomplete.");
        }
        frames.set(key, body);
        while (frames.size > PREDICTION_FRAME_LIMIT) {
          const oldest = frames.keys().next().value;
          if (oldest === undefined) {
            break;
          }
          frames.delete(oldest);
        }
        return body;
      })().finally(() => {
        inflight.delete(key);
      });
      inflight.set(key, promise);
      return promise;
    },
  };
}

/** No class chosen in the model comparison block: every box is drawn. */
const NO_DIFFERENCES: ReadonlySet<Difference> = new Set();

function toggleIn<T>(set: ReadonlySet<T>, item: T): Set<T> {
  const next = new Set(set);
  if (next.has(item)) {
    next.delete(item);
  } else {
    next.add(item);
  }
  return next;
}

const EXPORT_SIZES = [
  { id: "640x360", width: 640, height: 360, label: "640×360" },
  { id: "960x540", width: 960, height: 540, label: "960×540" },
  { id: "1280x720", width: 1280, height: 720, label: "1280×720" },
  { id: "1920x1080", width: 1920, height: 1080, label: "1920×1080" },
] as const;

const EXPORT_FPS = [5, 10, 15, 30] as const;

const VIEWPOINTS: { id: Viewpoint; label: string; shortcut: string }[] = [
  { id: "orbit", label: VIEWPOINT_LABELS.orbit, shortcut: "1" },
  { id: "bird", label: VIEWPOINT_LABELS.bird, shortcut: "2" },
  { id: "chase", label: VIEWPOINT_LABELS.chase, shortcut: "3" },
  { id: "drone", label: VIEWPOINT_LABELS.drone, shortcut: "4" },
  { id: "camera", label: VIEWPOINT_LABELS.camera, shortcut: "5" },
];

/**
 * Prediction runs keep the small fixed horizon (their frames are tiny); the
 * point-cloud/frame stream uses the time-based buffer in `streamBuffer.ts`.
 */
const PREDICTION_PREFETCH_FRAMES = 4;
/**
 * Stream underrun hold threshold before showing "Buffering…" in `tick()`, imported
 * from `./playback` (`PLAYBACK_BUFFERING_AFTER_MS` = 250 ms).
 */
const _PLAYBACK_BUFFERING_AFTER_MS = PLAYBACK_BUFFERING_AFTER_MS;
/**
 * An underrun has to persist this long before playback pauses for the buffer:
 * a single slow frame should hold the clock (the drawn-hold logic above) but not
 * flip Play into Pause and back.
 */
const UNDERRUN_GRACE_MS = 150;
/**
 * After an explicit Play the underrun guard stands down for this long, so a
 * click on Play always gets the current sample drawn before a pause can win.
 */
const PLAY_GRACE_MS = 1000;
/** How often the optional streaming stats line re-reads the cache and frame timings. */
const STREAM_STATS_INTERVAL_MS = 500;

/** The agent's colour for THREE (agentPalette.ts); an agent outside the scene's set is the fallback grey. */
function colorFor(inks: AgentInks, agentId: string): number {
  return agentInk(inks, agentId).hex;
}

function fadingGrid(): THREE.LineSegments {
  const size = 240;
  const divisions = 24;
  const step = size / divisions;
  const half = size / 2;
  const positions: number[] = [];
  for (let index = 0; index <= divisions; index += 1) {
    const place = -half + index * step;
    positions.push(-half, place, 0, half, place, 0, place, -half, 0, place, half, 0);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  const material = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    uniforms: { uColor: { value: new THREE.Color("#3a3a3a") } },
    vertexShader: `
      varying vec3 vWorld;
      void main() {
        vec4 world = modelMatrix * vec4(position, 1.0);
        vWorld = world.xyz;
        gl_Position = projectionMatrix * viewMatrix * world;
      }
    `,
    fragmentShader: `
      uniform vec3 uColor;
      varying vec3 vWorld;
      void main() {
        float depth = distance(cameraPosition, vWorld);
        float fade = smoothstep(150.0, 24.0, depth);
        gl_FragColor = vec4(uColor, fade * 0.55);
      }
    `,
  });
  const lines = new THREE.LineSegments(geometry, material);
  lines.frustumCulled = false;
  return lines;
}

function clampDroneTags(host: HTMLElement) {
  const bounds = host.getBoundingClientRect();
  const pad = 10;
  for (const node of host.querySelectorAll<HTMLElement>(".drone-tag")) {
    node.classList.remove("clamped");
    const box = node.getBoundingClientRect();
    if (box.width === 0 && box.height === 0) {
      continue;
    }
    let dx = 0;
    let dy = 0;
    if (box.left < bounds.left + pad) {
      dx = bounds.left + pad - box.left;
    } else if (box.right > bounds.right - pad) {
      dx = bounds.right - pad - box.right;
    }
    if (box.top < bounds.top + pad) {
      dy = bounds.top + pad - box.top;
    } else if (box.bottom > bounds.bottom - pad) {
      dy = bounds.bottom - pad - box.bottom;
    }
    if (dx !== 0 || dy !== 0) {
      node.style.transform = `${node.style.transform} translate(${dx}px, ${dy}px)`;
      node.classList.add("clamped");
    }
  }
}

function cssColor(value: number): string {
  return `#${value.toString(16).padStart(6, "0")}`;
}

function applyPose(object: THREE.Object3D, pose: Pose) {
  object.position.set(pose.tx, pose.ty, pose.tz);
  object.quaternion.set(pose.qx, pose.qy, pose.qz, pose.qw);
}

function frustumLines(fovY: number, aspect: number, color: number): THREE.LineSegments {
  const depth = FRUSTUM_DEPTH;
  const halfHeight = Math.tan(fovY / 2) * depth;
  const halfWidth = halfHeight * aspect;
  const corners = [
    [-halfWidth, -halfHeight, depth],
    [halfWidth, -halfHeight, depth],
    [halfWidth, halfHeight, depth],
    [-halfWidth, halfHeight, depth],
  ];
  const verts: number[] = [];
  for (let index = 0; index < 4; index += 1) {
    const corner = corners[index] ?? [0, 0, 0];
    const next = corners[(index + 1) % 4] ?? [0, 0, 0];
    verts.push(0, 0, 0, corner[0], corner[1], corner[2], corner[0], corner[1], corner[2], next[0], next[1], next[2]);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(verts, 3));
  return new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color }));
}

function mapGeometry(buffer: ArrayBuffer): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  const view = new DataView(buffer);
  if (buffer.byteLength < 4) {
    geometry.setAttribute("position", new THREE.Float32BufferAttribute([], 3));
    return geometry;
  }
  let offset = 0;
  const count = view.getUint32(offset, true);
  offset += 4;
  const positions: number[] = [];
  const colors: number[] = [];
  const lane = new THREE.Color(0xc6f3dc);
  const edge = new THREE.Color(0xc5d0d8);
  for (let index = 0; index < count; index += 1) {
    if (offset + 8 > buffer.byteLength) {
      break;
    }
    const layer = view.getUint32(offset, true);
    offset += 4;
    const vertices = view.getUint32(offset, true);
    offset += 4;
    const color = layer === 1 ? lane : edge;
    const coords: number[] = [];
    for (let vertex = 0; vertex < vertices; vertex += 1) {
      coords.push(
        view.getFloat32(offset, true),
        view.getFloat32(offset + 4, true),
        view.getFloat32(offset + 8, true),
      );
      offset += 12;
    }
    for (let vertex = 0; vertex + 1 < vertices; vertex += 1) {
      positions.push(
        coords[vertex * 3] ?? 0,
        coords[vertex * 3 + 1] ?? 0,
        coords[vertex * 3 + 2] ?? 0,
        coords[(vertex + 1) * 3] ?? 0,
        coords[(vertex + 1) * 3 + 1] ?? 0,
        coords[(vertex + 1) * 3 + 2] ?? 0,
      );
      colors.push(color.r, color.g, color.b, color.r, color.g, color.b);
    }
  }
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute("color", new THREE.Float32BufferAttribute(colors, 3));
  return geometry;
}

let sceneDrawToken = 0;

function bumpSceneDrawToken(): number {
  sceneDrawToken += 1;
  return sceneDrawToken;
}

function tagObject(object: THREE.Object3D, sceneId: string) {
  object.userData.coperceiveSceneId = sceneId;
  object.userData.coperceiveLoadId = sceneDrawToken;
}

function untagObject(object: THREE.Object3D) {
  delete object.userData.coperceiveSceneId;
  delete object.userData.coperceiveLoadId;
}

function tagDrawn(stage: Stage, sceneId: string) {
  tagObject(stage.points, sceneId);
  tagObject(stage.boxes, sceneId);
  tagObject(stage.dimmedBoxes, sceneId);
  tagObject(stage.mapLines, sceneId);
  for (const group of [stage.frustums, stage.agents, stage.solids, stage.images]) {
    for (const child of group.children) {
      tagObject(child, sceneId);
    }
  }
}

function sceneGraphAudit(stage: Stage | null) {
  if (!stage) {
    return null;
  }
  const tagged: { kind: string; sceneId: string; loadId: number }[] = [];
  const take = (kind: string, object: THREE.Object3D) => {
    const sceneId = object.userData.coperceiveSceneId;
    const loadId = object.userData.coperceiveLoadId;
    if (typeof sceneId !== "string") {
      return;
    }
    tagged.push({ kind, sceneId, loadId: typeof loadId === "number" ? loadId : -1 });
  };
  take("points", stage.points);
  take("boxes", stage.boxes);
  take("dimmedBoxes", stage.dimmedBoxes);
  take("mapLines", stage.mapLines);
  for (const child of stage.frustums.children) {
    take("frustum", child);
  }
  for (const child of stage.agents.children) {
    take("agent", child);
  }
  for (const child of stage.solids.children) {
    take("solid", child);
  }
  for (const child of stage.images.children) {
    take("image", child);
  }
  const pointAttr = stage.points.geometry.getAttribute("position");
  const boxAttr = stage.boxes.geometry.getAttribute("position");
  const dimAttr = stage.dimmedBoxes.geometry.getAttribute("position");
  const points = stage.points.visible && pointAttr ? pointAttr.count : 0;
  const boxes =
    ((stage.boxes.visible && boxAttr ? boxAttr.count : 0) + (stage.dimmedBoxes.visible && dimAttr ? dimAttr.count : 0)) / 24;
  // Where each camera's frustum and image plane are in the world, for the
  // tests that check they follow their agent.
  const worldPosition = (object: THREE.Object3D) => {
    object.updateWorldMatrix(true, false);
    const at = new THREE.Vector3().setFromMatrixPosition(object.matrixWorld);
    return [at.x, at.y, at.z];
  };
  const frustums = stage.frustums.children.map((child) => ({
    key: typeof child.userData.cameraKey === "string" ? child.userData.cameraKey : null,
    position: worldPosition(child),
  }));
  const imagePlanes = [...stage.imagePlanes].map(([key, mesh]) => ({
    key,
    visible: mesh.visible && stage.images.visible,
    position: worldPosition(mesh),
    poseTimeUs: typeof mesh.userData.poseTimeUs === "number" ? mesh.userData.poseTimeUs : null,
    imageTimeUs: typeof mesh.userData.imageTimeUs === "number" ? mesh.userData.imageTimeUs : null,
  }));
  return { token: sceneDrawToken, points, boxes, tagged, frustums, imagePlanes };
}

function clearGroup(group: THREE.Group) {
  // These groups are rebuilt every frame (axes, frustums, solids). Disposing the
  // materials here releases their compiled shader programs, so the next frame
  // recompiles them; on a software/ANGLE WebGL backend that can stall playback for
  // seconds mid-run. Keep the materials cached (the driver program stays warm);
  // only the per-frame geometry is released.
  for (const child of [...group.children]) {
    group.remove(child);
    const object = child as THREE.LineSegments;
    object.geometry?.dispose();
  }
}

function replaceColored(geometry: THREE.BufferGeometry, positions: Float32Array, colors: Float32Array) {
  const current = geometry.getAttribute("position");
  const colored = geometry.getAttribute("color");
  if (
    current instanceof THREE.BufferAttribute &&
    colored instanceof THREE.BufferAttribute &&
    current.array.length === positions.length &&
    colored.array.length === colors.length
  ) {
    (current.array as Float32Array).set(positions);
    (colored.array as Float32Array).set(colors);
    current.needsUpdate = true;
    colored.needsUpdate = true;
  } else {
    geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
    geometry.dispose();
  }
  geometry.setDrawRange(0, positions.length / 3);
  geometry.computeBoundingSphere();
}

function boxShown(box: FrameDocument["boxes"][number], hidden: Record<string, boolean>, appearance: Appearance) {
  if (!appearance.boxes || hidden[box.agent_id]) {
    return false;
  }
  return typeof box.category !== "string" || !appearance.hiddenClasses.includes(box.category);
}

function boxColor(box: FrameDocument["boxes"][number], inks: AgentInks, appearance: Appearance) {
  if (appearance.colorBy === "class" && typeof box.category === "string") {
    return classColor(box.category);
  }
  return colorFor(inks, box.agent_id);
}

/** The key a frame box shares with its `matches.parquet` ground-truth row: track id, else the world centre. */
function frameGtKey(box: FrameBox): string {
  return gtKey(box.agent_id, box.track_id, boxCenter(box));
}

function fillWire(positions: Float32Array, colors: Float32Array, cursor: number, box: FrameBox, color: THREE.Color): number {
  positions.set(box.lines, cursor);
  for (let index = 0; index < box.lines.length; index += 3) {
    colors[cursor + index] = color.r;
    colors[cursor + index + 1] = color.g;
    colors[cursor + index + 2] = color.b;
  }
  return cursor + box.lines.length;
}

function seenWire(stage: Stage, appearance: Appearance, box: FrameBox, frame: FrameDocument): SeenKind | null {
  if (appearance.colorBy !== "seen" || !stage.seenEnabled) return null;
  return seenKind(box, frame.boxes, stage.seenEgo);
}

function paintColor(stage: Stage, appearance: Appearance, box: FrameBox, inks: AgentInks, frame: FrameDocument): THREE.Color {
  const kind = seenWire(stage, appearance, box, frame);
  if (kind) return new THREE.Color(stage.seenColors[kind]);
  return new THREE.Color(boxColor(box, inks, appearance));
}

/** Ground-truth wires and solids. A box in `dimmed` (matched by a shown prediction) goes to the 40% layer.
 *  Seen-by draws ego-only boxes dashed and the other agent's boxes dotted. */
function drawBoxes(
  stage: Stage,
  frame: FrameDocument,
  inks: AgentInks,
  hidden: Record<string, boolean>,
  appearance: Appearance,
  dimmed: Dimmed | null,
) {
  stage.shownTimes.boxes = frame.time_us;
  // Disagreement marks describe one sample's boxes: hidden until they are rebuilt for this one.
  // `userData.boxes` names the sample whose boxes are on screen, for the marks' layer effect.
  const drawnKey = `${frame.scene_id}|${frame.time_us}`;
  stage.disagreement.userData.boxes = drawnKey;
  stage.disagreement.visible = stage.disagreement.userData.key === drawnKey;
  stage.features.userData.boxes = drawnKey;
  stage.features.visible = stage.features.userData.key === drawnKey;
  stage.contribution.userData.boxes = drawnKey;
  stage.contribution.visible = stage.contribution.userData.key === drawnKey;
  stage.faultPreview.userData.boxes = drawnKey;
  stage.faultPreview.visible = stage.faultPreview.userData.key === drawnKey;
  const keys = dimmed && dimmed.timeUs === frame.time_us && dimmed.keys.size > 0 ? dimmed.keys : null;
  const shown = frame.boxes.filter((box) => boxShown(box, hidden, appearance) && Array.isArray(box.lines));
  const dims = shown.map((box) => keys !== null && keys.has(frameGtKey(box)));
  const bucketOf = (box: FrameBox, index: number): "solid" | "dim" | "ego" | "other" => {
    if (dims[index]) return "dim";
    const kind = seenWire(stage, appearance, box, frame);
    const dash = kind ? seenDash(kind) : "solid";
    if (dash === "dashed") return "ego";
    if (dash === "dotted") return "other";
    return "solid";
  };
  const floats = { solid: 0, dim: 0, ego: 0, other: 0 };
  shown.forEach((box, index) => {
    floats[bucketOf(box, index)] += box.lines.length;
  });
  const buffers = {
    solid: { positions: new Float32Array(floats.solid), colors: new Float32Array(floats.solid), cursor: 0 },
    dim: { positions: new Float32Array(floats.dim), colors: new Float32Array(floats.dim), cursor: 0 },
    ego: { positions: new Float32Array(floats.ego), colors: new Float32Array(floats.ego), cursor: 0 },
    other: { positions: new Float32Array(floats.other), colors: new Float32Array(floats.other), cursor: 0 },
  };
  shown.forEach((box, index) => {
    const bucket = buffers[bucketOf(box, index)];
    bucket.cursor = fillWire(bucket.positions, bucket.colors, bucket.cursor, box, paintColor(stage, appearance, box, inks, frame));
  });
  const commit = (line: THREE.LineSegments, positions: Float32Array, colors: Float32Array) => {
    replaceColored(line.geometry, positions, colors);
    line.computeLineDistances();
    line.visible = positions.length > 0;
  };
  commit(stage.boxes, buffers.solid.positions, buffers.solid.colors);
  commit(stage.dimmedBoxes, buffers.dim.positions, buffers.dim.colors);
  commit(stage.egoBoxes, buffers.ego.positions, buffers.ego.colors);
  commit(stage.otherBoxes, buffers.other.positions, buffers.other.colors);

  clearGroup(stage.solids);
  if (appearance.boxStyle === "solid") {
    shown.forEach((box, index) => {
      if (!box.pose || !isPose(box.pose) || !Array.isArray(box.size_lwh)) {
        return;
      }
      const [length, width, height] = box.size_lwh;
      if (typeof length !== "number" || typeof width !== "number" || typeof height !== "number") {
        return;
      }
      const mesh = new THREE.Mesh(
        new THREE.BoxGeometry(length, width, height),
        new THREE.MeshBasicMaterial({
          color: paintColor(stage, appearance, box, inks, frame),
          transparent: true,
          opacity: dims[index] ? 0.28 * 0.4 : 0.28,
          depthWrite: false,
        }),
      );
      applyPose(mesh, box.pose);
      stage.solids.add(mesh);
    });
  }
}

/**
 * Pose every camera's image plane for the sample just drawn, in the same draw
 * as its frustum lines: agent pose(t) x camera mount, from the frame document.
 * A plane whose camera has no pose or no image at this sample is hidden, never
 * left where it was. Showing a plane and its texture is the image effect's job
 * (the image may still be on its way); this keeps the pose in step meanwhile.
 */
function poseImagePlanes(stage: Stage, frame: FrameDocument, hidden: Record<string, boolean>) {
  for (const [key, mesh] of stage.imagePlanes) {
    const frustum = frame.frustums.find((item) => cameraKey(item.agent_id, item.sensor_id) === key);
    if (!frustum || !isPose(frustum.pose) || frustum.has_image === false || hidden[frustum.agent_id]) {
      mesh.visible = false;
      continue;
    }
    applyPose(mesh, frustum.pose);
    mesh.userData.poseTimeUs = frame.time_us;
  }
}

/** The scheduler's state before the first fetch; keeps the buffer bar at zero. */
const EMPTY_STREAM_PROGRESS: StreamProgress = {
  sceneId: "",
  index: 0,
  bufferedAheadUs: 0,
  targetUs: 0,
  stalled: false,
  resumable: true,
  readyFrames: 0,
  pending: 0,
  lastNeeded: 0,
  atEnd: true,
};

/** The scheduler only needs the sweeps and cameras a frame document lists. */
function frameInfo(body: FrameDocument): FrameInfo {
  return {
    timeUs: body.time_us,
    pointSensors: body.point_sensors
      .filter((sensor) => sensor.count > 0)
      .map((sensor) => ({ agentId: sensor.agent_id, sensorId: sensor.sensor_id, count: sensor.count })),
    cameras: body.frustums.map((frustum) => ({
      agentId: frustum.agent_id,
      sensorId: frustum.sensor_id,
      hasImage: frustum.has_image !== false,
    })),
  };
}

/** The optional streaming stats line (Settings → Viewer → Show streaming stats). */
type StreamStatsLine = {
  bufferedSeconds: number;
  targetSeconds: number;
  mbPerSecond: number;
  loadP50: number | null;
  loadP95: number | null;
  cacheMegabytes: number;
  readyFrames: number;
  cancelledRequests: number;
};

async function drawFrame(
  stage: Stage,
  frame: FrameDocument,
  types: Map<string, string>,
  inks: AgentInks,
  hidden: Record<string, boolean>,
  appearance: Appearance,
  token: string,
  cache: FrameCache,
  dimmed: () => Dimmed | null,
  stale: () => boolean,
  onPoints?: (ms: number) => void,
  onApplied?: () => void,
): Promise<Drawn | null> {
  let pointCount = 0;
  const sweeps: { xyz: Float32Array; color: THREE.Color }[] = [];
  const pointsStarted = performance.now();
  const activeSensors = frame.point_sensors.filter(
    (sensor) => appearance.points && !hidden[sensor.agent_id] && sensor.count > 0,
  );
  const buffers = await Promise.all(
    activeSensors.map((sensor) =>
      cache.loadPoints(
        frame.scene_id,
        frame.time_us,
        sensor.agent_id,
        sensor.sensor_id,
        token,
      ),
    ),
  );
  if (stale()) {
    (window as unknown as { __LAST_DRAW__?: unknown }).__LAST_DRAW__ = { stale: true, where: "mid-sensor" };
    return null;
  }
  for (let i = 0; i < activeSensors.length; i += 1) {
    const sensor = activeSensors[i]!;
    const xyz = new Float32Array(buffers[i]!);
    pointCount += xyz.length / 3;
    sweeps.push({ xyz, color: new THREE.Color(colorFor(inks, sensor.agent_id)) });
  }
  if (stale()) {
    (window as unknown as { __LAST_DRAW__?: unknown }).__LAST_DRAW__ = { stale: true, where: "post-sensor" };
    return null;
  }
  onPoints?.(performance.now() - pointsStarted);
  const positions = new Float32Array(pointCount * 3);
  const colors = new Float32Array(pointCount * 3);
  let cursor = 0;
  for (const sweep of sweeps) {
    positions.set(sweep.xyz, cursor);
    for (let index = 0; index < sweep.xyz.length; index += 3) {
      colors[cursor + index] = sweep.color.r;
      colors[cursor + index + 1] = sweep.color.g;
      colors[cursor + index + 2] = sweep.color.b;
    }
    cursor += sweep.xyz.length;
  }
  replaceColored(stage.points.geometry, positions, colors);
  // Which agent's sweep each run of merged points came from, for the measure tool's point ends.
  stage.points.userData.sweeps = activeSensors.map((sensor, i) => ({ agentId: sensor.agent_id, points: sweeps[i]!.xyz.length / 3 }));
  stage.points.visible = positions.length > 0;
  stage.shownTimes.points = frame.time_us;
  // From here on this frame is the one on screen; anything that redraws boxes from
  // the latest frame (a prediction layer arriving, a hidden agent) must use it.
  onApplied?.();
  (window as unknown as { __LAST_DRAW__?: unknown }).__LAST_DRAW__ = {
    step: "drawn",
    pointCount,
    positionsLength: positions.length,
    visible: stage.points.visible,
    timeUs: frame.time_us,
    sceneId: frame.scene_id,
  };
  // Read the dim set now, not at call time: the prediction frame for this sample may have arrived while
  // the point buffers were loading.
  drawBoxes(stage, frame, inks, hidden, appearance, dimmed());

  clearGroup(stage.frustums);
  const pickable: { key: string; fovY: number; aspect: number; pose: Pose }[] = [];
  for (const frustum of frame.frustums) {
    if (!appearance.frustums || hidden[frustum.agent_id] || !isPose(frustum.pose)) {
      continue;
    }
    const lines = frustumLines(frustum.fov_y_rad, frustum.aspect, colorFor(inks, frustum.agent_id));
    lines.userData.cameraKey = cameraKey(frustum.agent_id, frustum.sensor_id);
    applyPose(lines, frustum.pose);
    stage.frustums.add(lines);
    pickable.push({
      key: cameraKey(frustum.agent_id, frustum.sensor_id),
      fovY: frustum.fov_y_rad,
      aspect: frustum.aspect,
      pose: frustum.pose,
    });
  }
  syncFrustumPicks(stage.frustumPicks, pickable);
  poseImagePlanes(stage, frame, hidden);

  clearGroup(stage.agents);
  for (const agent of frame.agents) {
    if (!appearance.axes || hidden[agent.agent_id] || !isPose(agent.pose)) {
      continue;
    }
    const axes = new THREE.AxesHelper(2);
    applyPose(axes, agent.pose);
    stage.agents.add(axes);
  }
  const vehicle = agentPose(frame, types, "vehicle");
  tagDrawn(stage, frame.scene_id);
  return {
    positions,
    anchor: vehicle ? { x: vehicle.tx, y: vehicle.ty, z: vehicle.tz } : null,
  };
}

function replaceMap(stage: Stage, buffer: ArrayBuffer) {
  const next = mapGeometry(buffer);
  stage.mapLines.geometry.dispose();
  stage.mapLines.geometry = next;
}

export type FrameRenderStat = {
  at: number;
  index: number;
  /** Frame document (boxes, agents) fetch. */
  load_ms: number;
  /** Point-cloud fetches for the frame, when they finished. */
  points_ms: number | null;
  draw_ms: number;
  render_ms: number;
  frame_hits: number;
  frame_misses: number;
  /** "dropped": a newer sample was chosen before this one's points arrived. */
  result: "applied" | "dropped";
};

/** The viewer log: per-frame timings, bounded. Read it as window.__COPERCEIVE_FRAME_STATS__. */
function recordFrameStat(stat: FrameRenderStat) {
  if (typeof window === "undefined") return;
  const list = window.__COPERCEIVE_FRAME_STATS__ ?? (window.__COPERCEIVE_FRAME_STATS__ = []);
  list.push(stat);
  if (list.length > 1000) list.splice(0, list.length - 1000);
}

function recordFrustumStat(ms: number) {
  if (typeof window === "undefined") return;
  const list = window.__COPERCEIVE_FRUSTUM_STATS__ ?? (window.__COPERCEIVE_FRUSTUM_STATS__ = []);
  list.push(ms);
  if (list.length > 1000) list.splice(0, list.length - 1000);
}

function summarizeMs(values: number[]) {
  if (values.length === 0) return { avg: 0, max: 0 };
  let sum = 0;
  let max = 0;
  for (const v of values) {
    sum += v;
    if (v > max) max = v;
  }
  return {
    avg: Math.round((sum / values.length) * 10) / 10,
    max: Math.round(max * 10) / 10,
  };
}

function summarizePlaybackPerf() {
  if (typeof window === "undefined") return null;
  const stats = window.__COPERCEIVE_FRAME_STATS__ ?? [];
  const frustums = window.__COPERCEIVE_FRUSTUM_STATS__ ?? [];
  const applied = stats.filter((s) => s.result === "applied");
  const dropped = stats.length - applied.length;
  return {
    frames: stats.length,
    applied: applied.length,
    dropped,
    load_ms: summarizeMs(stats.map((s) => s.load_ms)),
    points_ms: summarizeMs(stats.flatMap((s) => (s.points_ms !== null ? [s.points_ms] : []))),
    draw_ms: summarizeMs(stats.map((s) => s.draw_ms)),
    render_ms: summarizeMs(stats.map((s) => s.render_ms)),
    frustum_ms: { count: frustums.length, ...summarizeMs(frustums) },
  };
}

/** Test-only: the points/boxes sample of every rendered frame where either changed. */
function recordShownTimes(times: { points: number | null; boxes: number | null }, pointsVisible: boolean) {
  if (typeof window === "undefined" || !window.__COPERCEIVE_TEST_ENV__) return;
  const list = window.__COPERCEIVE_RENDERED_TIMES__ ?? (window.__COPERCEIVE_RENDERED_TIMES__ = []);
  const points = pointsVisible ? times.points : null;
  const last = list[list.length - 1];
  if (last && last.points === points && last.boxes === times.boxes) return;
  list.push({ at: performance.now(), points, boxes: times.boxes });
  if (list.length > 2000) list.splice(0, list.length - 2000);
}

function syncMotion(
  stage: Stage,
  frame: FrameDocument,
  types: Map<string, string>,
  inks: AgentInks,
  hidden: Record<string, boolean>,
) {
  const alive = new Set<string>();
  for (const agent of frame.agents) {
    if (!isPose(agent.pose)) {
      continue;
    }
    alive.add(agent.agent_id);
    let log = stage.trailLog.get(agent.agent_id);
    if (!log) {
      log = new Map();
      stage.trailLog.set(agent.agent_id, log);
    }
    log.set(frame.time_us, { x: agent.pose.tx, y: agent.pose.ty, z: agent.pose.tz });
    const times = [...log.keys()].sort((a, b) => a - b);
    const positions = new Float32Array(times.length * 3);
    for (let index = 0; index < times.length; index += 1) {
      const point = log.get(times[index] ?? 0);
      if (!point) {
        continue;
      }
      positions[index * 3] = point.x;
      positions[index * 3 + 1] = point.y;
      positions[index * 3 + 2] = point.z;
    }
    let line = stage.trailLines.get(agent.agent_id);
    if (!line) {
      line = new THREE.Line(
        new THREE.BufferGeometry(),
        new THREE.LineBasicMaterial({ color: colorFor(inks, agent.agent_id) }),
      );
      line.frustumCulled = false;
      enableBloom(line);
      stage.trails.add(line);
      stage.trailLines.set(agent.agent_id, line);
    }
    line.geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    line.geometry.computeBoundingSphere();
    const material = line.material;
    if (material instanceof THREE.LineBasicMaterial) {
      material.color.setHex(colorFor(inks, agent.agent_id));
    }
    line.visible = !hidden[agent.agent_id] && times.length > 1;

    const drone = types.get(agent.agent_id) === "uav";
    let leader = stage.leaderLines.get(agent.agent_id);
    if (drone && !leader) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(6), 3));
      leader = new THREE.Line(geometry, new THREE.LineBasicMaterial({ color: colorFor(inks, agent.agent_id) }));
      leader.frustumCulled = false;
      stage.leaders.add(leader);
      stage.leaderLines.set(agent.agent_id, leader);
    }
    if (leader) {
      const leaderMaterial = leader.material;
      if (leaderMaterial instanceof THREE.LineBasicMaterial) {
        leaderMaterial.color.setHex(colorFor(inks, agent.agent_id));
      }
      const attribute = leader.geometry.getAttribute("position");
      if (attribute instanceof THREE.BufferAttribute && attribute.array instanceof Float32Array) {
        const array = attribute.array;
        array[0] = agent.pose.tx;
        array[1] = agent.pose.ty;
        array[2] = agent.pose.tz;
        array[3] = agent.pose.tx;
        array[4] = agent.pose.ty;
        array[5] = 0;
        attribute.needsUpdate = true;
      }
      leader.visible = drone && !hidden[agent.agent_id];
    }
    let label = stage.labelNodes.get(agent.agent_id);
    if (drone && !label) {
      const element = document.createElement("div");
      element.className = "drone-tag num";
      label = new CSS2DObject(element);
      label.center.set(0.5, 1.2);
      stage.labels.add(label);
      stage.labelNodes.set(agent.agent_id, label);
    }
    if (label) {
      label.position.set(agent.pose.tx, agent.pose.ty, agent.pose.tz);
      label.element.style.setProperty("--agent", agentInk(inks, agent.agent_id).css);
      label.element.textContent = `${agent.agent_id}  ${agent.pose.tz.toFixed(1)} m`;
      label.visible = drone && !hidden[agent.agent_id];
    }
  }
  for (const [id, line] of stage.trailLines) {
    if (!alive.has(id)) {
      line.visible = false;
    }
  }
}

export type ClockMark = { ratio: number; label: string };

declare global {
  interface Window {
    __COPERCEIVE_DESKTOP__?: boolean;
    __COPERCEIVE_TEST_IMPORT_SOURCE__?: string;
    __COPERCEIVE_UPDATE_URL__?: string;
    __COPERCEIVE_UPDATE_RESTART__?: boolean;
    __COPERCEIVE_CTRL_PORT__?: number;
    __COPERCEIVE_CTRL_SECRET__?: string;
    __COPERCEIVE_DATA_ROOT__?: string;
    __COPERCEIVE_DATA_BASENAME__?: string;
    __COPERCEIVE_INITIAL_STATE__?: {
      last_scene_id?: string;
      last_sample_index?: number;
      last_timestamp_us?: number;
      last_timestamp_ns?: number;
      last_viewpoint?: string;
      default_viewpoint?: string;
      viewer_point_size?: number;
      theme_override?: string;
      last_theme?: string;
      reopen_last_session?: boolean;
      agent_visibility?: Record<string, boolean>;
      layer_toggles?: {
        points?: boolean;
        boxes?: boolean;
        frustums?: boolean;
        map?: boolean;
        axes?: boolean;
        frustum_images?: boolean;
        frustum_opacity?: number;
        frustum_image_cameras?: string[] | null;
      };
      selected_camera?: string;
      split_view?: boolean;
      panel_collapse?: {
        camera_strip_open?: boolean;
      };
      layout?: {
        left_px?: number;
        right_px?: number;
        strip_px?: number;
      };
      last_loop?: boolean;
      buffer_target_seconds?: number;
      client_memory_limit_bytes?: number;
      show_stream_stats?: boolean;
    };
    __COPERCEIVE_VIEWER_STATE__?: unknown;
    __COPERCEIVE_SHOW_TOAST__?: (text: string, type?: "error" | "info") => void;
    __COPERCEIVE_SET_VIEWPOINT__?: (vp: string) => void;
    __COPERCEIVE_TOGGLE_THEME__?: () => void;
    __COPERCEIVE_TOGGLE_FULLSCREEN__?: () => void;
    __COPERCEIVE_IS_FULLSCREEN__?: () => boolean;
    __COPERCEIVE_LAYOUT_SIZES__?: () => LayoutSizes;
    __COPERCEIVE_RESIZE_PANEL__?: (panel: "left" | "right" | "strip", px: number) => void;
    __COPERCEIVE_PLAYBACK__?: (action: string, value?: number) => void;
    __COPERCEIVE_PLAYBACK_STATE__?: () => {
      playing: boolean;
      loop: boolean;
      frameIndex: number;
      timeUs: number | null;
      samples: number;
    };
    __COPERCEIVE_DATASET_CHANGED__?: (
      origin: string,
      token: string,
      basename: string,
      root: string
    ) => void;
    __COPERCEIVE_DATASET_ERROR__?: (error: string) => void;
    __COPERCEIVE_SCENES__?: () => string[];
    __COPERCEIVE_TEST_ENV__?: boolean;
    __COPERCEIVE_FRAME_STATS__?: FrameRenderStat[];
    __COPERCEIVE_FRUSTUM_STATS__?: number[];
    __COPERCEIVE_PLAYBACK_PERF__?: typeof summarizePlaybackPerf;
    __COPERCEIVE_RENDERED_TIMES__?: { at: number; points: number | null; boxes: number | null }[];
    __COPERCEIVE_CACHE_STATS__?: {
      frame_hits: number;
      frame_misses: number;
      point_hits: number;
      point_misses: number;
      frame_bytes: number;
      point_bytes: number;
      total_bytes: number;
      cancelled: number;
      evicted: number;
      loaded_bytes: number;
    };
    __COPERCEIVE_BUFFER_STATS__?: {
      buffered_seconds: number;
      target_seconds: number;
      buffered_us: number;
      target_us: number;
      stalled: boolean;
      resumable: boolean;
      ready_frames: number;
      pending: number;
      cache_bytes: number;
    };
    __COPERCEIVE_FORCE_MOTION__?: boolean;
    __COPERCEIVE_VIEW_SETTINGS__?: () => {
      sceneId: string;
      viewpoint: string;
      layers: {
        points: boolean;
        boxes: boolean;
        frustums: boolean;
        map: boolean;
        axes: boolean;
        frustumImages: boolean;
      };
      hiddenAgents: Record<string, boolean>;
      hiddenClasses: string[];
    };
    __COPERCEIVE_SCENE_GRAPH__?: () => {
      token: number;
      points: number;
      boxes: number;
      tagged: { kind: string; sceneId: string; loadId: number }[];
      frustums: { key: string | null; position: number[] }[];
      imagePlanes: { key: string; visible: boolean; position: number[]; poseTimeUs: number | null; imageTimeUs: number | null }[];
    } | null;
    __COPERCEIVE_FLUSH_STATE__?: () => Promise<void>;
  }
}

/** `scene=` from `#/viewer?scene=…`: the scene the app asked this viewer to show. */
function hashScene(): string {
  try {
    return parseViewLocation(window.location.hash).scene ?? "";
  } catch {
    return "";
  }
}

function clearStage(stage: Stage) {
  stage.points.geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.points.geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.boxes.geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.boxes.geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.dimmedBoxes.geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.dimmedBoxes.geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.mapLines.geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.mapLines.geometry.setAttribute("color", new THREE.BufferAttribute(new Float32Array(0), 3));
  stage.frustums.clear();
  stage.agents.clear();
  stage.solids.clear();
  stage.picks.clear();
  stage.frustumPicks.clear();
  stage.images.clear();
  stage.imagePlanes.clear();
  stage.predictions.clear();
  stage.predictionPicks.clear();
  disposePredictionGroup(stage.disagreement);
  disposeFeatureGroup(stage.features);
  disposePredictionGroup(stage.contribution);
  disposePredictionGroup(stage.faultPreview);
  stage.clearMotion();
  untagObject(stage.points);
  untagObject(stage.boxes);
  untagObject(stage.dimmedBoxes);
  untagObject(stage.mapLines);
  stage.requestRender();
}

const LOOP_STORAGE_KEY = "coperceive-loop-preference";

function readWebLoopChoice(): boolean | null {
  try {
    const val = localStorage.getItem(LOOP_STORAGE_KEY);
    if (val === "true") return true;
    if (val === "false") return false;
  } catch {
    /* private mode */
  }
  return null;
}

function writeWebLoopChoice(val: boolean) {
  try {
    localStorage.setItem(LOOP_STORAGE_KEY, String(val));
  } catch {
    /* private mode */
  }
}

function postControllerState(body: Record<string, unknown>) {
  if (!isTauriEnvironment() && !hasDesktopController()) {
    return;
  }
  void updatePersistentState(body).catch(() => undefined);
}

function savedLoopChoice(): boolean | null {
  if (typeof window === "undefined") {
    return null;
  }
  const saved = window.__COPERCEIVE_INITIAL_STATE__?.last_loop;
  if (typeof saved === "boolean") {
    return saved;
  }
  // The desktop sidecar origin changes every launch, so localStorage is not
  // the resume record there. The fixed-port web app still uses it.
  if (window.__COPERCEIVE_DESKTOP__ || isTauriEnvironment() || hasDesktopController()) {
    return null;
  }
  return readWebLoopChoice();
}

function initialSavedViewpoint(): Viewpoint {
  // Settings → Viewer → Camera view, else the last used view, else orbit; the
  // scene's capabilities are applied once its summary arrives (viewpointFor).
  const init = typeof window !== "undefined" ? window.__COPERCEIVE_INITIAL_STATE__ : undefined;
  return startViewpoint(init?.default_viewpoint, init?.last_viewpoint);
}

function initialSavedAppearance(): Appearance {
  const base = loadAppearance();
  if (typeof window !== "undefined" && window.__COPERCEIVE_INITIAL_STATE__?.layer_toggles) {
    const lt = window.__COPERCEIVE_INITIAL_STATE__.layer_toggles;
    return {
      ...base,
      points: lt.points ?? base.points,
      boxes: lt.boxes ?? base.boxes,
      frustums: lt.frustums ?? base.frustums,
      map: lt.map ?? base.map,
      axes: lt.axes ?? base.axes,
      frustumImages: lt.frustum_images !== undefined ? lt.frustum_images : base.frustumImages,
      frustumOpacity: typeof lt.frustum_opacity === "number" ? lt.frustum_opacity : base.frustumOpacity,
      frustumImageCameras: lt.frustum_image_cameras !== undefined ? lt.frustum_image_cameras : base.frustumImageCameras,
    };
  }
  return base;
}

export default function Viewer({
  token,
  slot,
  actions,
  poster = false,
  live: liveServer = false,
  scrubTo = null,
  onClock,
  onTheme,
}: {
  token: string;
  /** The server has a live ROS 2 session (`coperceive ros2 live`): it is the first scene of the list. */
  live?: boolean;
  slot: HTMLElement | null;
  actions: HTMLElement | null;
  poster?: boolean;
  scrubTo?: number | null;
  onClock?: (mark: ClockMark) => void;
  onTheme?: (theme: Appearance["theme"]) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const stageRef = useRef<Stage | null>(null);
  const [activeToken, setActiveToken] = useState(() => {
    return token || (typeof sessionStorage !== "undefined" ? sessionStorage.getItem("coperceive-token") ?? "" : "");
  });
  const prevTokenRef = useRef(token);
  useEffect(() => {
    if (token && token !== prevTokenRef.current) {
      prevTokenRef.current = token;
      setActiveToken(token);
    } else if (!activeToken) {
      const stored = typeof sessionStorage !== "undefined" ? sessionStorage.getItem("coperceive-token") ?? "" : "";
      if (stored) setActiveToken(stored);
    }
  }, [token, activeToken]);
  const effectiveToken = activeToken || token;
  // Every agent pose loaded or drawn in this scene: chase holds the chased agent's last
  // one (viewGoals.ts). The frame cache feeds it every frame it fetches, prefetches included.
  const [poseLog] = useState(() => new PoseLog());
  const poseLogRef = useRef(poseLog);
  const cacheRef = useRef<FrameCache>(
    createFrameCache(
      undefined,
      (frame) => poseLog.record(frame),
      (timeUs) => streamBufferRef.current?.forget(timeUs),
    ),
  );
  const [scenes, setScenes] = useState<string[]>([]);
  const [datasetSceneStatuses, setDatasetSceneStatuses] = useState<Record<string, string>>({});
  // Every scene of the open cluster dataset (ready or not), in dataset order.
  const [datasetScenes, setDatasetScenes] = useState<string[]>([]);
  // The cluster dataset's name ("V2XSET train") and server, from the main window.
  const [datasetAbout, setDatasetAbout] = useState<{ label: string; server: string } | null>(null);
  // The agent whose cameras the strip shows and the radar centres on.
  const [focusAgent, setFocusAgent] = useState<string | null>(null);
  // Settings → Viewer → "Camera strip": the filmstrip of every camera, or one agent's.
  const [stripMode, setStripMode] = useCameraStripMode();
  const [boxEditing] = useAnnotationEditing();
  // While Edit boxes has a patch open, frames come from that patch: a new source or a new
  // revision of it drops the cached frames, and the key below makes the sample draw again.
  const [frameSourceKey, setFrameSourceKey] = useState("");
  const changeFrameSource = useCallback((source: FrameSource | null) => {
    cacheRef.current.setFrameSource(source);
    setFrameSourceKey(source ? `${source.sceneId}|${source.patchId}|${source.revision}` : "");
  }, []);
  // "Continue to the next scene automatically" (Settings); off by default.
  const [autoNext, setAutoNext] = useState<boolean>(
    () => Boolean((window.__COPERCEIVE_INITIAL_STATE__ as { auto_next_scene?: boolean } | undefined)?.auto_next_scene),
  );
  const [sceneNotice, setSceneNotice] = useState<{ text: string; next: string | null; prepare: string | null } | null>(null);
  const autoPlayRef = useRef(false);
  // Never trust a restored scene id before the live scene list: it may name a
  // scene that is no longer in this library. The list effect below selects the
  // saved scene only when it exists, otherwise the first current scene (and says
  // so), so restore can never fetch a missing scene and show "not found".
  const [sceneId, setSceneId] = useState<string>("");
  const sceneIdRef = useRef(sceneId);
  sceneIdRef.current = sceneId;
  // Scene navigation over the whole dataset: its order, and which scenes the
  // server can show (the ready ones). A scene asked for before it is listed
  // (just prepared) is chosen once the list is read again.
  const [sceneListRev, setSceneListRev] = useState(0);
  const wantedSceneRef = useRef("");
  const activeDataset = useMemo(
    () =>
      resolveActiveDataset(sceneId, scenes, {
        scenes: datasetScenes,
        about: datasetAbout,
        statuses: datasetSceneStatuses,
      }),
    [sceneId, scenes, datasetScenes, datasetAbout, datasetSceneStatuses],
  );
  const activeDatasetAbout = activeDataset.about;
  const activeDatasetStatuses = activeDataset.statuses;
  const sceneOrder = activeDataset.scenes.length > 0 ? activeDataset.scenes : scenes;
  const readyScenes = useMemo(() => new Set(scenes), [scenes]);
  const navRef = useRef({ order: sceneOrder, ready: readyScenes, autoNext });
  navRef.current = { order: sceneOrder, ready: readyScenes, autoNext };
  const prevScene = neighbourScene(sceneOrder, readyScenes, sceneId, -1).scene;
  const nextScene = neighbourScene(sceneOrder, readyScenes, sceneId, 1).scene;
  const goScene = useCallback((direction: 1 | -1) => {
    const { order, ready } = navRef.current;
    const { scene } = neighbourScene(order, ready, sceneIdRef.current, direction);
    if (scene) {
      setPlaying(false);
      setSceneNotice(null);
      setFrameIndex(0);
      frameRef.current = 0;
      setSceneId(scene);
    }
  }, []);
  const goSceneRef = useRef(goScene);
  goSceneRef.current = goScene;
  // At the end of a scene: a heads-up offering the next one, or (Settings) go on.
  const sceneFinishedRef = useRef<() => void>(() => undefined);
  sceneFinishedRef.current = () => {
    if (isLiveScene(sceneIdRef.current)) return; // its timeline grows on
    const { order, ready, autoNext: continueOn } = navRef.current;
    const { scene, skipped } = neighbourScene(order, ready, sceneIdRef.current, 1);
    const skippedNote = skipped.length > 0 ? `Skipped ${skipped.join(", ")} (not prepared). ` : "";
    if (continueOn && scene) {
      autoPlayRef.current = true;
      setSceneNotice(skipped.length > 0 ? { text: skippedNote.trim(), next: null, prepare: null } : null);
      setFrameIndex(0);
      frameRef.current = 0;
      setSceneId(scene);
      return;
    }
    setSceneNotice({
      text: scene ? "Scene finished" : `Scene finished. ${skippedNote}${skipped.length > 0 ? "" : "This is the last scene."}`.trim(),
      next: scene,
      prepare: scene ? null : (skipped[0] ?? null),
    });
  };
  const [summary, setSummary] = useState<SceneSummary | null>(null);
  const [frameIndex, setFrameIndex] = useState(0);
  const [hidden, setHidden] = useState<Record<string, boolean>>(() => {
    if (typeof window !== "undefined" && window.__COPERCEIVE_INITIAL_STATE__?.agent_visibility) {
      return window.__COPERCEIVE_INITIAL_STATE__.agent_visibility;
    }
    return {};
  });
  const [status, setStatus] = useState("Choose a scene under the server root.");
  const [mapNote, setMapNote] = useState("");
  const [webglDiag, setWebglDiag] = useState<WebglDiagnostics | null>(null);
  const [webglCopied, setWebglCopied] = useState(false);
  const [mapInfoFor, setMapInfoFor] = useState<{ sceneId: string; info: MapInfo | null } | null>(null);
  const [mapInstall, setMapInstall] = useState<{
    busy: boolean;
    percent: number;
    message: string;
    error: string;
  } | null>(null);
  const [paperOptions, setPaperOptions] = useState<PaperOptions>(defaultPaperOptions);
  const [paperAddressProblem, setPaperAddressProblem] = useState("");
  const [paperCapsules, setPaperCapsules] = useState<PaperCapsuleReport | null>(null);
  const [exportNote, setExportNote] = useState("");
  const [exportSource, setExportSource] = useState("view");
  const [exportFormat, setExportFormat] = useState<"mp4" | "gif" | "png">("mp4");
  const [exportFps, setExportFps] = useState(10);
  const [exportSize, setExportSize] = useState<string>("960x540");
  const [exportStart, setExportStart] = useState(1);
  const [exportEnd, setExportEnd] = useState(10);
  const [exporting, setExporting] = useState(false);
  const [plotFormat, setPlotFormat] = useState<"png" | "svg">("png");
  // How the bird's-eye and camera-overlay figures colour agents; starts in the viewer's mode.
  const [plotColours, setPlotColours] = useState<AgentColourMode>(VIEWER_AGENT_COLOURS);
  const [plotNote, setPlotNote] = useState("");
  const [plotUrl, setPlotUrl] = useState<string | null>(null);
  const [plotAlt, setPlotAlt] = useState("Bird's-eye plot");
  const [plotting, setPlotting] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [lastSavedPath, setLastSavedPath] = useState<string | null>(null);

  useEffect(() => {
    const onSceneStatuses = (event: Event) => {
      const custom = event as CustomEvent<{ statuses?: Record<string, string> }>;
      if (custom.detail?.statuses) {
        setDatasetSceneStatuses(custom.detail.statuses);
      }
    };
    window.addEventListener("coperceive-dataset-scene-statuses", onSceneStatuses);
    return () => window.removeEventListener("coperceive-dataset-scene-statuses", onSceneStatuses);
  }, []);

  // A cluster dataset's viewer: every scene with its state (from the main
  // window's dataset view) and the Slurm job serving it, via viewer-bridge IPC (or test controller).
  useEffect(() => {
    if (!isTauriEnvironment() && !hasDesktopController()) {
      return;
    }
    let stopped = false;
    const pollScenes = async () => {
      try {
        const dataset = await getDatasetScenes();
        if (stopped) return;
        if (!dataset) {
          setDatasetScenes([]);
          setDatasetAbout(null);
          setDatasetSceneStatuses({});
          return;
        }
        setDatasetScenes(dataset.scenes.map((scene) => scene.scene_id));
        setDatasetAbout(
          dataset.label || dataset.server ? { label: dataset.label ?? "", server: dataset.server ?? "" } : null,
        );
        setDatasetSceneStatuses(Object.fromEntries(dataset.scenes.map((scene) => [scene.scene_id, scene.state])));
      } catch {
        // No controller answer: keep what we have.
      }
    };
    void pollScenes();
    const scenesTimer = window.setInterval(() => void pollScenes(), 5000);
    return () => {
      stopped = true;
      window.clearInterval(scenesTimer);
    };
  }, []);

  // The app shows another scene of the same session by changing the hash
  // (`#/viewer?scene=…`): no new window.
  useEffect(() => {
    const onHash = () => {
      const asked = poster ? "" : hashScene();
      if (!asked || asked === sceneIdRef.current) return;
      if (navRef.current.ready.has(asked)) {
        setPlaying(false);
        setSceneNotice(null);
        setFrameIndex(0);
        frameRef.current = 0;
        setSceneId(asked);
      } else {
        wantedSceneRef.current = asked;
        setSceneListRev((rev) => rev + 1);
      }
    };
    window.addEventListener("hashchange", onHash);
    window.addEventListener(VIEW_LOCATION_EVENT, onHash);
    return () => {
      window.removeEventListener("hashchange", onHash);
      window.removeEventListener(VIEW_LOCATION_EVENT, onHash);
    };
  }, [poster]);

  // A scene the dataset view now reports ready but this list lacks: read the list again.
  const missingReady = Object.entries(datasetSceneStatuses)
    .filter(([id, state]) => state === "ready" && !readyScenes.has(id))
    .map(([id]) => id)
    .sort()
    .join(",");
  useEffect(() => {
    if (missingReady) setSceneListRev((rev) => rev + 1);
  }, [missingReady]);

  // The window title follows the scene shown (it kept a previous dataset's name).
  useEffect(() => {
    if (sceneId) void setViewerTitle(sceneId).catch(() => undefined);
  }, [sceneId]);

  // "Continue to the next scene automatically": play the next scene from its start.
  useEffect(() => {
    if (autoPlayRef.current && summary && summary.scene_id === sceneId) {
      autoPlayRef.current = false;
      setFrameIndex(0);
      setPlaying(true);
    }
  }, [summary, sceneId]);

  useEffect(() => {
    if (!sceneNotice) return;
    const timer = window.setTimeout(() => setSceneNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [sceneNotice]);

  useEffect(() => {
    const onAutoNext = (event: Event) => {
      setAutoNext(Boolean((event as CustomEvent<boolean>).detail));
    };
    window.addEventListener("coperceive-auto-next-scene", onAutoNext);
    return () => window.removeEventListener("coperceive-auto-next-scene", onAutoNext);
  }, []);
  const [series, setSeries] = useState<{
    points: number[];
    speeds: number[];
    boxes: number[];
    agentSpeed: Record<string, number[]>;
    markers: Marker[];
    /** Lidar sensors with points at each sample, for the sweep-gap markers. */
    sweeps: number[];
  }>({ points: [], speeds: [], boxes: [], agentSpeed: {}, markers: [], sweeps: [] });
  const [liveSpeed, setLiveSpeed] = useState<Record<string, number>>({});
  const [appearance, setAppearance] = useState<Appearance>(initialSavedAppearance);
  const appearanceRef = useRef(appearance);
  appearanceRef.current = appearance;

  const [layout, setLayout] = useState<LayoutSizes>(() => {
    const init = (window as unknown as { __COPERCEIVE_INITIAL_STATE__?: { layout?: Partial<LayoutSizes> } })
      .__COPERCEIVE_INITIAL_STATE__?.layout;
    return {
      left_px: clampLeft(init?.left_px ?? DEFAULT_LEFT_PX),
      right_px: clampRight(init?.right_px ?? DEFAULT_RIGHT_PX),
      strip_px: clampStrip(init?.strip_px ?? DEFAULT_STRIP_PX),
    };
  });
  const layoutRef = useRef(layout);
  layoutRef.current = layout;

  const [isFullScreen, setIsFullScreen] = useState(false);
  const isFullScreenRef = useRef(false);
  isFullScreenRef.current = isFullScreen;

  const workspaceRef = useRef<HTMLDivElement>(null);
  const stageDomRef = useRef<HTMLDivElement>(null);
  const dragStartRef = useRef<{
    panel: "left" | "right" | "strip";
    startPos: number;
    startSize: number;
  } | null>(null);
  const resizeRafRef = useRef<number | null>(null);
  const pendingLayoutRef = useRef<Partial<LayoutSizes>>({});

  const userThemeOverrideRef = useRef<boolean>(
    typeof window !== "undefined" && Boolean(window.__COPERCEIVE_INITIAL_STATE__?.theme_override)
  );
  // Settings → Viewer → Theme as last read or chosen; a scene load applies it
  // instead of the theme the window was opened with.
  const themeChoiceRef = useRef<ThemeChoice>(initialThemeChoice());
  useEffect(
    () =>
      subscribeThemeChoice((choice) => {
        themeChoiceRef.current = choice;
        userThemeOverrideRef.current = choice !== "system";
        const next = resolveThemeChoice(choice, systemPrefersDark());
        setAppearance((curr) => (curr.theme === next ? curr : { ...curr, theme: next }));
        onTheme?.(next);
      }),
    [onTheme],
  );
  // Settings → Viewer → Point size and Camera view, kept live.
  const [viewerDefaults] = useViewerDefaults();
  const viewerDefaultsRef = useRef(viewerDefaults);
  useEffect(() => {
    viewerDefaultsRef.current = viewerDefaults;
  }, [viewerDefaults]);
  useEffect(() => {
    // A view whose point size was not chosen in its toolbar follows Settings.
    setAppearance((curr) =>
      curr.pointSizeChosen || curr.pointSize === viewerDefaults.pointSize
        ? curr
        : { ...curr, pointSize: viewerDefaults.pointSize },
    );
  }, [viewerDefaults.pointSize]);

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const handler = (e: MediaQueryListEvent) => {
      if (!userThemeOverrideRef.current) {
        const sys = e.matches ? "dark" : "light";
        setAppearance((curr) => ({ ...curr, theme: sys }));
        onTheme?.(sys);
      }
    };
    mql.addEventListener("change", handler);
    return () => mql.removeEventListener("change", handler);
  }, [onTheme]);
  const [playing, setPlaying] = useState(false);
  const loopChoiceRef = useRef<boolean | null>(savedLoopChoice());
  const [loop, setLoop] = useState<boolean>(() => loopChoiceRef.current ?? true);

  const handleToggleLoop = () => {
    const next = !loopRef.current;
    loopRef.current = next;
    loopChoiceRef.current = next;
    setLoop(next);
    if (isTauriEnvironment() || hasDesktopController()) {
      postControllerState({ loop: next });
    } else {
      writeWebLoopChoice(next);
    }
  };
  const handleToggleLoopRef = useRef(handleToggleLoop);
  handleToggleLoopRef.current = handleToggleLoop;
  const isDesktop = typeof window !== "undefined" && (Boolean(window.__COPERCEIVE_DESKTOP__) || isTauriEnvironment());
  const [dataBasename, setDataBasename] = useState<string>(
    () => (typeof window !== "undefined" && window.__COPERCEIVE_DATA_BASENAME__) || "",
  );
  const [dataRoot, setDataRoot] = useState<string>(
    () => (typeof window !== "undefined" && window.__COPERCEIVE_DATA_ROOT__) || "",
  );
  const [toast, setToast] = useState<{ id: number; text: string; type: "error" | "info" } | null>(null);
  const [datasetError, setDatasetError] = useState<string | null>(null);

  const triggerOpenFolder = () => {
    if (isTauriEnvironment() || hasDesktopController()) {
      void openFolderDialog().catch((e) => {
        console.error("open-dialog error:", e);
      });
    }
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && (e.key === "o" || e.key === "O")) {
        e.preventDefault();
        triggerOpenFolder();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    window.__COPERCEIVE_SHOW_TOAST__ = (text: string, type: "error" | "info" = "info") => {
      setToast({ id: Date.now(), text, type });
    };
    window.__COPERCEIVE_SET_VIEWPOINT__ = (vp: string) => {
      if (vp === "orbit" || vp === "chase" || vp === "drone" || vp === "bird" || vp === "camera") {
        setViewpoint(vp as Viewpoint);
      }
    };
    window.__COPERCEIVE_TOGGLE_THEME__ = () => {
      // The menu's toggle is the toolbar button's: it saves the choice too.
      saveThemeChoice(appearanceRef.current.theme === "dark" ? "light" : "dark");
    };
    window.__COPERCEIVE_TOGGLE_FULLSCREEN__ = () => {
      setIsFullScreen((prev) => !prev);
    };
    window.__COPERCEIVE_IS_FULLSCREEN__ = () => isFullScreenRef.current;
    window.__COPERCEIVE_LAYOUT_SIZES__ = () => layoutRef.current;
    window.__COPERCEIVE_RESIZE_PANEL__ = (panel: "left" | "right" | "strip", px: number) => {
      setLayout((curr) => {
        const next = { ...curr };
        if (panel === "left") next.left_px = clampLeft(px);
        else if (panel === "right") next.right_px = clampRight(px);
        else if (panel === "strip") next.strip_px = clampStrip(px);
        layoutRef.current = next;
        return next;
      });
      void sendStateRef.current();
    };
    window.__COPERCEIVE_DATASET_CHANGED__ = async (
      newOrigin: string,
      newToken: string,
      basename: string,
      root: string,
    ) => {
      (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
        step: "started",
        time: Date.now(),
        newOrigin,
        newTokenPresent: Boolean(newToken),
        basename,
        root,
      };
      if (typeof sessionStorage !== "undefined") {
        sessionStorage.setItem("coperceive-origin", newOrigin);
        sessionStorage.setItem("coperceive-token", newToken);
      }
      setActiveToken(newToken);
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event("coperceive-token-sync"));
      }
      setDataBasename(basename);
      setDataRoot(root);
      setDatasetError(null);
      setDatasetScenes([]);
      setDatasetAbout(null);
      setDatasetSceneStatuses({});
      setPlaying(false);

      bumpSceneDrawToken();
      if (stageRef.current) {
        clearStage(stageRef.current);
      }
      setSummary(null);
      setCameraFrame(null);
      setPick(null);
      setEvalPick(null);
      cacheRef.current.clear();
      predCacheRef.current.clear();

      try {
        const response = await fetch(`${newOrigin}/api/scenes`, {
          headers: authHeaders(newToken),
        });
        if (!response.ok) {
          const detail = await errorDetail(response);
          setStatus(detail);
          (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
            step: "scenes_fetch_failed",
            status: response.status,
            detail,
          };
          return;
        }
        const body = (await response.json()) as unknown;
        if (!Array.isArray(body)) {
          setStatus("The scene list was not a list.");
          (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
            step: "scenes_not_array",
            body,
          };
          return;
        }
        const ids = body.flatMap((item) => {
          if (item && typeof item === "object" && typeof (item as { scene_id?: unknown }).scene_id === "string") {
            return [(item as { scene_id: string }).scene_id];
          }
          return [];
        });
        setScenes(ids);
        if (ids.length >= 1) {
          const nextScene = ids.length === 1 ? ids[0] : (ids.includes(sceneIdRef.current) ? sceneIdRef.current : ids[0]);
          setSceneId(nextScene);
          try {
            const sumResp = await fetch(`${newOrigin}/api/scenes/${encodeURIComponent(nextScene)}`, {
              headers: authHeaders(newToken),
            });
            if (sumResp.ok) {
              const sumBody = (await sumResp.json()) as unknown;
              if (isSummary(sumBody)) {
                setFrameIndex(0);
                setSummary(sumBody);
                setStatus(`${sumBody.scene_id}: ${sumBody.times_us.length} samples, world ${sumBody.world_frame}.`);
                (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
                  step: "success",
                  ids,
                  nextScene,
                  samples: sumBody.times_us.length,
                };
              } else {
                (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
                  step: "isSummary_false",
                  sumBody,
                };
              }
            } else {
              (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
                step: "sumResp_not_ok",
                status: sumResp.status,
              };
            }
          } catch (e) {
            (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
              step: "sumResp_exception",
              error: String(e),
            };
          }
        } else {
          setSceneId("");
          setStatus("No scene directories under the server root.");
          (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
            step: "no_scenes",
            ids,
          };
        }
      } catch (e) {
        setStatus(e instanceof Error ? e.message : "Could not list scenes.");
        (window as unknown as { __LAST_DATASET_CHANGE__?: unknown }).__LAST_DATASET_CHANGE__ = {
          step: "scenes_exception",
          error: String(e),
        };
      }

      setToast({ id: Date.now(), text: `Switched dataset to ${basename}`, type: "info" });
    };

    window.__COPERCEIVE_DATASET_ERROR__ = (msg: string) => {
      setDatasetError(msg);
    };

    return () => {
      if (resizeRafRef.current !== null) {
        window.cancelAnimationFrame(resizeRafRef.current);
        resizeRafRef.current = null;
      }
      delete window.__COPERCEIVE_SHOW_TOAST__;
      delete window.__COPERCEIVE_SET_VIEWPOINT__;
      delete window.__COPERCEIVE_TOGGLE_THEME__;
      delete window.__COPERCEIVE_TOGGLE_FULLSCREEN__;
      delete window.__COPERCEIVE_IS_FULLSCREEN__;
      delete window.__COPERCEIVE_LAYOUT_SIZES__;
      delete window.__COPERCEIVE_RESIZE_PANEL__;
      delete window.__COPERCEIVE_DATASET_CHANGED__;
      delete window.__COPERCEIVE_DATASET_ERROR__;
    };
  }, [onTheme]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(t);
  }, [toast]);
  const [speed, setSpeed] = useState<Speed>(1);
  const [viewpoint, setViewpoint] = useState<Viewpoint>(initialSavedViewpoint);
  const [cameraId, setCameraId] = useState("");
  const [pick, setPick] = useState<PickRecord | null>(null);
  const [cameraFrame, setCameraFrame] = useState<FrameDocument | null>(null);
  const agentTypes = useMemo(
    () => new Map((summary?.agents ?? []).map((agent) => [agent.agent_id, agent.agent_type])),
    [summary],
  );
  // People-facing labels ("Vehicle 1"); the raw agent_id stays the key and the tooltip.
  const agentNames = useMemo(() => agentLabels(summary), [summary]);
  // One colour per agent of the scene's agent set (agentPalette.ts), the same in every frame.
  const agentInks = useMemo(() => agentColors(summary?.agents ?? []), [summary]);
  // The legend names each agent in palette-slot order; past the eighth they share the fallback grey.
  const legendAgents = useMemo(() => agentOrder(summary?.agents ?? []), [summary]);
  const measureAgentIds = useMemo(() => legendAgents.map((agent) => agent.agent_id), [legendAgents]);
  const measureHandlers = useRef<MeasureHandlers>(MEASURE_IDLE);
  const measure = useMeasure({ stageRef, canvasRef, handlersRef: measureHandlers, enabled: !poster, frame: cameraFrame, sceneId: summary?.scene_id ?? "", agentIds: measureAgentIds });
  // Predictions (ADR 0010). Fetched state is keyed by scene and run, so a change of either reads as "not loaded"
  // without a reset; nothing here persists except `appearance.predictionScore`.
  const [runList, setRunList] = useState<{ sceneId: string; runs: RunInfo[]; note: string } | null>(null);
  const [runId, setRunId] = useState("");
  const [compareId, setCompareId] = useState("");
  const [outputChoice, setOutputChoice] = useState("");
  const [hiddenSources, setHiddenSources] = useState<ReadonlySet<string>>(() => new Set());
  const [hiddenStatuses, setHiddenStatuses] = useState<ReadonlySet<StatusChip>>(() => new Set());
  const [cooperative, setCooperative] = useState<ReadonlySet<CooperativeView>>(() => new Set());
  const [predFrame, setPredFrame] = useState<{ sceneId: string; runId: string; compareId: string; frame: PredictionFrame } | null>(null);
  const [predNote, setPredNote] = useState<{ key: string; text: string } | null>(null);
  // What a place asked for through the hash could not show as asked, for the status line
  // (PlaceNote in viewLocation.ts; the place itself is held further down, at wantedPlaceRef).
  const [placeNote, setPlaceNote] = useState<PlaceNote | null>(null);
  const pinPlaceNote = useCallback((scene: string, notes: readonly string[], kind: "sample" | "place" | "runs", index = -1) => {
    if (notes.length === 0) return;
    const said = ` ${[...notes].join(" ")}`;
    setPlaceNote((current) => {
      const kept = current && current.scene === scene ? current : { scene, index: -1, sample: "", place: "", runs: "" };
      return kind === "sample" ? { ...kept, index, sample: said } : { ...kept, [kind]: kept[kind] + said };
    });
  }, []);
  // A choice in the Predictions menus ends what a place said about runs.
  const dropRunNotes = () => setPlaceNote((current) => (current && current.runs ? { ...current, runs: "" } : current));
  const [predSeries, setPredSeries] = useState<{
    sceneId: string;
    runId: string;
    compareId: string;
    series: PredictionSeries | null;
    note: string;
  } | null>(null);
  const [evalPick, setEvalPick] = useState<EvalPick | null>(null);
  // A box chosen in the Edit boxes card takes the place of a clicked prediction, as a click does.
  const choosePick = useCallback((value: PickRecord | null) => {
    setEvalPick(null);
    setPick(value);
  }, [setEvalPick, setPick]);
  // Agent disagreement (GET /api/scenes/{id}/disagreement): off until the user turns it on, and
  // only ever shown for the scene and sample on screen; an answer for another one is ignored.
  const [disagreeOn, setDisagreeOn] = useState(false);
  // Model comparison (GET .../box-comparison): off until asked for; the classes chosen in
  // its table filter the prediction wires of both runs, and the split view is its own switch.
  const [comparisonOn, setComparisonOn] = useState(false);
  const [differencePick, setDifferencePick] = useState<{ pair: string; shown: ReadonlySet<Difference> }>({
    pair: "",
    shown: NO_DIFFERENCES,
  });
  const [splitOn, setSplitOn] = useState(false);
  const [disagree, setDisagree] = useState<{ sceneId: string; timeUs: number; view: DisagreementView | null; note: string } | null>(null);
  const predCacheRef = useRef<PredictionCache>(createPredictionCache());
  const predGen = useRef(0);
  const dimmedRef = useRef<Dimmed | null>(null);
  const onEvalPickRef = useRef<(value: EvalPick | null) => void>(() => undefined);
  const framedScene = useRef("");
  const modeRef = useRef<Viewpoint>(initialSavedViewpoint());
  // The stage's scale bar and extent chip, updated on each draw without a React render.
  const scaleBarRef = useRef<HTMLDivElement>(null);
  const extentRef = useRef<HTMLSpanElement>(null);
  const cameraKeyRef = useRef("");
  const latestRef = useRef<{ frame: FrameDocument; types: Map<string, string>; inks: AgentInks } | null>(null);
  // "scene|time" of the sample whose points and boxes are on screen. Playback waits
  // for it before moving on, so the clock never runs ahead of what is drawn.
  const drawnRef = useRef<string | null>(null);
  const syncRedrawDepsRef = useRef<SyncRedrawDeps | null>(null);
  const [buffering, setBuffering] = useState(false);
  // The time-based stream buffer's last report (samples ready ahead, stall state).
  const [bufferProgress, setBufferProgress] = useState<StreamProgress>(EMPTY_STREAM_PROGRESS);
  // The optional streaming stats line; null unless Settings → Viewer turns it on.
  const [streamStats, setStreamStats] = useState<StreamStatsLine | null>(null);
  const orbitHomeRef = useRef<CameraGoal | null>(null);
  const settleRef = useRef(false);
  // What this scene can show, from its own data (5d): views it cannot use are
  // not offered, and a view that vanishes with a scene change falls back to Orbit.
  const capabilities = useMemo(() => sceneCapabilities(summary), [summary]);
  const capabilitiesRef = useRef(capabilities);
  capabilitiesRef.current = capabilities;
  const shownViewpoints = VIEWPOINTS.filter((item) => capabilities.viewpoints.has(item.id));
  useEffect(() => {
    if (!summary) return;
    const kept = viewpointFor(modeRef.current, capabilities);
    if (kept !== modeRef.current) {
      modeRef.current = kept;
      settleRef.current = true;
      setViewpoint(kept);
    }
  }, [summary, capabilities]);

  const reduceMotionRef = useRef(false);
  const viewerStyle = useViewerStyle();
  const styleRef = useRef<ViewerStyle>(viewerStyle.style);
  const driftRef = useRef(false);
  styleRef.current = viewerStyle.style;
  driftRef.current = effectiveCinemaDrift(viewerStyle.drift, viewerStyle.reducedMotion);
  const styleDistance = useRef(VIEWER_STYLE_TOKENS[viewerStyle.style].distanceScale);
  const lengthRef = useRef(0);
  const loopRef = useRef(loop);
  loopRef.current = loop;
  const frameRef = useRef(0);
  const playingRef = useRef(false);
  playingRef.current = playing;
  const telemetryResumeWaitersRef = useRef<Set<() => void>>(new Set());
  useEffect(() => {
    if (!playing) {
      for (const resolve of telemetryResumeWaitersRef.current) resolve();
      telemetryResumeWaitersRef.current.clear();
    }
  }, [playing]);
  useEffect(() => {
    window.__COPERCEIVE_PLAYBACK_PERF__ = summarizePlaybackPerf;
    return () => {
      delete window.__COPERCEIVE_PLAYBACK_PERF__;
    };
  }, []);
  const summaryRef = useRef(summary);
  summaryRef.current = summary;
  // A place asked for through the hash (#/viewer?scene=…&time_us=…&predictions=…, see
  // viewLocation.ts). Its time waits for the scene's samples; its run, output and compared
  // run wait for the scene's run list. The landing page's poster never follows the hash.
  const wantedPlaceRef = useRef<ViewLocation>(poster ? {} : parseViewLocation(window.location.hash));
  // The scene whose samples are being read ("" when none). A place that arrives meanwhile
  // lands when they do: landed at once, the read would put the playhead back on its own start.
  const readingSceneRef = useRef("");
  // The hash the viewer last read or wrote: the only one the hash keeper below writes over.
  const knownHashRef = useRef(window.location.hash);
  // Counts the places asked for while open: each is applied and has the hash written again.
  const [placeRev, setPlaceRev] = useState(0);
  const chooseWantedRuns = useCallback(
    (scene: string, runs: readonly RunInfo[], selected: string) => {
      const wanted = wantedPlaceRef.current;
      if (wanted.scene !== undefined && wanted.scene !== scene) return;
      // A time still in the place has not landed (its scene is being read): the samples come
      // first, and the run list that is read after them decides the runs.
      if (wanted.timeUs !== undefined) return;
      const choice = chooseRuns(wanted, runs, selected);
      if (!choice) return;
      wantedPlaceRef.current = {};
      setRunId(choice.runId);
      if (choice.outputKey !== undefined) setOutputChoice(choice.outputKey);
      if (choice.compareId !== undefined) setCompareId(choice.compareId);
      pinPlaceNote(scene, choice.notes, "runs");
    },
    [pinPlaceNote],
  );
  // The viewpoint, box colouring and camera a place asked for (chooseView), set as the
  // toolbar and the camera strip set them. Decided with the scene's summary, as its time is.
  const applyView = useCallback((choice: ViewChoice) => {
    const { viewpoint: chosen, colorBy, camera } = choice;
    if (chosen !== undefined) {
      if (chosen === "orbit") settleRef.current = true;
      modeRef.current = chosen;
      setViewpoint(chosen);
    }
    if (camera !== undefined) {
      cameraKeyRef.current = camera;
      setCameraId(camera);
    }
    if (colorBy !== undefined) setAppearance((current) => ({ ...current, colorBy }));
  }, [setViewpoint]);
  // Select the run, output and compared run of the wanted place once the runs of its scene
  // are known (an empty or unreadable list answers too), before the default run is painted.
  useLayoutEffect(() => {
    if (runList) chooseWantedRuns(runList.sceneId, runList.runs, runId);
  }, [runList, runId, placeRev, chooseWantedRuns]);

  // Streaming settings (Settings → Viewer): the buffer target, the client memory
  // limit and the stats line, kept live like the camera strip setting.
  const [streamSettings] = useStreamingSettings();
  const effectiveTokenRef = useRef(effectiveToken);
  effectiveTokenRef.current = effectiveToken;
  const speedRef = useRef<Speed>(speed);
  speedRef.current = speed;
  const streamProgressRef = useRef<StreamProgress>(EMPTY_STREAM_PROGRESS);
  const progressSinkRef = useRef<(progress: StreamProgress) => void>(() => undefined);
  const streamByteSamplesRef = useRef<{ at: number; bytes: number }[]>([]);
  // Bumped when the cache is emptied/shrunk behind the scheduler's back, so its
  // "loaded" model is rebuilt rather than promising samples the cache dropped.
  const cacheEpochRef = useRef(0);
  // Set while playback is paused by an underrun: only the refill (or the user) resumes it.
  const stallPausedRef = useRef(false);
  // Set when the user presses Play during an underrun: their intent beats the guard.
  const stallOverrideRef = useRef(false);
  // The underrun guard stands down for PLAY_GRACE_MS after an explicit Play.
  const playGraceUntilRef = useRef(0);
  const underrunTimerRef = useRef<number | null>(null);
  const streamBufferRef = useRef<StreamBuffer | null>(null);
  if (streamBufferRef.current === null) {
    // The scheduler cannot create React state itself; it reports into this ref,
    // whose sink the effect below installs.
    streamBufferRef.current = createStreamBuffer({
      source: {
        frame: (index, options) => {
          const sum = summaryRef.current;
          const scene = sceneIdRef.current;
          const time = sum?.times_us[index];
          if (!sum || sum.scene_id !== scene || typeof time !== "number") {
            return Promise.reject(
              new DOMException("The scene changed while the frame was loading.", "AbortError"),
            );
          }
          return cacheRef.current
            .loadFrame(scene, time, effectiveTokenRef.current, options)
            .then((body) => frameInfo(body));
        },
        points: (index, sensor, options) => {
          const sum = summaryRef.current;
          const scene = sceneIdRef.current;
          const time = sum?.times_us[index];
          if (!sum || sum.scene_id !== scene || typeof time !== "number") {
            return Promise.reject(
              new DOMException("The scene changed while the points were loading.", "AbortError"),
            );
          }
          return cacheRef.current.loadPoints(
            scene,
            time,
            sensor.agentId,
            sensor.sensorId,
            effectiveTokenRef.current,
            options,
          );
        },
        image: (index, camera) => {
          const sum = summaryRef.current;
          const scene = sceneIdRef.current;
          const time = sum?.times_us[index];
          if (!sum || sum.scene_id !== scene || typeof time !== "number") {
            return Promise.reject(
              new DOMException("The scene changed while the image was loading.", "AbortError"),
            );
          }
          return loadImage(scene, time, camera.agentId, camera.sensorId, effectiveTokenRef.current).then(
            () => undefined,
          );
        },
      },
      onProgress: (progress) => progressSinkRef.current(progress),
    });
  }

  /** Leave the buffering state on purpose: a seek, a step or an explicit pause. */
  const releaseStall = useCallback(() => {
    stallPausedRef.current = false;
    stallOverrideRef.current = false;
    if (underrunTimerRef.current !== null) {
      window.clearTimeout(underrunTimerRef.current);
      underrunTimerRef.current = null;
    }
    setBuffering(false);
  }, []);

  // The hash changed while the viewer is open, or goToViewLocation asked again for the place
  // the hash names. Another scene is opened by the scene handler above and lands on the time
  // when its samples arrive; in the scene shown, the playhead moves now.
  useEffect(() => {
    if (poster) return;
    const onPlace = () => {
      knownHashRef.current = window.location.hash;
      setPlaceNote(null);
      setPlaceRev((rev) => rev + 1);
      const asked = parseViewLocation(window.location.hash);
      // Without a scene, the place is for the scene chosen now.
      const place = asked.scene === undefined && sceneIdRef.current ? { ...asked, scene: sceneIdRef.current } : asked;
      wantedPlaceRef.current = place;
      const shown = summaryRef.current;
      if (!shown || shown.scene_id !== sceneIdRef.current || readingSceneRef.current) return;
      if (place.scene !== undefined && place.scene !== shown.scene_id) {
        if (!navRef.current.ready.has(place.scene)) pinPlaceNote(shown.scene_id, [awaitedSceneNote(place.scene)], "place");
        return;
      }
      const landing = landInScene(place, shown.scene_id, shown.times_us);
      const { view, rest } = splitView(landing.rest);
      wantedPlaceRef.current = rest;
      const looks = chooseView(view, sceneViews(shown));
      applyView(looks);
      pinPlaceNote(shown.scene_id, looks.notes, "place");
      if (landing.index !== null) {
        // A seek like one on the timeline: without leaving an underrun pause first, the
        // refill would start playback again and run on from the sample asked for.
        releaseStall();
        setPlaying(false);
        setFrameIndex(landing.index);
        frameRef.current = landing.index;
      }
      pinPlaceNote(shown.scene_id, landing.notes, "sample", frameRef.current);
    };
    window.addEventListener("hashchange", onPlace);
    window.addEventListener(VIEW_LOCATION_EVENT, onPlace);
    return () => {
      window.removeEventListener("hashchange", onPlace);
      window.removeEventListener(VIEW_LOCATION_EVENT, onPlace);
    };
  }, [poster, pinPlaceNote, releaseStall, applyView]);

  const handleTogglePlay = () => {
    canvasRef.current?.focus();
    const sum = summaryRef.current;
    if (!sum || sum.times_us.length < 2) {
      return;
    }
    if (playingRef.current) {
      // An explicit pause wins over any underrun bookkeeping.
      releaseStall();
      setPlaying(false);
      return;
    }
    if (isEndZone(sum.times_us, frameRef.current)) {
      setFrameIndex(0);
      frameRef.current = 0;
    }
    // Pressing Play during an underrun resumes at once; otherwise a fresh start
    // gets a grace period before the underrun guard may pause it.
    const resumingFromStall = stallPausedRef.current;
    stallPausedRef.current = false;
    stallOverrideRef.current = resumingFromStall;
    if (underrunTimerRef.current !== null) {
      window.clearTimeout(underrunTimerRef.current);
      underrunTimerRef.current = null;
    }
    playGraceUntilRef.current = performance.now() + PLAY_GRACE_MS;
    setBuffering(false);
    setPlaying(true);
  };
  const handleTogglePlayRef = useRef(handleTogglePlay);
  handleTogglePlayRef.current = handleTogglePlay;
  const drawGen = useRef(0);
  const paintWait = useRef<((time: number) => void) | null>(null);
  const onPickRef = useRef<(value: PickRecord | null) => void>(() => undefined);
  onPickRef.current = setPick;
  const onFrustumRef = useRef<(key: string) => void>(() => undefined);
  const cameraKeysRef = useRef<string[]>([]);

  // A memory-limit change evicts entries: the scheduler's loaded set must be
  // rebuilt so it knows which samples the cache still holds.
  useEffect(() => {
    cacheEpochRef.current += 1;
  }, [streamSettings.memoryLimitBytes]);

  // Keep the scheduler in step with the scene, the settings and the playback
  // clock: a new scene starts with a clean loaded set, and a settings change
  // re-plans against the new target or memory limit.
  useEffect(() => {
    const stream = streamBufferRef.current;
    const sum = summary;
    if (!stream || !sum || sum.scene_id !== sceneId) {
      return;
    }
    const time = sum.times_us[Math.min(frameRef.current, sum.times_us.length - 1)];
    cacheRef.current.setMemoryLimit(streamSettings.memoryLimitBytes);
    cacheRef.current.setPlayhead(typeof time === "number" ? time : 0);
    stream.configure({
      sceneId: sum.scene_id,
      epoch: cacheEpochRef.current,
      times: sum.times_us,
      targetSeconds: streamSettings.bufferTargetSeconds,
      speed,
      memoryLimitBytes: streamSettings.memoryLimitBytes,
      sampleBytes: (timeUs) => cacheRef.current.sampleBytes(timeUs),
      bytesPerFrame: cacheRef.current.estimateFrameBytes(),
      // Camera images stay the strip's and split pane's business: they know which
      // thumbnails are on screen, and the 160 px thumbnails are reused from the
      // same download. Prefetching all nine cameras per sample is exactly the
      // bandwidth mistake the strip already fixed (see docs/viewer.md).
      wantsImages: false,
    });
    stream.setIndex(frameRef.current);
    stream.setPlaying(playingRef.current);
  }, [
    summary,
    sceneId,
    speed,
    effectiveToken,
    streamSettings.bufferTargetSeconds,
    streamSettings.memoryLimitBytes,
    appearance.stripOpen,
  ]);

  useEffect(() => {
    const stream = streamBufferRef.current;
    const sum = summary;
    if (!stream || !sum || sum.scene_id !== sceneIdRef.current) {
      return;
    }
    stream.setIndex(frameIndex);
    const time = sum.times_us[Math.min(frameIndex, sum.times_us.length - 1)];
    cacheRef.current.setPlayhead(typeof time === "number" ? time : 0);
  }, [frameIndex, summary, sceneId]);

  useEffect(() => {
    streamBufferRef.current?.setPlaying(playing);
  }, [playing]);

  // A scene change ends any underrun pause from the old scene.
  useEffect(() => {
    stallPausedRef.current = false;
    stallOverrideRef.current = false;
    setBuffering(false);
  }, [sceneId]);

  // The scheduler reports after every fetch; render at most ten times a second
  // (playback re-renders at its own rate; the paused fill is the case that matters).
  useEffect(() => {
    let timer: number | null = null;
    let latest: StreamProgress | null = null;
    let lastShown = "";
    progressSinkRef.current = (progress) => {
      streamProgressRef.current = progress;
      const playbackSeconds = progress.bufferedAheadUs / 1_000_000 / Math.max(0.25, speedRef.current);
      window.__COPERCEIVE_BUFFER_STATS__ = {
        buffered_seconds: playbackSeconds,
        target_seconds: streamSettings.bufferTargetSeconds,
        buffered_us: progress.bufferedAheadUs,
        target_us: progress.targetUs,
        stalled: progress.stalled,
        resumable: progress.resumable,
        ready_frames: progress.readyFrames,
        pending: progress.pending,
        cache_bytes: cacheRef.current.stats.total_bytes,
      };
      // Only re-render when something the buffer bar shows changed: during
      // steady playback the scheduler reports on every request without moving
      // the numbers, and an extra render per report would tax the draw loop.
      const shown = [
        progress.bufferedAheadUs,
        progress.targetUs,
        progress.stalled,
        progress.resumable,
        progress.readyFrames,
        progress.lastNeeded,
        progress.atEnd,
      ].join("|");
      if (shown === lastShown) {
        return;
      }
      lastShown = shown;
      latest = progress;
      if (timer === null) {
        timer = window.setTimeout(() => {
          timer = null;
          if (latest) {
            setBufferProgress(latest);
            latest = null;
          }
        }, 100);
      }
    };
    return () => {
      progressSinkRef.current = () => undefined;
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
      delete window.__COPERCEIVE_BUFFER_STATS__;
    };
  }, [streamSettings.bufferTargetSeconds]);

  // An underrun has to persist for UNDERRUN_GRACE_MS before playback pauses: a
  // single slow frame holds the clock (the existing drawn-hold) without flipping
  // Play into Pause and back. An explicit Play stands the guard down for a moment.
  useEffect(() => {
    const clearTimer = () => {
      if (underrunTimerRef.current !== null) {
        window.clearTimeout(underrunTimerRef.current);
        underrunTimerRef.current = null;
      }
    };
    if (!playing || stallOverrideRef.current || !bufferProgress.stalled) {
      clearTimer();
      return;
    }
    if (underrunTimerRef.current !== null) {
      return;
    }
    const pauseForBuffer = () => {
      underrunTimerRef.current = null;
      if (!playingRef.current || stallOverrideRef.current) {
        return;
      }
      if (!streamProgressRef.current.stalled) {
        return;
      }
      const wait = playGraceUntilRef.current - performance.now();
      if (wait > 0) {
        underrunTimerRef.current = window.setTimeout(pauseForBuffer, wait);
        return;
      }
      stallPausedRef.current = true;
      setBuffering(true);
      setPlaying(false);
    };
    underrunTimerRef.current = window.setTimeout(pauseForBuffer, UNDERRUN_GRACE_MS);
    return clearTimer;
  }, [playing, bufferProgress.stalled]);

  // Resume a stall-pause as soon as a playback second is buffered again. Only a
  // stall-initiated pause is resumed here; a user pause is never overridden.
  useEffect(() => {
    if (playing || !stallPausedRef.current || !bufferProgress.resumable) {
      return;
    }
    stallPausedRef.current = false;
    setBuffering(false);
    setPlaying(true);
  }, [playing, bufferProgress.resumable]);

  // The optional stats line: buffer ahead, a rolling MB/s over recent fetches,
  // and frame-load p50/p95 from the viewer's existing frame-timing log.
  useEffect(() => {
    if (!streamSettings.showStreamStats) {
      setStreamStats(null);
      return;
    }
    let lastLoaded = cacheRef.current.stats.loaded_bytes;
    const sample = () => {
      const now = performance.now();
      const cacheStats = cacheRef.current.stats;
      const bytes = Math.max(0, cacheStats.loaded_bytes - lastLoaded);
      lastLoaded = cacheStats.loaded_bytes;
      streamByteSamplesRef.current.push({ at: now, bytes });
      while (
        streamByteSamplesRef.current.length > 0 &&
        now - (streamByteSamplesRef.current[0]?.at ?? 0) > 2000
      ) {
        streamByteSamplesRef.current.shift();
      }
      const records = (window.__COPERCEIVE_FRAME_STATS__ ?? [])
        .filter((record) => record.result === "applied")
        .slice(-60);
      const loads = records.map((record) => record.load_ms);
      const progress = streamProgressRef.current;
      setStreamStats({
        // The target is playback seconds; the buffer is media time, so divide by speed.
        bufferedSeconds: progress.bufferedAheadUs / 1_000_000 / Math.max(0.25, speedRef.current),
        targetSeconds: streamSettings.bufferTargetSeconds,
        mbPerSecond: rollingMegabytesPerSecond(streamByteSamplesRef.current, now, 2000),
        loadP50: percentile(loads, 0.5),
        loadP95: percentile(loads, 0.95),
        cacheMegabytes: cacheStats.total_bytes / (1024 * 1024),
        readyFrames: progress.readyFrames,
        cancelledRequests: cacheStats.cancelled,
      });
    };
    sample();
    const timer = window.setInterval(sample, STREAM_STATS_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [streamSettings.showStreamStats, streamSettings.bufferTargetSeconds]);

  useEffect(() => {
    onEvalPickRef.current = setEvalPick;
  }, []);

  useEffect(() => {
    lengthRef.current = summary?.times_us.length ?? 0;
    loopRef.current = loop;
    frameRef.current = frameIndex;
    cameraKeyRef.current = cameraId;
    modeRef.current = viewpoint;
  }, [summary, loop, cameraId, viewpoint, frameIndex]);

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = appearance.theme;
    saveAppearance(appearance);
    onTheme?.(appearance.theme);
    const stage = stageRef.current;
    if (!stage) {
      return;
    }
    stage.points.visible = appearance.points;
    stage.boxes.visible = appearance.boxes;
    stage.dimmedBoxes.visible = appearance.boxes;
    stage.frustums.visible = appearance.frustums;
    stage.mapLines.visible = appearance.map;
    stage.agents.visible = appearance.axes;
    stage.solids.visible = appearance.boxes && appearance.boxStyle === "solid";
    const material = stage.points.material;
    if (material instanceof THREE.PointsMaterial) {
      material.size = appearance.pointSize;
    }
    stage.setTheme(appearance.theme);
  }, [appearance, onTheme]);

  useEffect(() => {
    stageRef.current?.requestRender();
  }, [viewpoint, cameraId]);

  useEffect(() => {
    if (!poster || !summary) {
      return;
    }
    setLoop(true);
    setPlaying(true);
  }, [poster, summary]);

  useEffect(() => {
    if (!poster || scrubTo === null || !summary) {
      return;
    }
    const last = Math.max(summary.times_us.length - 1, 0);
    setPlaying(false);
    setFrameIndex(Math.round(Math.min(1, Math.max(0, scrubTo)) * last));
  }, [poster, scrubTo, summary]);

  useEffect(() => {
    if (!poster || !onClock || !summary) {
      return;
    }
    const last = Math.max(summary.times_us.length - 1, 1);
    const time = summary.times_us[Math.min(frameIndex, summary.times_us.length - 1)];
    onClock({ ratio: Math.min(frameIndex, last) / last, label: formatClock(typeof time === "number" ? time : 0) });
  }, [poster, onClock, summary, frameIndex]);

  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const apply = () => {
      reduceMotionRef.current = media.matches;
    };
    apply();
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, []);

  const seenByAvailable = summary?.seen_by?.available === true;
  const seenEgoId = summary?.agents.find((agent) => agent.agent_type === "vehicle")?.agent_id ?? summary?.agents[0]?.agent_id ?? null;
  if (stageRef.current) {
    stageRef.current.seenEnabled = seenByAvailable;
    stageRef.current.seenEgo = seenEgoId;
    stageRef.current.seenColors = VIEWER_STYLE_TOKENS[viewerStyle.style].seen;
  }
  useEffect(() => {
    if (appearance.colorBy === "seen" && !seenByAvailable) {
      setAppearance((current) => ({ ...current, colorBy: "agent" }));
    }
  }, [appearance.colorBy, seenByAvailable]);

  const appliedStyle = useRef<ViewerStyle | null>(null);
  useEffect(() => {
    if (appliedStyle.current === viewerStyle.style) return;
    const previous = appliedStyle.current;
    appliedStyle.current = viewerStyle.style;
    const tokens = VIEWER_STYLE_TOKENS[viewerStyle.style];
    const stage = stageRef.current;
    if (stage) {
      stage.seenColors = tokens.seen;
      stage.setBackground(
        viewerStyle.style === "classic" ? 0x141414 : Number.parseInt(tokens.background.slice(1), 16),
      );
      if (modeRef.current === "orbit" && previous !== null) {
        const offset = stage.camera.position.clone().sub(stage.controls.target);
        const length = offset.length();
        if (length > 1 && styleDistance.current > 0) {
          offset.setLength((length * tokens.distanceScale) / styleDistance.current);
          stage.camera.position.copy(stage.controls.target).add(offset);
          stage.camera.lookAt(stage.controls.target);
        }
        stage.camera.fov = tokens.fov;
        stage.camera.updateProjectionMatrix();
        styleDistance.current = tokens.distanceScale;
        stage.requestRender();
      }
    }
    // A saved Classic layout stays as the user left it. Choosing a style sets its widths.
    if (previous !== null || viewerStyle.style !== "classic") {
      setLayout((current) => ({
        ...current,
        left_px: tokens.leftPx ?? DEFAULT_LEFT_PX,
        right_px: tokens.rightPx ?? DEFAULT_RIGHT_PX,
      }));
    }
  }, [viewerStyle.style]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) {
      return;
    }
    let createdRenderer: THREE.WebGLRenderer | null = null;
    let bloom: BloomRig;
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(
      styleRef.current === "classic" ? 0x141414 : VIEWER_STYLE_TOKENS[styleRef.current].background,
    );
    const camera = new THREE.PerspectiveCamera(55, 1, 0.1, 5000);
    camera.up.set(0, 0, 1);
    camera.position.set(40, -40, 25);
    camera.layers.enable(BLOOM_LAYER);
    try {
      createdRenderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
      bloom = createBloom(createdRenderer, scene, camera);
    } catch (error) {
      createdRenderer?.dispose();
      // No WebGL (blocked, broken GPU driver, VM, or remote desktop): say so in the
      // viewport with diagnostics instead of throwing out of the effect. Stage stays null
      // so non-WebGL panels (frames, camera strip, telemetry, scores) keep working.
      const diag = collectWebglDiagnostics(canvas, error);
      void Promise.resolve().then(() => {
        setWebglDiag(diag);
        setWebglCopied(false);
      });
      return;
    }
    const renderer = createdRenderer;
    const controls = new OrbitControls(camera, canvas);
    controls.target.set(0, 0, 0);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    const shownTimes: Stage["shownTimes"] = { points: null, boxes: null };
    const points = new THREE.Points(
      new THREE.BufferGeometry(),
      new THREE.PointsMaterial({ size: 2, sizeAttenuation: false, vertexColors: true }),
    );
    const boxes = new THREE.LineSegments(
      new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ vertexColors: true }),
    );
    const egoBoxes = new THREE.LineSegments(
      new THREE.BufferGeometry(),
      new THREE.LineDashedMaterial({ vertexColors: true, dashSize: 0.45, gapSize: 0.22 }),
    );
    const otherBoxes = new THREE.LineSegments(
      new THREE.BufferGeometry(),
      new THREE.LineDashedMaterial({ vertexColors: true, dashSize: 0.12, gapSize: 0.16 }),
    );
    enableBloom(points);
    enableBloom(boxes);
    enableBloom(egoBoxes);
    enableBloom(otherBoxes);
    const dimmedBoxes = new THREE.LineSegments(
      new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.4, depthWrite: false }),
    );
    enableBloom(dimmedBoxes);
    dimmedBoxes.renderOrder = 2;
    const predictions = new THREE.Group();
    predictions.renderOrder = 2;
    const predictionPicks = new THREE.Group();
    const disagreement = new THREE.Group();
    const features = new THREE.Group();
    const contribution = new THREE.Group();
    const faultPreview = new THREE.Group();
    const mapLines = new THREE.LineSegments(
      new THREE.BufferGeometry(),
      new THREE.LineBasicMaterial({ vertexColors: true }),
    );
    mapLines.renderOrder = 0;
    points.renderOrder = 1;
    boxes.renderOrder = 2;
    const frustums = new THREE.Group();
    const images = new THREE.Group();
    const imagePlanes = new Map<string, THREE.Mesh>();
    const picks = new THREE.Group();
    const frustumPicks = new THREE.Group();
    const highlight = new THREE.Mesh(
      new THREE.BoxGeometry(1, 1, 1),
      new THREE.MeshBasicMaterial({ color: 0xf4f4ed, wireframe: true }),
    );
    highlight.visible = false;
    highlight.frustumCulled = false;
    const pickTagElement = document.createElement("div");
    pickTagElement.className = "pick-tag num";
    const pickTag = new CSS2DObject(pickTagElement);
    pickTag.center.set(0.5, 1.4);
    pickTag.position.set(0, 0, 0.5);
    pickTag.visible = false;
    highlight.add(pickTag);
    const agents = new THREE.Group();
    const solids = new THREE.Group();
    frustums.renderOrder = 3;
    agents.renderOrder = 4;
    solids.renderOrder = 2;
    const grid = fadingGrid();
    const trails = new THREE.Group();
    const leaders = new THREE.Group();
    const labels = new THREE.Group();
    const labelRenderer = new CSS2DRenderer();
    labelRenderer.domElement.className = "label-layer";
    const labelHost = canvas.parentElement?.querySelector(".label-host");
    if (labelHost) {
      labelHost.appendChild(labelRenderer.domElement);
    }
    const trailLog = new Map<string, Map<number, { x: number; y: number; z: number }>>();
    const trailLines = new Map<string, THREE.Line>();
    const leaderLines = new Map<string, THREE.Line>();
    const labelNodes = new Map<string, CSS2DObject>();
    scene.add(grid, mapLines, points, boxes, egoBoxes, otherBoxes, dimmedBoxes, predictions, disagreement, features, contribution, faultPreview, solids, frustums, images, picks, predictionPicks, frustumPicks, highlight, agents, trails, leaders, labels);
    const measureLayer = createMeasureLayer();
    scene.add(measureLayer.group);
    const clock = new THREE.Clock();
    let frameId = 0;
    let sizedWidth = 0;
    let sizedHeight = 0;
    let sizedRatio = 0;
    let dragging = false;
    let damp = 0;
    const draw = () => {
      frameId = 0;
      recordShownTimes(shownTimes, points.visible);
      const width = canvas.clientWidth || 1;
      const height = canvas.clientHeight || 1;
      const ratio = capDevicePixelRatio(window.devicePixelRatio);
      if (width !== sizedWidth || height !== sizedHeight || ratio !== sizedRatio) {
        renderer.setPixelRatio(ratio);
        renderer.setSize(width, height, false);
        bloom.setSize(width, height, ratio);
        labelRenderer.setSize(width, height);
        sizedWidth = width;
        sizedHeight = height;
        sizedRatio = ratio;
      }
      camera.aspect = width / height;
      const dt = clock.getDelta();
      const mode = modeRef.current;
      const latest = latestRef.current;
      const goal = goalFor(
        mode,
        latest?.frame ?? null,
        latest?.types ?? new Map(),
        cameraKeyRef.current,
        orbitHomeRef.current,
        poseLogRef.current,
      );
      const orbitFree = mode === "orbit" && !settleRef.current;
      let easing = false;
      if (orbitFree) {
        controls.enabled = true;
        controls.enableDamping = true;
        controls.update();
        if (!dragging && damp > 0) {
          damp -= 1;
        }
        const drifting =
          styleRef.current === "cinema" &&
          driftRef.current &&
          !reduceMotionRef.current &&
          playingRef.current &&
          !dragging;
        if (drifting) {
          const offset = camera.position.clone().sub(controls.target);
          offset.applyAxisAngle(new THREE.Vector3(0, 0, 1), dt * 0.05);
          camera.position.copy(controls.target).add(offset);
          camera.lookAt(controls.target);
        }
        easing = dragging || damp > 0 || drifting;
      } else if (goal) {
        controls.enabled = false;
        const arrived = reduceMotionRef.current
          ? (applyGoal(camera, controls.target, goal), true)
          : approachGoal(camera, controls.target, goal, dt);
        if (mode === "orbit" && arrived) {
          applyGoal(camera, controls.target, goal);
          settleRef.current = false;
          controls.enabled = true;
          controls.update();
        }
        easing = !arrived;
      }
      camera.updateProjectionMatrix();
      bloom.render();
      {
        // Metres per pixel at the view's centre (the orbit target); the camera view has none.
        const reach = camera.position.distanceTo(controls.target);
        const perPixel = (2 * reach * Math.tan((camera.fov * Math.PI) / 360)) / height;
        const bar = mode === "camera" ? null : scaleBar(perPixel, 96);
        const barHost = scaleBarRef.current;
        if (barHost) {
          barHost.hidden = bar === null;
          if (bar) {
            barHost.style.setProperty("--bar", `${bar.px.toFixed(1)}px`);
            const text = barHost.querySelector("span");
            if (text) text.textContent = formatDistance(bar.metres);
          }
        }
        const extent = extentRef.current;
        if (extent) {
          extent.textContent = mode === "camera" || !Number.isFinite(perPixel) ? "" : formatDistance(Math.round(perPixel * width));
        }
      }
      labelRenderer.render(scene, camera);
      if (labelHost instanceof HTMLElement) {
        clampDroneTags(labelHost);
      }
      if (easing) {
        requestRender();
      }
    };
    const requestRender = () => {
      if (frameId !== 0) {
        return;
      }
      frameId = window.requestAnimationFrame(draw);
    };
    const renderNow = () => {
      if (frameId !== 0) {
        window.cancelAnimationFrame(frameId);
        frameId = 0;
      }
      draw();
    };
    const onStart = () => {
      dragging = true;
      requestRender();
    };
    const onEnd = () => {
      dragging = false;
      damp = 24;
      requestRender();
    };
    controls.addEventListener("start", onStart);
    controls.addEventListener("end", onEnd);
    let downX = 0;
    let downY = 0;
    const onPointerDown = (event: PointerEvent) => {
      downX = event.clientX;
      downY = event.clientY;
    };
    const onPointerUp = (event: PointerEvent) => {
      if (Math.hypot(event.clientX - downX, event.clientY - downY) > 5) {
        return;
      }
      const rect = canvas.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) {
        return;
      }
      // The one ray-caster and the one pick: selecting and measuring both use this hit.
      const raycaster = new THREE.Raycaster();
      const measuring = measureHandlers.current.measuring();
      const hit = pickScene(raycaster, camera, rect, event.clientX, event.clientY, {
        boxes: [...picks.children, ...predictionPicks.children],
        frustums: measuring ? [] : frustumPicks.children,
        through: modeRef.current === "camera" ? cameraKeyRef.current : null,
        points: measuring ? points : null,
      });
      if (measuring) {
        measureHandlers.current.onHit(hit);
        return;
      }
      if (hit?.kind === "prediction") {
        onPickRef.current(null);
        onEvalPickRef.current(hit.evalPick);
        return;
      }
      if (hit?.kind === "frustum") {
        onFrustumRef.current(hit.cameraKey);
        return;
      }
      onEvalPickRef.current(null);
      onPickRef.current(hit?.kind === "box" ? hit.pick : null);
    };
    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointerup", onPointerUp);
    const resize = new ResizeObserver(requestRender);
    resize.observe(canvas);
    const captureView = (width: number, height: number) => {
      const mode = modeRef.current;
      const latest = latestRef.current;
      const goal = goalFor(
        mode,
        latest?.frame ?? null,
        latest?.types ?? new Map(),
        cameraKeyRef.current,
        orbitHomeRef.current,
        poseLogRef.current,
      );
      if (goal && mode !== "orbit") {
        applyGoal(camera, controls.target, goal);
      }
      renderer.setPixelRatio(1);
      renderer.setSize(width, height, false);
      bloom.setSize(width, height, 1);
      labelRenderer.setSize(width, height);
      camera.aspect = width / Math.max(height, 1);
      camera.updateProjectionMatrix();
      bloom.render();
      const url = canvas.toDataURL("image/png");
      sizedWidth = 0;
      sizedHeight = 0;
      sizedRatio = 0;
      requestRender();
      return url;
    };
    const setTheme = (theme: Appearance["theme"]) => {
      scene.background = new THREE.Color(theme === "light" || theme === "dark" ? 0x141414 : 0x141414);
      requestRender();
    };
    const setBackground = (hex: number) => {
      scene.background = new THREE.Color(hex);
      requestRender();
    };
    const clearMotion = () => {
      trailLog.clear();
      for (const line of trailLines.values()) {
        trails.remove(line);
        line.geometry.dispose();
      }
      trailLines.clear();
      for (const line of leaderLines.values()) {
        leaders.remove(line);
        line.geometry.dispose();
      }
      leaderLines.clear();
      for (const label of labelNodes.values()) {
        labels.remove(label);
        label.element.remove();
      }
      labelNodes.clear();
    };
    stageRef.current = {
      shownTimes,
      points,
      boxes,
      mapLines,
      frustums,
      agents,
      solids,
      camera,
      controls,
      requestRender,
      renderNow,
      captureView,
      setTheme,
      setBackground,
      bloom,
      labelRenderer,
      trails,
      leaders,
      labels,
      trailLog,
      trailLines,
      leaderLines,
      labelNodes,
      clearMotion,
      picks,
      frustumPicks,
      images,
      imagePlanes,
      highlight,
      pickTag,
      measure: measureLayer,
      predictions,
      predictionPicks,
      disagreement,
      features,
      contribution,
      faultPreview,
      dimmedBoxes,
      egoBoxes,
      otherBoxes,
      seenEnabled: false,
      seenEgo: null,
      seenColors: VIEWER_STYLE_TOKENS.classic.seen,
    };
    const isTestOrDesktopEnv =
      typeof window !== "undefined" &&
      (import.meta.env.MODE === "test" || Boolean(window.__COPERCEIVE_TEST_ENV__));
    if (isTestOrDesktopEnv) {
      if (import.meta.env.MODE === "test") {
        (window as unknown as { __COPERCEIVE_STAGE__?: unknown }).__COPERCEIVE_STAGE__ = stageRef.current;
      }
      window.__COPERCEIVE_SCENE_GRAPH__ = () => sceneGraphAudit(stageRef.current);
      (window as unknown as { __COPERCEIVE_SCENE_COUNTS__?: unknown }).__COPERCEIVE_SCENE_COUNTS__ = () => {
        const s = stageRef.current;
        if (!s) return null;
        const pAttr = s.points.geometry.getAttribute("position");
        const pts = s.points.visible && pAttr ? pAttr.count : 0;
        const bAttr = s.boxes.geometry.getAttribute("position");
        const dimAttr = s.dimmedBoxes.geometry.getAttribute("position");
        const bxs = ((s.boxes.visible && bAttr ? bAttr.count : 0) + (s.dimmedBoxes.visible && dimAttr ? dimAttr.count : 0)) / 24;
        const frs = s.frustums.children.length;
        const ags = s.agents.children.length;
        return { points: pts, boxes: bxs, frustums: frs, agents: ags };
      };
    }
    setTheme(appearanceRef.current.theme);
    const pointsMaterial = points.material;
    if (pointsMaterial instanceof THREE.PointsMaterial) {
      pointsMaterial.size = appearanceRef.current.pointSize;
    }
    requestRender();
    return () => {
      if (isTestOrDesktopEnv) {
        if (import.meta.env.MODE === "test") {
          delete (window as unknown as { __COPERCEIVE_STAGE__?: unknown }).__COPERCEIVE_STAGE__;
        }
        delete window.__COPERCEIVE_SCENE_GRAPH__;
        delete (window as unknown as { __COPERCEIVE_SCENE_COUNTS__?: unknown }).__COPERCEIVE_SCENE_COUNTS__;
      }
      resize.disconnect();
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointerup", onPointerUp);
      controls.removeEventListener("start", onStart);
      controls.removeEventListener("end", onEnd);
      disposeImageTextures();
      for (const child of frustumPicks.children) {
        if (child instanceof THREE.Mesh) {
          child.geometry.dispose();
        }
      }
      for (const mesh of imagePlanes.values()) {
        mesh.geometry.dispose();
        if (mesh.material instanceof THREE.Material) {
          mesh.material.dispose();
        }
      }
      window.cancelAnimationFrame(frameId);
      controls.dispose();
      bloom.dispose();
      measureLayer.dispose();
      labelRenderer.domElement.remove();
      grid.geometry.dispose();
      if (grid.material instanceof THREE.Material) {
        grid.material.dispose();
      }
      renderer.dispose();
      points.geometry.dispose();
      boxes.geometry.dispose();
      dimmedBoxes.geometry.dispose();
      disposePredictionGroup(predictions);
      disposePredictionGroup(predictionPicks);
      mapLines.geometry.dispose();
      clearGroup(solids);
      stageRef.current = null;
    };
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target;
      if (target instanceof HTMLElement) {
        const tag = target.tagName;
        if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || target.isContentEditable) {
          return;
        }
        if (tag === "BUTTON" && event.key === " ") {
          return;
        }
      }
      if (event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      if (measureHandlers.current.onKey(event)) {
        return; // M, or Tab and Enter on the canvas while measuring
      }
      if (event.key === " ") {
        event.preventDefault();
        handleTogglePlayRef.current();
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        setPlaying(false);
        const delta = event.key === "ArrowLeft" ? -1 : 1;
        setFrameIndex((current) => stepIndex(current, delta, lengthRef.current, loopRef.current));
      } else if (event.key === "l" || event.key === "L") {
        handleToggleLoopRef.current();
      } else if (event.key === "c" || event.key === "C") {
        setAppearance((current) => ({ ...current, stripOpen: !current.stripOpen }));
      } else if (event.key === "f" || event.key === "F") {
        event.preventDefault();
        setIsFullScreen((prev) => !prev);
      } else if (event.key === "Escape") {
        if (isFullScreenRef.current) {
          event.preventDefault();
          setIsFullScreen(false);
        } else if (measureHandlers.current.onEscape()) {
          event.preventDefault(); // a measurement clears, then measure mode ends, before the split camera closes
        } else {
          setAppearance((current) => (current.splitCamera === null ? current : { ...current, splitCamera: null }));
        }
      } else if (event.key === "[" || event.key === "]") {
        const direction = event.key === "]" ? 1 : -1;
        setSpeed((current) => neighborSpeed(current, direction));
      } else if (event.key === "n" || event.key === "N") {
        goSceneRef.current(1);
      } else if (event.key === "p" || event.key === "P") {
        goSceneRef.current(-1);
      } else if (event.key === "1") {
        chooseViewpoint("orbit");
      } else if (event.key === "2") {
        chooseViewpoint("bird");
      } else if (event.key === "3") {
        chooseViewpoint("chase");
      } else if (event.key === "4") {
        chooseViewpoint("drone");
      } else if (event.key === "5") {
        chooseViewpoint("camera");
      }
    }
    function chooseViewpoint(next: Viewpoint) {
      if (!capabilitiesRef.current.viewpoints.has(next)) {
        return; // this scene has no such view (e.g. Drone without a UAV)
      }
      const resolved = next === "chase" && modeRef.current === "chase" ? "orbit" : next;
      if (resolved === "orbit") {
        settleRef.current = true;
      }
      modeRef.current = resolved;
      setViewpoint(resolved);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!playing || !summary) {
      return;
    }
    const times = summary.times_us;
    if (times.length < 2) {
      return;
    }
    let originIndex = frameRef.current;
    let cursor = originIndex;
    let origin = performance.now();
    let stopped = false;
    let timeoutId = 0;
    let waitingSince: number | null = null;
    const sceneKey = summary.scene_id;

    const tick = () => {
      if (stopped) {
        return;
      }
      if (frameRef.current !== cursor) {
        originIndex = frameRef.current;
        cursor = originIndex;
        origin = performance.now();
      }
      // Hold on a sample until its points and boxes are drawn: never show points
      // from another time than the boxes. Keep the wall clock anchored unless an
      // active stream stall exceeds `_PLAYBACK_BUFFERING_AFTER_MS`.
      if (drawnRef.current !== `${sceneKey}|${times[cursor]}`) {
        const now = performance.now();
        const hold = stepDrawnHoldWait({
          nowMs: now,
          waitingSinceMs: waitingSince,
          stalled: streamProgressRef.current.stalled,
          bufferingAfterMs: _PLAYBACK_BUFFERING_AFTER_MS,
        });
        waitingSince = hold.waitingSinceMs;
        if (hold.showBuffering) {
          setBuffering(true);
        }
        if (hold.resetOrigin) {
          originIndex = cursor;
          origin = now;
        }
        timeoutId = window.setTimeout(tick, 16);
        return;
      }
      waitingSince = null;
      if (shouldClearBufferingOnDraw(stallPausedRef.current)) {
        setBuffering(false);
      }
      let place = indexAfter(times, originIndex, performance.now() - origin, speed, loopRef.current);
      cursor = place.index;
      frameRef.current = place.index;
      setFrameIndex(place.index);
      if (place.done) {
        setPlaying(false);
        sceneFinishedRef.current();
        return;
      }
      // Drawing may have used part of this gap. Land on the sample that
      // matches the clock now, then wait for the next one. The index never
      // runs ahead of elapsed time.
      place = indexAfter(times, originIndex, performance.now() - origin, speed, loopRef.current);
      if (place.index !== frameRef.current) {
        cursor = place.index;
        frameRef.current = place.index;
        setFrameIndex(place.index);
      }
      if (place.done) {
        setPlaying(false);
        sceneFinishedRef.current();
        return;
      }
      timeoutId = window.setTimeout(tick, place.remainMs > 0 ? place.remainMs : 16);
    };

    const first = indexAfter(times, originIndex, 0, speed, loopRef.current);
    timeoutId = window.setTimeout(tick, first.remainMs > 0 ? first.remainMs : 16);
    return () => {
      stopped = true;
      window.clearTimeout(timeoutId);
      // A stall-pause keeps the label: playback did not move because data is late.
      if (!stallPausedRef.current) {
        setBuffering(false);
      }
    };
  }, [playing, summary, speed, loop]);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      const response = await fetch(`${apiBase()}/api/scenes`, {
        headers: authHeaders(activeToken),
        signal: controller.signal,
      });
      if (!response.ok) {
        setStatus(await errorDetail(response));
        return;
      }
      const body = (await response.json()) as unknown;
      if (!Array.isArray(body)) {
        setStatus("The scene list was not a list.");
        return;
      }
      const ids = body.flatMap((item) => {
        if (item && typeof item === "object" && typeof (item as { scene_id?: unknown }).scene_id === "string") {
          return [(item as { scene_id: string }).scene_id];
        }
        return [];
      });
      if (liveServer) ids.unshift(LIVE_SCENE_ID);
      let initialScene = "";
      const saved =
        typeof window !== "undefined"
          ? window.__COPERCEIVE_INITIAL_STATE__?.last_scene_id
          : undefined;
      const asked = poster ? "" : hashScene();
      if (asked && ids.includes(asked)) {
        initialScene = asked;
      } else if (saved && ids.includes(saved)) {
        initialScene = saved;
      }
      // On open, a place whose scene is not listed yet (still being prepared) waits for it,
      // as it does when the hash changes while the viewer is open.
      if (asked && !ids.includes(asked) && !sceneIdRef.current) wantedSceneRef.current = asked;
      setScenes(ids);
      const wanted = wantedSceneRef.current;
      if (wanted && ids.includes(wanted)) {
        wantedSceneRef.current = "";
        setPlaying(false);
        setSceneId(wanted);
      } else {
        setSceneId((current) => current || initialScene || ids[0] || "");
      }
      if (ids.length === 0) {
        setStatus("No scene directories under the server root.");
      } else if (saved && !ids.includes(saved)) {
        setStatus(
          `The last scene (${saved}) is no longer in this library; showing ${initialScene || ids[0]}.`,
        );
      }
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setStatus(error instanceof Error ? error.message : "Could not list scenes.");
      }
    });
    return () => controller.abort();
  }, [effectiveToken, sceneListRev, poster, liveServer]);
  // Opened without a scene in its address, the page of a live session shows the session.
  const openedOnScene = useRef(hashScene() !== "");
  useEffect(() => {
    if (liveServer && !openedOnScene.current) setSceneId(LIVE_SCENE_ID);
  }, [liveServer]);

  useEffect(() => {
    if (!sceneId) {
      return;
    }
    cacheRef.current.clear();
    cacheEpochRef.current += 1;
    predCacheRef.current.clear();
    poseLogRef.current.clear();
    stageRef.current?.clearMotion();
    const controller = new AbortController();
    readingSceneRef.current = sceneId;
    void (async () => {
      const response = await fetch(`${apiBase()}${summaryPath(sceneId)}`, {
        headers: authHeaders(effectiveToken),
        signal: controller.signal,
      });
      if (!response.ok) {
        setStatus(await errorDetail(response));
        return;
      }
      const body = (await response.json()) as unknown;
      if (!isSummary(body)) {
        setStatus("The scene summary was incomplete.");
        return;
      }
      let initialFrame = 0;
      let initialHidden: Record<string, boolean> = {};
      if (typeof window !== "undefined" && window.__COPERCEIVE_INITIAL_STATE__) {
        const init = window.__COPERCEIVE_INITIAL_STATE__;
        initialFrame = initialSampleIndex(init, body.scene_id, body.times_us);
        // Settings → Viewer → Camera view (read live), else the last used view.
        const defaultView = viewerDefaultsRef.current.defaultViewpoint;
        if (isViewpoint(defaultView) || isViewpoint(init.last_viewpoint)) {
          const vp = startViewpoint(defaultView, init.last_viewpoint);
          modeRef.current = vp;
          setViewpoint(vp);
        }
        // The current Settings theme, not the one the window was opened with.
        const openTheme = resolveThemeChoice(themeChoiceRef.current, systemPrefersDark());
        onTheme?.(openTheme);
        setAppearance((curr) => ({ ...curr, theme: openTheme }));
        if (init.agent_visibility && (!init.last_scene_id || init.last_scene_id === body.scene_id)) {
          initialHidden = init.agent_visibility;
        }
        if (init.layer_toggles) {
          setAppearance((curr) => ({
            ...curr,
            points: init.layer_toggles?.points ?? curr.points,
            boxes: init.layer_toggles?.boxes ?? curr.boxes,
            frustums: init.layer_toggles?.frustums ?? curr.frustums,
            map: init.layer_toggles?.map ?? curr.map,
            axes: init.layer_toggles?.axes ?? curr.axes,
            frustumImages: init.layer_toggles?.frustum_images !== undefined ? init.layer_toggles.frustum_images : curr.frustumImages,
            frustumOpacity: typeof init.layer_toggles?.frustum_opacity === "number" ? init.layer_toggles.frustum_opacity : curr.frustumOpacity,
            frustumImageCameras: init.layer_toggles?.frustum_image_cameras !== undefined ? init.layer_toggles.frustum_image_cameras : curr.frustumImageCameras,
          }));
        }
        if (init.panel_collapse) {
          setAppearance((curr) => ({
            ...curr,
            stripOpen: init.panel_collapse?.camera_strip_open ?? curr.stripOpen,
          }));
        }
        if (init.selected_camera) {
          setCameraId(init.selected_camera);
        }
        if (init.layout) {
          setLayout({
            left_px: clampLeft(init.layout.left_px ?? DEFAULT_LEFT_PX),
            right_px: clampRight(init.layout.right_px ?? DEFAULT_RIGHT_PX),
            strip_px: clampStrip(init.layout.strip_px ?? DEFAULT_STRIP_PX),
          });
        }
        if (init.split_view !== undefined) {
          setAppearance((curr) => ({
            ...curr,
            splitCamera: init.split_view ? (init.selected_camera ?? curr.splitCamera) : null,
          }));
        }
        window.__COPERCEIVE_INITIAL_STATE__ = undefined;
      }
      if (isEndZone(body.times_us, initialFrame)) {
        initialFrame = 0;
      }
      // A wanted place (viewLocation.ts) wins over the saved playhead, in the end zone too.
      // A place for a scene that is still awaited (wantedSceneRef) stays for that scene.
      const wantedPlace = wantedPlaceRef.current;
      const awaited = wantedPlace.scene !== undefined && wantedPlace.scene === wantedSceneRef.current ? wantedPlace.scene : null;
      const landing = awaited === null ? landInScene(wantedPlace, body.scene_id, body.times_us) : null;
      // Its viewpoint, colouring and camera win over the saved and default ones, as its time does.
      let looks: ViewChoice | null = null;
      if (landing) {
        const { view, rest } = splitView(landing.rest);
        wantedPlaceRef.current = rest;
        looks = chooseView(view, sceneViews(body));
        if (landing.index !== null) {
          initialFrame = landing.index;
          // A place with a time is a seek: "continue to the next scene" does not play on from the first sample.
          autoPlayRef.current = false;
        }
      }
      if (isLiveScene(body.scene_id)) {
        // Read again while its steps are already coming in: they stay, and so does following.
        if (summaryRef.current?.scene_id === body.scene_id) body.times_us = summaryRef.current.times_us;
        initialFrame = Math.max(0, body.times_us.length - 1);
      }
      if (loopChoiceRef.current !== null) {
        loopRef.current = loopChoiceRef.current;
        setLoop(loopChoiceRef.current);
      } else {
        const durationUs = body.times_us.length >= 2 ? body.times_us[body.times_us.length - 1] - body.times_us[0] : 0;
        const next = durationUs < 60_000_000 && !isLiveScene(body.scene_id);
        loopRef.current = next;
        setLoop(next);
      }
      setSummary(body);
      setFrameIndex(initialFrame);
      frameRef.current = initialFrame;
      setExportStart(1);
      setExportEnd(Math.min(10, body.times_us.length));
      setExportSource("view");
      setHidden(initialHidden);
      setPick(null);
      setEvalPick(null);
      setPlaying(false);
      setCameraFrame(null);
      const cameras = body.sensors.filter((sensor) => sensor.modality === "camera");
      setCameraId((current) => {
        const stillThere = cameras.some((sensor) => cameraKey(sensor.agent_id, sensor.sensor_id) === current);
        if (stillThere) {
          return current;
        }
        const first = cameras[0];
        return first ? cameraKey(first.agent_id, first.sensor_id) : "";
      });
      if (looks) applyView(looks);
      setStatus(`${body.scene_id}: ${body.times_us.length} samples, world ${body.world_frame}.`);
      setPlaceNote(null);
      if (landing) pinPlaceNote(body.scene_id, landing.notes, "sample", initialFrame);
      if (looks) pinPlaceNote(body.scene_id, looks.notes, "place");
      if (awaited !== null) pinPlaceNote(body.scene_id, [awaitedSceneNote(awaited)], "place");
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setStatus(error instanceof Error ? error.message : "Could not read the scene.");
      }
    }).finally(() => {
      if (!controller.signal.aborted) readingSceneRef.current = "";
    });
    return () => controller.abort();
  }, [sceneId, effectiveToken, pinPlaceNote, applyView]);

  useEffect(() => {
    window.__COPERCEIVE_PLAYBACK__ = (action: string, value?: number) => {
      if (action === "toggle") {
        handleTogglePlayRef.current();
      } else if (action === "loop") {
        handleToggleLoopRef.current();
      } else if (action === "step_forward") {
        setPlaying(false);
        setFrameIndex((curr) => (summary ? Math.min(curr + 1, summary.times_us.length - 1) : curr));
      } else if (action === "step_backward") {
        setPlaying(false);
        setFrameIndex((curr) => Math.max(0, curr - 1));
      } else if (action === "seek" && typeof value === "number") {
        setPlaying(false);
        setFrameIndex(summary ? Math.max(0, Math.min(value, summary.times_us.length - 1)) : 0);
      } else if (action === "speed" && typeof value === "number") {
        if (value === 0.25 || value === 0.5 || value === 1 || value === 2 || value === 4) {
          setSpeed(value);
        }
      }
    };
    window.__COPERCEIVE_PLAYBACK_STATE__ = () => ({
      playing: playingRef.current,
      loop: loopRef.current,
      frameIndex: frameRef.current,
      timeUs: summaryRef.current?.times_us[frameRef.current] ?? null,
      samples: summaryRef.current?.times_us.length ?? 0,
    });
    return () => {
      window.__COPERCEIVE_PLAYBACK__ = undefined;
      window.__COPERCEIVE_PLAYBACK_STATE__ = undefined;
    };
  }, [summary]);

  useEffect(() => {
    const enabled =
      typeof window !== "undefined" && (import.meta.env.MODE === "test" || Boolean(window.__COPERCEIVE_TEST_ENV__));
    if (!enabled) {
      return;
    }
    window.__COPERCEIVE_VIEW_SETTINGS__ = () => ({
      sceneId,
      viewpoint,
      layers: {
        points: appearance.points,
        boxes: appearance.boxes,
        frustums: appearance.frustums,
        map: appearance.map,
        axes: appearance.axes,
        frustumImages: appearance.frustumImages,
      },
      hiddenAgents: hidden,
      hiddenClasses: appearance.hiddenClasses,
    });
    return () => {
      delete window.__COPERCEIVE_VIEW_SETTINGS__;
    };
  }, [sceneId, viewpoint, appearance, hidden]);

  useEffect(() => {
    window.__COPERCEIVE_SCENES__ = () => scenes;
    return () => {
      window.__COPERCEIVE_SCENES__ = undefined;
    };
  }, [scenes]);

  const sendState = useCallback(async () => {
    if ((!isTauriEnvironment() && !hasDesktopController()) || !summary) return;
    const timeUs = summary?.times_us?.[frameIndex];
    try {
      await updatePersistentState({
        scene_id: sceneId || undefined,
        sample_index: frameIndex,
        timestamp_us: typeof timeUs === "number" ? timeUs : undefined,
        viewpoint,
        // No theme_override here: the theme is saved only when it is chosen
        // (toolbar, menu or Settings), so these frequent saves never undo a
        // theme chosen in Settings while this viewer is open.
        agent_visibility: hidden,
        layer_toggles: {
          points: appearance.points,
          boxes: appearance.boxes,
          frustums: appearance.frustums,
          map: appearance.map,
          axes: appearance.axes,
          frustum_images: appearance.frustumImages,
          frustum_opacity: appearance.frustumOpacity,
          frustum_image_cameras: appearance.frustumImageCameras ?? undefined,
        },
        selected_camera: appearance.splitCamera || cameraId || undefined,
        split_view: Boolean(appearance.splitCamera),
        panel_collapse: {
          camera_strip_open: appearance.stripOpen,
        },
        layout: {
          left_px: layoutRef.current.left_px,
          right_px: layoutRef.current.right_px,
          strip_px: layoutRef.current.strip_px,
        },
        ...(loopChoiceRef.current !== null ? { loop: loopChoiceRef.current } : {}),
      });
    } catch {}
  }, [sceneId, frameIndex, viewpoint, appearance, hidden, summary, cameraId, loop, layout]);

  const sendStateRef = useRef(sendState);
  sendStateRef.current = sendState;
  const stateDebounceTimerRef = useRef<number | null>(null);

  useEffect(() => {
    window.__COPERCEIVE_FLUSH_STATE__ = async () => {
      if (stateDebounceTimerRef.current !== null) {
        window.clearTimeout(stateDebounceTimerRef.current);
        stateDebounceTimerRef.current = null;
      }
      await sendStateRef.current();
    };
    return () => {
      delete window.__COPERCEIVE_FLUSH_STATE__;
    };
  }, []);

  useEffect(() => {
    if ((!isTauriEnvironment() && !hasDesktopController()) || !summary) return;
    stateDebounceTimerRef.current = window.setTimeout(() => {
      stateDebounceTimerRef.current = null;
      void sendStateRef.current();
    }, 500);
    return () => {
      if (stateDebounceTimerRef.current !== null) {
        window.clearTimeout(stateDebounceTimerRef.current);
        stateDebounceTimerRef.current = null;
      }
    };
  }, [sendState]);

  useEffect(() => {
    if (!summary) {
      return;
    }
    // A scene choice changes the scene id before the new summary arrives. The old summary must
    // not draw, load or prefetch another frame from that moment on.
    if (summary.scene_id !== sceneIdRef.current) {
      return;
    }
    const time = summary.times_us[frameIndex];
    if (typeof time !== "number") {
      return;
    }
    const stage = stageRef.current;
    const gen = ++drawGen.current;
    const types = new Map(summary.agents.map((agent) => [agent.agent_id, agent.agent_type]));
    const inks = agentColors(summary.agents);
    const stale = () => drawGen.current !== gen || summary.scene_id !== sceneIdRef.current;

    // Update status line immediately on every frame tick during playback. Counts are
    // only for the sample on screen: until this one is drawn, name its time alone.
    const latest = latestRef.current;
    if (latest && latest.frame && latest.frame.time_us === time && latest.frame.scene_id === summary.scene_id) {
      const shown = appearance.points
        ? latest.frame.point_sensors.reduce((sum, sensor) => (hidden[sensor.agent_id] ? sum : sum + sensor.count), 0)
        : 0;
      const boxes = latest.frame.boxes.filter((box) => boxShown(box, hidden, appearance)).length;
      const frustums = latest.frame.frustums.filter((frustum) => appearance.frustums && !hidden[frustum.agent_id]).length;
      setStatus(
        `${summary.scene_id} at ${time} µs. ${shown} points, ${boxes} boxes, ${frustums} frustums. ${mapNote}${holdNote(modeRef.current, latest.frame, types, cameraKeyRef.current, poseLogRef.current, agentLabels(summary))}`,
      );
    } else {
      setStatus(`${summary.scene_id} at ${time} µs. ${mapNote}`);
    }

    const nextRedrawDeps: SyncRedrawDeps = {
      sceneId,
      summarySceneId: summary.scene_id,
      hidden,
      appearance,
    };
    const runSyncRedraw = shouldRunSyncStageRedraw(syncRedrawDepsRef.current, nextRedrawDeps);
    syncRedrawDepsRef.current = nextRedrawDeps;

    // Immediately remove hidden agents' objects and trigger immediate redraw only
    // when visibility/appearance changed; skip on plain playback frameIndex ticks.
    if (runSyncRedraw && stage && latestRef.current) {
      const { frame: curFrame, types: curTypes, inks: curInks } = latestRef.current;
      drawBoxes(stage, curFrame, curInks, hidden, appearance, dimmedRef.current);

      clearGroup(stage.frustums);
      const pickable: { key: string; fovY: number; aspect: number; pose: Pose }[] = [];
      for (const frustum of curFrame.frustums) {
        if (!appearance.frustums || hidden[frustum.agent_id] || !isPose(frustum.pose)) {
          continue;
        }
        const lines = frustumLines(frustum.fov_y_rad, frustum.aspect, colorFor(curInks, frustum.agent_id));
        lines.userData.cameraKey = cameraKey(frustum.agent_id, frustum.sensor_id);
        applyPose(lines, frustum.pose);
        stage.frustums.add(lines);
        pickable.push({
          key: cameraKey(frustum.agent_id, frustum.sensor_id),
          fovY: frustum.fov_y_rad,
          aspect: frustum.aspect,
          pose: frustum.pose,
        });
      }
      syncFrustumPicks(stage.frustumPicks, pickable);
      poseImagePlanes(stage, curFrame, hidden);

      clearGroup(stage.agents);
      for (const agent of curFrame.agents) {
        if (!appearance.axes || hidden[agent.agent_id] || !isPose(agent.pose)) {
          continue;
        }
        const axes = new THREE.AxesHelper(2);
        applyPose(axes, agent.pose);
        stage.agents.add(axes);
      }

      for (const [key, mesh] of stage.imagePlanes) {
        const agentId = key.split("/")[0]; // cameraKey is "agent/sensor"
        if (hidden[agentId]) {
          mesh.visible = false;
        }
      }

      syncMotion(stage, curFrame, curTypes, curInks, hidden);
      syncPicks(stage.picks, curFrame.boxes, (box) => boxShown(box, hidden, appearance));

      const anyPointsShown = appearance.points && curFrame.point_sensors.some((sensor) => !hidden[sensor.agent_id] && sensor.count > 0);
      if (!anyPointsShown) {
        replaceColored(stage.points.geometry, new Float32Array(0), new Float32Array(0));
        stage.points.visible = false;
      }

      stage.renderNow();
    }

    const frameStarted = performance.now();
    let pointsMs: number | null = null;
    const dropped = (loaded: number) => {
      const cacheStats = cacheRef.current.stats;
      recordFrameStat({
        at: performance.now(),
        index: frameIndex,
        load_ms: loaded - frameStarted,
        points_ms: pointsMs,
        draw_ms: 0,
        render_ms: 0,
        frame_hits: cacheStats.frame_hits,
        frame_misses: cacheStats.frame_misses,
        result: "dropped",
      });
    };
    void (async () => {
      const body = await cacheRef.current.loadFrame(summary.scene_id, time, effectiveToken);
      const frameLoaded = performance.now();
      if (stale()) {
        dropped(frameLoaded);
        return;
      }
      let frameDrawn = frameLoaded;
      let frameRendered = frameLoaded;
      if (stage) {
        const drawn = await drawFrame(
          stage,
          body,
          types,
          inks,
          hidden,
          appearance,
          effectiveToken,
          cacheRef.current,
          () => dimmedRef.current,
          stale,
          (ms) => {
            pointsMs = ms;
          },
          () => {
            poseLogRef.current.record(body);
            latestRef.current = { frame: body, types, inks };
          },
        );
        frameDrawn = performance.now();
        if (!drawn || stale()) {
          dropped(frameLoaded);
          return;
        }
        // latestRef moved to this frame inside drawFrame, as its points went on screen.
        // The per-tick redraw above draws boxes from latestRef, so it must never hold a
        // frame whose points have not arrived (over a slow tunnel the boxes ran ahead of
        // frozen points).
        drawnRef.current = `${summary.scene_id}|${time}`;
        syncMotion(stage, body, types, inks, hidden);
        syncPicks(stage.picks, body.boxes, (box) => boxShown(box, hidden, appearance));
        stage.renderNow();
        frameRendered = performance.now();
        if (framedScene.current !== summary.scene_id) {
          const home = orbitGoal(drawn.positions, drawn.anchor);
          const tokens = VIEWER_STYLE_TOKENS[styleRef.current];
          if (tokens.distanceScale !== 1) {
            const offset = home.position.clone().sub(home.target).multiplyScalar(tokens.distanceScale);
            home.position.copy(home.target).add(offset);
          }
          home.fov = tokens.fov;
          styleDistance.current = tokens.distanceScale;
          orbitHomeRef.current = home;
          const snap = goalFor(modeRef.current, body, types, cameraKeyRef.current, home, poseLogRef.current) ?? home;
          applyGoal(stage.camera, stage.controls.target, snap);
          stage.controls.enabled = modeRef.current === "orbit";
          settleRef.current = false;
          framedScene.current = summary.scene_id;
        }
      } else {
        poseLogRef.current.record(body);
        latestRef.current = { frame: body, types, inks };
        drawnRef.current = `${summary.scene_id}|${time}`;
      }
      const cacheStats = cacheRef.current.stats;
      window.__COPERCEIVE_CACHE_STATS__ = { ...cacheStats };
      recordFrameStat({
        at: frameRendered,
        index: frameIndex,
        load_ms: frameLoaded - frameStarted,
        points_ms: pointsMs,
        draw_ms: frameDrawn - frameLoaded,
        render_ms: frameRendered - frameDrawn,
        frame_hits: cacheStats.frame_hits,
        frame_misses: cacheStats.frame_misses,
        result: "applied",
      });
      const shown = appearance.points
        ? body.point_sensors.reduce((sum, sensor) => {
            return hidden[sensor.agent_id] ? sum : sum + sensor.count;
          }, 0)
        : 0;
      const boxes = body.boxes.filter((box) => boxShown(box, hidden, appearance)).length;
      const frustums = body.frustums.filter((frustum) => appearance.frustums && !hidden[frustum.agent_id]).length;
      setCameraFrame(body);
      measureHandlers.current.onSample(body.time_us); // in the same render as the frame it belongs to
      setStatus(
        `${summary.scene_id} at ${time} µs. ${shown} points, ${boxes} boxes, ${frustums} frustums. ${mapNote}${holdNote(modeRef.current, body, types, cameraKeyRef.current, poseLogRef.current, agentLabels(summary))}`,
      );
      paintWait.current?.(time);
    })().catch((error: unknown) => {
      if (!stale() && !isAbortError(error)) {
        // Playback waits for each sample to be drawn; a sample that cannot be drawn
        // must not hold it forever. The status line says what failed.
        drawnRef.current = `${summary.scene_id}|${time}`;
        setStatus(error instanceof Error ? error.message : "Could not draw the frame.");
      }
    });
  }, [summary, frameIndex, hidden, appearance, effectiveToken, mapNote, sceneId, frameSourceKey]);

  useEffect(() => {
    const latest = latestRef.current;
    if (!summary || !latest || summary.scene_id !== sceneIdRef.current) {
      return;
    }
    if (!summary.times_us.includes(latest.frame.time_us)) {
      return;
    }
    // Only describe the sample the slider is on: while playback runs, the last drawn frame can
    // lag one behind, and writing its older time would move the status line backwards.
    if (summary.times_us[Math.min(frameIndex, summary.times_us.length - 1)] !== latest.frame.time_us) {
      return;
    }
    const shown = appearance.points
      ? latest.frame.point_sensors.reduce((sum, sensor) => (hidden[sensor.agent_id] ? sum : sum + sensor.count), 0)
      : 0;
    const boxes = latest.frame.boxes.filter((box) => boxShown(box, hidden, appearance)).length;
    const frustums = latest.frame.frustums.filter((frustum) => appearance.frustums && !hidden[frustum.agent_id]).length;
    setStatus(
      `${summary.scene_id} at ${latest.frame.time_us} µs. ${shown} points, ${boxes} boxes, ${frustums} frustums. ${mapNote}${holdNote(viewpoint, latest.frame, latest.types, cameraId, poseLogRef.current, agentLabels(summary))}`,
    );
  }, [viewpoint, cameraId, summary, mapNote, hidden, appearance, frameIndex, sceneId]);

  useEffect(() => {
    const stage = stageRef.current;
    const frame = cameraFrame;
    if (!stage || !frame) {
      return;
    }
    if (frame.scene_id !== sceneIdRef.current) {
      return;
    }
    let cancelled = false;
    const imageWanted = (key: string) => appearance.frustums && (poster || showCameraImage(appearance, key));
    const wanted = frame.frustums.filter((frustum) => {
      if (hidden[frustum.agent_id] || !isPose(frustum.pose) || frustum.has_image === false) {
        return false;
      }
      const key = cameraKey(frustum.agent_id, frustum.sensor_id);
      if (viewpoint === "camera" && key === cameraId) {
        return false;
      }
      return imageWanted(key);
    });
    stage.images.visible = wanted.length > 0;
    if (wanted.length === 0) {
      for (const mesh of stage.imagePlanes.values()) {
        mesh.visible = false;
      }
      stage.requestRender();
      return;
    }
    const opacity = appearance.frustumOpacity;
    const wantedKeys = new Set(wanted.map((frustum) => cameraKey(frustum.agent_id, frustum.sensor_id)));
    for (const [key, mesh] of stage.imagePlanes) {
      if (!wantedKeys.has(key)) {
        mesh.visible = false;
      }
    }
    void (async () => {
      const frustumStart = performance.now();
      await Promise.all(
        wanted.map(async (frustum) => {
          const key = cameraKey(frustum.agent_id, frustum.sensor_id);
          const bitmap = await loadImage(frame.scene_id, frame.time_us, frustum.agent_id, frustum.sensor_id, effectiveToken, FRUSTUM_TEXTURE);
          // Over a slow link the next sample is drawn before this image arrives.
          // It is still shown (playback would otherwise never update the plane),
          // unless a newer image is already up or the scene changed; the plane
          // takes the pose of the sample drawn now, never this request's.
          if (!bitmap || frame.scene_id !== sceneIdRef.current) {
            return;
          }
          const drawnNow = latestRef.current?.frame;
          if (!drawnNow || drawnNow.scene_id !== frame.scene_id) {
            return;
          }
          const current = drawnNow.frustums.find((item) => cameraKey(item.agent_id, item.sensor_id) === key);
          if (!current || !isPose(current.pose) || current.has_image === false || hidden[current.agent_id]) {
            return;
          }
          let mesh = stage.imagePlanes.get(key);
          // Keep whichever image is closer to the sample drawn now: during
          // playback a late image still replaces an older one; after scrubbing
          // back, the image for the new sample wins.
          const shownTime = mesh?.userData.imageSceneId === frame.scene_id ? mesh.userData.imageTimeUs : null;
          if (
            mesh?.visible &&
            typeof shownTime === "number" &&
            Math.abs(shownTime - drawnNow.time_us) < Math.abs(frame.time_us - drawnNow.time_us)
          ) {
            return;
          }
          if (!mesh || mesh.userData.aspect !== frustum.aspect || mesh.userData.fov !== frustum.fov_y_rad) {
            if (mesh) {
              stage.images.remove(mesh);
              mesh.geometry.dispose();
              if (mesh.material instanceof THREE.Material) {
                mesh.material.dispose();
              }
            }
            mesh = createImagePlane(frustum.fov_y_rad, frustum.aspect);
            mesh.userData.aspect = frustum.aspect;
            mesh.userData.fov = frustum.fov_y_rad;
            stage.images.add(mesh);
            stage.imagePlanes.set(key, mesh);
          }
          applyPose(mesh, current.pose);
          mesh.userData.poseTimeUs = drawnNow.time_us;
          mesh.userData.imageTimeUs = frame.time_us;
          mesh.userData.imageSceneId = frame.scene_id;
          const material = mesh.material;
          if (material instanceof THREE.MeshBasicMaterial) {
            material.opacity = opacity;
            material.map = textureForBitmap(`${frame.scene_id}|${frame.time_us}|${key}|${FRUSTUM_TEXTURE}`, bitmap);
            material.needsUpdate = true;
          }
          mesh.visible = true;
        }),
      );
      if (cancelled) {
        return;
      }
      recordFrustumStat(performance.now() - frustumStart);
      const nextTime = summary?.times_us[frameIndex + 1];
      if (!playingRef.current && typeof nextTime === "number") {
        for (const frustum of wanted) {
          void loadImage(frame.scene_id, nextTime, frustum.agent_id, frustum.sensor_id, effectiveToken, FRUSTUM_TEXTURE).catch(() => undefined);
        }
      }
      stage.requestRender();
    })().catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [cameraFrame, appearance.frustumImages, appearance.frustumImageCameras, appearance.frustumOpacity, appearance.frustums, hidden, effectiveToken, viewpoint, cameraId, summary, frameIndex, poster, sceneId]);

  // A live session: its steps join the timeline as they are read. A replay of earlier steps
  // is not disturbed: what comes meanwhile joins when it pauses.
  const liveShown = isLiveScene(sceneId);
  const sceneLibrary = useSceneLibrary(boxEditing && !liveShown, effectiveToken);
  const waitingSteps = useRef<number[]>([]);
  const addLiveSteps = (times: number[], max: number) => {
    const shown = summaryRef.current;
    if (!shown || !isLiveScene(shown.scene_id)) return;
    waitingSteps.current.push(...times);
    if (playingRef.current) return;
    const next = growTimes(shown.times_us, waitingSteps.current, frameRef.current, max);
    waitingSteps.current = [];
    summaryRef.current = { ...shown, times_us: next.times };
    frameRef.current = next.index;
    setSummary(summaryRef.current);
    setFrameIndex(next.index);
  };
  const live = useLiveSession({
    active: liveShown && summary?.scene_id === sceneId,
    token: effectiveToken,
    cacheRef,
    onSteps: addLiveSteps,
    onRestart: () => {
      const shown = summaryRef.current;
      waitingSteps.current = [];
      if (!shown || !isLiveScene(shown.scene_id)) return;
      cacheRef.current.clear(); // also the sweeps of steps that had not joined yet
      if (shown.times_us.length === 0) return;
      setPlaying(false);
      frameRef.current = 0;
      setFrameIndex(0);
      setSummary({ ...shown, times_us: [] });
    },
  });
  const liveSteps = live.steps;
  useEffect(() => {
    if (!playing && liveSteps && waitingSteps.current.length > 0) addLiveSteps([], liveSteps.max_steps);
  });

  const sceneKey = summary?.scene_id ?? "";
  // Keyed by scene like the run list, so a switch never shows the previous town's map note.
  const mapInfo = mapInfoFor && mapInfoFor.sceneId === sceneKey ? mapInfoFor.info : null;

  const installTown03Map = async () => {
    if (!summary || typeof window === "undefined" || !window.__COPERCEIVE_DESKTOP__) return;
    const root = (window.__COPERCEIVE_DATA_ROOT__ ?? "").replace(/\/+$/, "");
    if (!root) return;
    setMapInstall({ busy: true, percent: 0, message: "Starting…", error: "" });
    const unlisten = await onTownMapProgress((event) => {
      setMapInstall((current) => ({
        busy: true,
        percent: typeof event.percent === "number" ? event.percent : current?.percent ?? 0,
        message: typeof event.message === "string" ? event.message : current?.message ?? "",
        error: "",
      }));
    });
    try {
      await downloadTownMap(`${root}/${summary.scene_id}`);
      setMapInstall({ busy: true, percent: 100, message: "Map installed and aligned.", error: "" });
      window.setTimeout(() => window.location.reload(), 700);
    } catch (error) {
      setMapInstall({
        busy: false,
        percent: 0,
        message: "",
        error: error instanceof Error ? error.message : String(error),
      });
    } finally {
      unlisten();
    }
  };
  const runs = runList && runList.sceneId === sceneKey ? runList.runs : null;
  const runNote = runList && runList.sceneId === sceneKey ? runList.note : "";
  const run = runs?.find((item) => item.run_id === runId) ?? null;
  const compareRun =
    compareId && compareId !== runId
      ? (runs?.find(
          (item) =>
            item.run_id === compareId &&
            item.evaluated &&
            sameEvalProtocol(run?.config, item.config),
        ) ?? null)
      : null;
  const activeCompare = compareRun?.run_id ?? "";
  const predKey = `${sceneKey}|${runId}|${activeCompare}`;
  const liveBoxes = useMemo(() => (liveShown ? livePredictions(cameraFrame) : null), [liveShown, cameraFrame]);
  const livePred = liveShown
    ? liveBoxes
    : predFrame && predFrame.sceneId === sceneKey && predFrame.runId === runId && predFrame.compareId === activeCompare
      ? predFrame.frame
      : null;
  const liveSeries =
    predSeries && predSeries.sceneId === sceneKey && predSeries.runId === runId && predSeries.compareId === activeCompare
      ? predSeries
      : null;
  const livePredNote = predNote && predNote.key === predKey ? predNote.text : "";
  const scoreDefault = livePred?.score_threshold ?? run?.config?.score_threshold ?? null;
  // Boxes that are not evaluated have no threshold of a run: all are drawn, whatever the
  // detector's scores mean, until a score is set.
  const unscored = liveShown || run?.evaluated === false;
  const minScore = appearance.predictionScore ?? scoreDefault ?? (unscored ? Number.NEGATIVE_INFINITY : 0.3);
  const scores = scoreRange([...(livePred?.rows ?? []), ...(livePred?.compare?.rows ?? [])], minScore);
  const liveSources = liveSteps?.detections.flatMap((row) => row.source ?? []).join("\n") ?? "";
  const sources = useMemo(() => {
    const names = new Set<string>(liveShown ? liveSources.split("\n").filter(Boolean) : []);
    if (run) {
      for (const name of Object.keys(run.run.sources)) {
        names.add(name);
      }
      for (const output of run.outputs) {
        names.add(output.source);
      }
    }
    return [...names];
  }, [run, liveShown, liveSources]);
  const activeOutput = run
    ? (run.outputs.find((output) => outputKey(output.agent_id, output.source) === outputChoice) ?? defaultOutput(run, agentTypes))
    : null;
  const paperComparison =
    run?.evaluated && activeCompare && activeOutput
      ? { against: activeCompare, agentId: activeOutput.agent_id, source: activeOutput.source }
      : null;
  const evalSummary = run && activeOutput ? summarizeOutput(run, compareRun, activeOutput.agent_id, activeOutput.source) : null;
  // Keep the hash on the place shown (viewLocation.ts), so a reload or a copied address opens
  // it again. Written 400 ms after the last change, and after a place was asked for, by
  // replacing the history entry: scrubbing adds no entries. While playing the hash names no
  // time, so it changes only with the scene or the run and never names a sample left behind.
  const placeShown: ViewLocation | null =
    poster || !summary || summary.scene_id !== sceneId
      ? null
      : liveShown
        ? {} // a step of a live session cannot be opened again from an address
      : {
          scene: summary.scene_id,
          timeUs: summary.times_us[frameIndex],
          predictions: run?.run_id,
          output: run?.evaluated && activeOutput ? outputKey(activeOutput.agent_id, activeOutput.source) : undefined,
          compare: activeCompare || undefined,
        };
  const shownPlace =
    placeShown === null ? null : formatViewLocation(playing ? { ...placeShown, timeUs: undefined } : placeShown);
  useEffect(() => {
    if (shownPlace === null) return;
    const timer = window.setTimeout(() => {
      knownHashRef.current = replaceViewLocationHash(shownPlace, knownHashRef.current);
    }, 400);
    return () => window.clearTimeout(timer);
  }, [shownPlace, placeRev]);
  // "Copy link" in the Export dialog: the shared link (viewLink.ts) of the place shown, with
  // the sample on screen also while playing, and the viewpoint, box colouring and camera it
  // is shown in (the address leaves these out). What happened is said beside the button.
  const [linkNote, setLinkNote] = useState<string | null>(null);
  const copyLink = () => {
    const colorBy = appearance.colorBy === "seen" && !seenByAvailable ? "agent" : appearance.colorBy;
    const camera = viewpoint === "camera" ? cameraId : undefined;
    const place = placeShown === null ? null : { ...placeShown, viewpoint, colorBy, camera };
    void copyViewLink(place).then((result) => setLinkNote(result.copied ? LINK_COPIED : result.note));
  };
  const evalSeries =
    liveSeries?.series && activeOutput && summary
      ? alignSeries(liveSeries.series, activeOutput.agent_id, activeOutput.source, summary.times_us)
      : null;
  const evalCompare =
    liveSeries?.series?.compare && activeOutput && summary
      ? alignSeries(liveSeries.series.compare, activeOutput.agent_id, activeOutput.source, summary.times_us)
      : null;
  const liveEvalPick = evalPick && livePred ? followEvalPick(evalPick, livePred) : null;
  const missing = missingNotes(summary, mapInfo, runs !== null && runs.length === 0 ? runNote : "");
  const pickedGt = cameraFrame && pick ? followPick(cameraFrame, pick) : null;
  const gtDetail = pickedGt && livePred ? gtEvalDetail(livePred, gtKey(pickedGt.agentId, pickedGt.trackId, pickedGt.center)) : null;

  useEffect(() => {
    if (!summary || isLiveScene(summary.scene_id)) {
      return;
    }
    const sceneId = summary.scene_id;
    const controller = new AbortController();
    void (async () => {
      const response = await fetch(`${apiBase()}/api/scenes/${encodeURIComponent(sceneId)}/predictions`, {
        headers: authHeaders(effectiveToken),
        signal: controller.signal,
      });
      if (response.status === 404) {
        const detail = await errorDetail(response);
        setRunList({
          sceneId,
          runs: [],
          note:
            detail === "no predictions root"
              ? "no predictions available for this scene."
              : "no prediction runs for this scene.",
        });
        return;
      }
      if (!response.ok) {
        setRunList({ sceneId, runs: [], note: await errorDetail(response) });
        return;
      }
      const body = (await response.json()) as unknown;
      if (!isRunList(body)) {
        setRunList({ sceneId, runs: [], note: "The prediction run list was incomplete." });
        return;
      }
      setRunList({ sceneId, runs: body.runs, note: body.runs.length === 0 ? "no prediction runs for this scene." : "" });
      setRunId((current) => {
        return body.runs.some((item) => item.run_id === current)
          ? current
          : ((body.runs.find((item) => item.evaluated) ?? body.runs[0])?.run_id ?? "");
      });
      setCompareId((current) => (body.runs.some((item) => item.run_id === current && item.evaluated) ? current : ""));
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setRunList({ sceneId, runs: [], note: error instanceof Error ? error.message : "Could not list prediction runs." });
      }
    });
    return () => controller.abort();
  }, [summary, effectiveToken]);

  useEffect(() => {
    if (!summary || !run || !run.evaluated) {
      return;
    }
    const sceneId = summary.scene_id;
    const id = run.run_id;
    const other = activeCompare;
    const controller = new AbortController();
    void (async () => {
      const query = other ? `?compare=${encodeURIComponent(other)}` : "";
      const response = await fetch(
        `${apiBase()}/api/scenes/${encodeURIComponent(sceneId)}/predictions/${encodeURIComponent(id)}/series${query}`,
        { headers: authHeaders(effectiveToken), signal: controller.signal },
      );
      if (!response.ok) {
        setPredSeries({ sceneId, runId: id, compareId: other, series: null, note: await errorDetail(response) });
        return;
      }
      const body = (await response.json()) as unknown;
      if (!isPredictionSeries(body)) {
        setPredSeries({ sceneId, runId: id, compareId: other, series: null, note: "The prediction series was incomplete." });
        return;
      }
      setPredSeries({ sceneId, runId: id, compareId: other, series: body, note: "" });
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setPredSeries({
          sceneId,
          runId: id,
          compareId: other,
          series: null,
          note: error instanceof Error ? error.message : "Could not read the prediction series.",
        });
      }
    });
    return () => controller.abort();
  }, [summary, run, activeCompare, effectiveToken]);

  useEffect(() => {
    if (!summary || !run) {
      return;
    }
    const time = summary.times_us[frameIndex];
    if (typeof time !== "number") {
      return;
    }
    const sceneId = summary.scene_id;
    const id = run.run_id;
    const other = activeCompare;
    const key = `${sceneId}|${id}|${other}`;
    const gen = ++predGen.current;
    const cache = predCacheRef.current;
    const scored = run.evaluated;
    void cache
      .load(sceneId, id, other, time, effectiveToken, scored)
      .then((frame) => {
        if (predGen.current !== gen) {
          return;
        }
        setPredFrame({ sceneId, runId: id, compareId: other, frame });
        setPredNote({ key, text: "" });
        for (const ahead of summary.times_us.slice(
          frameIndex + 1,
          frameIndex + 1 + PREDICTION_PREFETCH_FRAMES,
        )) {
          void cache.load(sceneId, id, other, ahead, effectiveToken, scored).catch(() => undefined);
        }
      })
      .catch((error: unknown) => {
        if (predGen.current === gen) {
          setPredNote({ key, text: error instanceof Error ? error.message : "Could not read the prediction frame." });
        }
      });
  }, [summary, run, activeCompare, frameIndex, effectiveToken]);

  const comparison = useBoxComparison(
    comparisonOn && !poster,
    summary?.scene_id ?? "",
    run?.evaluated ? run.run_id : "",
    activeCompare,
    effectiveToken,
  );
  // A choice of classes belongs to the scene and pair it was made for while the block is on:
  // another scene, run A or run B draws every box, and turning the block off clears it.
  const comparisonPair = comparisonOn ? `${summary?.scene_id ?? ""}|${run?.run_id ?? ""}|${activeCompare}` : "";
  const differenceShown = differencePick.pair === comparisonPair ? differencePick.shown : NO_DIFFERENCES;
  // The document's classes at the sample drawn, joined to its rows; null while it is not read.
  const differenceAt = useMemo(
    () => (comparison.doc && livePred?.compare ? differenceIndex(comparison.doc, livePred.time_us) : null),
    [comparison.doc, livePred],
  );
  const layer = useMemo<{ a: LayerResult; b: LayerResult | null; timeUs: number } | null>(() => {
    if (!livePred) {
      return null;
    }
    const showSources = new Set(sources.filter((source) => !hiddenSources.has(source)));
    const showStatuses = new Set(STATUS_CHIPS.filter((chip) => !hiddenStatuses.has(chip)));
    const visible = (rows: readonly PredictionRow[], tag: RunTag) =>
      filterByDifference(rows, tag, differenceAt, differenceShown).filter((row) => !hidden[row.agent_id]);
    const a = buildPredictionObjects(visible(livePred.rows, "A"), {
      showSources,
      showStatuses,
      cooperative: unscored ? new Set() : cooperative, // those views need an evaluation
      minScore,
      runTag: "A",
      runId: livePred.run_id,
    });
    const b = livePred.compare
      ? buildPredictionObjects(visible(livePred.compare.rows, "B"), {
          showSources,
          showStatuses,
          cooperative,
          minScore,
          runTag: "B",
          runId: livePred.compare.run_id,
        })
      : null;
    return { a, b, timeUs: livePred.time_us };
  }, [livePred, sources, hiddenSources, hiddenStatuses, cooperative, unscored, minScore, hidden, differenceAt, differenceShown]);
  // The split view: the active output's rows of each run, by the layer's own filters.
  const split = useMemo(() => {
    if (!splitOn || !livePred?.compare || !activeOutput) return null;
    const filters = {
      agentId: activeOutput.agent_id,
      source: activeOutput.source,
      minScore,
      showStatuses: new Set(STATUS_CHIPS.filter((chip) => !hiddenStatuses.has(chip))),
      cooperative,
    };
    const rows = (list: readonly PredictionRow[], tag: RunTag) =>
      hidden[activeOutput.agent_id] ? [] : splitRows(filterByDifference(list, tag, differenceAt, differenceShown), filters);
    return { a: rows(livePred.rows, "A"), b: rows(livePred.compare.rows, "B") };
  }, [splitOn, livePred, activeOutput, minScore, hiddenStatuses, cooperative, hidden, differenceAt, differenceShown]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) {
      return;
    }
    if (layer) {
      stage.predictions.add(layer.a.group);
      stage.predictionPicks.add(layer.a.picks);
      if (layer.b) {
        stage.predictions.add(layer.b.group);
        stage.predictionPicks.add(layer.b.picks);
      }
      dimmedRef.current = { timeUs: layer.timeUs, keys: new Set([...layer.a.dimmedGtKeys, ...(layer.b?.dimmedGtKeys ?? [])]) };
    } else {
      dimmedRef.current = null;
    }
    const latest = latestRef.current;
    if (latest) {
      drawBoxes(stage, latest.frame, latest.inks, hidden, appearanceRef.current, dimmedRef.current);
    }
    stage.requestRender();
    return () => {
      disposePredictionGroup(stage.predictions);
      disposePredictionGroup(stage.predictionPicks);
    };
  }, [layer, hidden]);

  const frameScene = cameraFrame?.scene_id ?? "";
  const frameTime = cameraFrame?.time_us ?? null;
  useEffect(() => {
    if (!disagreeOn || poster || !frameScene || isLiveScene(frameScene) || frameTime === null) return;
    const controller = new AbortController();
    const answer = (view: DisagreementView | null, note: string) => setDisagree({ sceneId: frameScene, timeUs: frameTime, view, note });
    void (async () => {
      const response = await fetch(`${apiBase()}${disagreementPath(frameScene, frameTime)}`, {
        headers: authHeaders(effectiveToken),
        signal: controller.signal,
      });
      if (!response.ok) {
        answer(null, disagreementFailure(await errorDetail(response)));
        return;
      }
      const body = (await response.json()) as unknown;
      answer(
        isDisagreementView(body) ? body : null,
        isDisagreementView(body) ? "" : "The disagreement answer was incomplete. Reload the page; if it stays so, report it as a bug.",
      );
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) {
        answer(null, disagreementFailure(error instanceof Error ? error.message : ""));
      }
    });
    return () => controller.abort();
  }, [disagreeOn, poster, frameScene, frameTime, effectiveToken]);
  const liveDisagree = answerForFrame(disagree, frameScene, frameTime);
  // Agent contribution: the document beside the evaluated run shown, off until asked for.
  const [contribOn, setContribOn] = useState(false);
  const contribution = useContribution(
    contribOn && !poster,
    frameScene,
    run?.evaluated ? run.run_id : "",
    frameTime,
    effectiveToken,
    stageRef,
  );
  const contribFocusBox = contribution.focusBox;
  // Fault studio (Settings → Viewer → Fault studio): absent while the setting is off.
  const [faultStudioOn] = useFaultStudioSetting();
  // The studio names only agents and sensors of the scene on screen, never a summary still left from the last one.
  const studioSummary = summary !== null && summary.scene_id === frameScene ? summary : null;
  const loadFaultPoints = useCallback<LoadPoints>(
    (scene, time, agentId, sensorId, signal) =>
      cacheRef.current.loadPoints(scene, time, agentId, sensorId, effectiveTokenRef.current, { signal }),
    [],
  );
  const dropContribFocus = contribution.dropFocus;
  useEffect(() => {
    if (pick || evalPick) dropContribFocus();
  }, [pick, evalPick, dropContribFocus]);
  const goToChange = (index: number) => {
    setPick(null);
    setEvalPick(null);
    contribution.setFocus(index);
    const listed = contribution.frame?.changes[index];
    const centre = listed ? changeBox(listed)?.center : undefined;
    const stage = stageRef.current;
    // In Orbit the view moves to the box, keeping its distance and angle; other views only mark it.
    if (stage && centre && modeRef.current === "orbit") {
      const offset = stage.camera.position.clone().sub(stage.controls.target);
      stage.controls.target.set(centre[0] ?? 0, centre[1] ?? 0, centre[2] ?? 0);
      stage.camera.position.copy(stage.controls.target).add(offset);
      stage.requestRender();
    }
  };
  // The scene's scored samples stay on the timeline while the next sample's answer is read.
  const disagreeScored = useMemo(
    () =>
      disagreeOn && summary && disagree?.view && disagree.sceneId === summary.scene_id
        ? scoredIndices(disagree.view, summary.times_us)
        : [],
    [disagreeOn, summary, disagree],
  );
  const disagreeDrawn = useMemo(() => {
    if (!disagreeOn || !cameraFrame || !liveDisagree?.view) return null;
    const marks = disagreementMarks(liveDisagree.view, cameraFrame, (box) => boxShown(box, hidden, appearance));
    return marks ? { key: `${cameraFrame.scene_id}|${cameraFrame.time_us}`, marks } : null;
  }, [disagreeOn, cameraFrame, liveDisagree, hidden, appearance]);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    if (disagreeDrawn) {
      for (const object of buildDisagreementObjects(disagreeDrawn.marks)) stage.disagreement.add(object);
      stage.disagreement.userData.key = disagreeDrawn.key;
      // The stage may already show the next sample's boxes before React learns of that frame:
      // show the marks only over the boxes they describe (drawBoxes shows them once those are drawn).
      stage.disagreement.visible = stage.disagreement.userData.boxes === disagreeDrawn.key;
    }
    stage.requestRender();
    return () => {
      disposePredictionGroup(stage.disagreement);
      stage.disagreement.userData.key = "";
      stage.requestRender();
    };
  }, [disagreeDrawn]);

  // Feature maps (GET .../predictions/{run}/features): read when the user turns them on, for
  // the run chosen in Predictions, and again when maps fetched from the cluster have arrived.
  const [featureOn, setFeatureOn] = useState(false);
  const [featureWanted, setFeatureWanted] = useState<PlaneChoice>(FUSED);
  const [featureAnswer, setFeatureAnswer] = useState<{ key: string; index: FeatureIndex | null; note: string } | null>(null);
  const [featureBytes, setFeatureBytes] = useState<{ key: string; bytes: Uint8Array | null; note: string } | null>(null);
  const [featureArrivals, setFeatureArrivals] = useState(0);
  const featureCache = useRef(createPlanesCache());
  const featureScene = summary?.scene_id ?? "";
  // The predictions of a live session come from a detector's messages: no run folder, so no maps.
  const featureRun = featureOn && !poster && featureScene && !isLiveScene(featureScene) && run ? run.run_id : "";
  const featureKey = featureRun ? `${featureScene}|${featureRun}` : "";
  useEffect(() => {
    if (!featureKey) return;
    const controller = new AbortController();
    const answer = (index: FeatureIndex | null, note: string) => setFeatureAnswer({ key: featureKey, index, note });
    void (async () => {
      const response = await fetch(`${apiBase()}${featureIndexPath(featureScene, featureRun)}`, {
        headers: authHeaders(effectiveToken),
        signal: controller.signal,
      });
      if (!response.ok) {
        answer(null, featureFailure(await errorDetail(response)));
        return;
      }
      const body = (await response.json()) as unknown;
      const whole = isFeatureIndex(body);
      answer(whole ? body : null, whole ? "" : "The feature-map answer was incomplete. Reload the page; if it stays so, report it as a bug.");
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) answer(null, featureFailure(error instanceof Error ? error.message : ""));
    });
    return () => controller.abort();
  }, [featureKey, featureScene, featureRun, featureArrivals, effectiveToken]);
  const liveFeature = featureAnswer && featureAnswer.key === featureKey ? featureAnswer : null;
  const featureIndex = liveFeature?.index ?? null;
  const featureChoice = useMemo(() => shownChoice(featureIndex, featureWanted), [featureIndex, featureWanted]);
  const featureFrame =
    featureIndex && frameScene === featureIndex.scene_id && frameTime !== null
      ? (featureIndex.frames.find((frame) => frame.time_us === frameTime) ?? null)
      : null;
  const featurePlane = featureFrame ? pickPlane(featureFrame, featureChoice) : null;
  const planesKey = featureFrame ? `${featureKey}|${featureFrame.time_us}` : "";
  useEffect(() => {
    if (!planesKey || !featureIndex || !featureFrame) return;
    const answer = (bytes: Uint8Array | null, note: string) => setFeatureBytes({ key: planesKey, bytes, note });
    const cached = featureCache.current.get(planesKey);
    if (cached) {
      answer(cached, "");
      return;
    }
    const controller = new AbortController();
    void (async () => {
      const path = featurePlanesPath(featureIndex.scene_id, featureIndex.run_id, featureFrame.time_us);
      const response = await fetch(`${apiBase()}${path}`, { headers: authHeaders(effectiveToken), signal: controller.signal });
      if (!response.ok) {
        answer(null, featureFailure(await errorDetail(response)));
        return;
      }
      const bytes = new Uint8Array(await response.arrayBuffer());
      if (bytes.byteLength !== featureFrame.bytes) {
        answer(null, featureFailure(`this sample's map has ${bytes.byteLength} bytes, not the ${featureFrame.bytes} its index lists`));
        return;
      }
      featureCache.current.put(planesKey, bytes);
      answer(bytes, "");
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) answer(null, featureFailure(error instanceof Error ? error.message : ""));
    });
    return () => controller.abort();
  }, [planesKey, featureIndex, featureFrame, effectiveToken]);
  const liveBytes = featureBytes && featureBytes.key === planesKey ? featureBytes : null;
  const featureDrawn = useMemo(() => {
    if (!featureFrame || !featurePlane || !liveBytes?.bytes) return null;
    const texels = planeTexels(liveBytes.bytes, featurePlane);
    return { key: `${frameScene}|${featureFrame.time_us}`, mesh: () => buildFeatureMesh(featureFrame, featurePlane, texels) };
  }, [featureFrame, featurePlane, liveBytes, frameScene]);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    if (featureDrawn) {
      stage.features.add(featureDrawn.mesh());
      stage.features.userData.key = featureDrawn.key;
      // Shown only over the sample whose boxes are on screen (drawBoxes shows it once they are).
      stage.features.visible = stage.features.userData.boxes === featureDrawn.key;
    }
    stage.requestRender();
    return () => {
      disposeFeatureGroup(stage.features);
      stage.features.userData.key = "";
      stage.requestRender();
    };
  }, [featureDrawn]);
  const featureTimeline = useMemo(() => {
    if (!featureIndex || !summary || featureIndex.scene_id !== summary.scene_id) return { ranges: [], stop: null };
    return {
      ranges: featureRanges(featureSamples(featureIndex, summary.times_us)),
      stop: featureStop(featureIndex, summary.times_us),
    };
  }, [featureIndex, summary]);
  const featurePanelNote = !run
    ? "Choose a run in Predictions to see the feature maps it saved."
    : liveFeature?.note ||
      liveBytes?.note ||
      (featureIndex && summary
        ? featureFrame && !featurePlane
          ? missingPlaneNote(featureFrame, featureChoice)
          : featureNote(featureIndex, summary.times_us, frameTime)
        : "");

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) {
      return;
    }
    const mesh = stage.highlight;
    const row = liveEvalPick ? liveEvalPick.row : contribFocusBox;
    if (row) {
      mesh.position.set(row.center[0] ?? 0, row.center[1] ?? 0, row.center[2] ?? 0);
      mesh.quaternion.set(row.pose.qx, row.pose.qy, row.pose.qz, row.pose.qw);
      mesh.scale.set(row.size_lwh[0] ?? 1, row.size_lwh[1] ?? 1, row.size_lwh[2] ?? 1).multiplyScalar(1.04);
      mesh.visible = true;
      stage.pickTag.visible = false;
      stage.requestRender();
      return;
    }
    // As followPick: the box at the pick's place first while it is the same agent's box with
    // the same track id, so the second of two boxes that share a track id is the one outlined.
    const atPlace = pick?.trackId
      ? stage.picks.children.find((child) => {
          const stored = pickFromObject(child);
          return stored?.index === pick.index && stored.agentId === pick.agentId && stored.trackId === pick.trackId;
        })
      : undefined;
    const match =
      atPlace ??
      (pick
        ? stage.picks.children.find((child) => {
          const stored = pickFromObject(child);
          if (!stored || stored.agentId !== pick.agentId) {
            return false;
          }
          if (pick.trackId && stored.trackId) {
            return stored.trackId === pick.trackId;
          }
          return stored.index === pick.index;
        })
        : undefined);
    if (!(match instanceof THREE.Mesh)) {
      mesh.visible = false;
      stage.pickTag.visible = false;
      stage.requestRender();
      return;
    }
    mesh.position.copy(match.position);
    mesh.quaternion.copy(match.quaternion);
    mesh.scale.copy(match.scale).multiplyScalar(1.04);
    mesh.visible = true;
    stage.pickTag.element.textContent = pick?.trackId ?? pick?.category ?? "";
    stage.pickTag.visible = Boolean(pick);
    stage.requestRender();
  }, [pick, cameraFrame, liveEvalPick, contribFocusBox]);

  useEffect(() => {
    if (!summary) {
      return;
    }
    const stillWanted = () => summary.scene_id === sceneIdRef.current;
    if (!stillWanted()) {
      return;
    }
    const stage = stageRef.current;
    if (isLiveScene(summary.scene_id)) {
      if (stage) replaceMap(stage, new ArrayBuffer(0)); // the map of the scene shown before
      setMapNote("");
      return;
    }
    const controller = new AbortController();
    void (async () => {
      const base = `${apiBase()}/api/scenes/${encodeURIComponent(summary.scene_id)}`;
      const which = await fetch(`${base}/map?refresh=1`, { headers: authHeaders(effectiveToken), signal: controller.signal });
      if (!stillWanted()) {
        return;
      }
      let info: MapInfo | null = null;
      if (which.ok) {
        const body = (await which.json()) as unknown;
        info = isMapInfo(body) ? body : null;
        if (!stillWanted()) {
          return;
        }
        setMapInfoFor({ sceneId: summary.scene_id, info });
      }
      if (!stage) {
        setMapNote(mapNoteFor(info));
        return;
      }
      if (info && !info.available) {
        replaceMap(stage, new ArrayBuffer(0));
        stage.requestRender();
        setMapNote(mapNoteFor(info));
        return;
      }
      const response = await fetch(`${base}/map/lines`, {
        headers: authHeaders(effectiveToken),
        signal: controller.signal,
      });
      if (!stillWanted()) {
        return;
      }
      if (response.status === 404) {
        replaceMap(stage, new ArrayBuffer(0));
        stage.requestRender();
        setMapNote(mapNoteFor(info));
        return;
      }
      if (!response.ok) {
        setMapNote(await errorDetail(response));
        return;
      }
      const lines = await response.arrayBuffer();
      if (!stillWanted()) {
        return;
      }
      replaceMap(stage, lines);
      stage.requestRender();
      setMapNote("map drawn.");
    })().catch((error: unknown) => {
      if (!controller.signal.aborted && stillWanted()) {
        setMapNote(error instanceof Error ? error.message : "Could not draw the map.");
      }
    });
    return () => controller.abort();
  }, [summary, effectiveToken, sceneId]);


  function chooseViewpoint(next: Viewpoint) {
    const resolved = next === "chase" && modeRef.current === "chase" ? "orbit" : next;
    if (resolved === "orbit") {
      settleRef.current = true;
    }
    modeRef.current = resolved;
    setViewpoint(resolved);
    canvasRef.current?.focus();
  }

  function exportSizeChoice() {
    return EXPORT_SIZES.find((item) => item.id === exportSize) ?? EXPORT_SIZES[1];
  }

  async function waitForSample(index: number, time: number) {
    if (frameRef.current === index && latestRef.current?.frame.time_us === time) {
      await new Promise((resolve) => {
        window.requestAnimationFrame(() => resolve(undefined));
      });
      return;
    }
    await new Promise<void>((resolve, reject) => {
      const timer = window.setTimeout(() => {
        paintWait.current = null;
        reject(new Error("That sample did not finish drawing."));
      }, 8000);
      paintWait.current = (drawn) => {
        if (drawn !== time) {
          return;
        }
        paintWait.current = null;
        window.clearTimeout(timer);
        window.requestAnimationFrame(() => resolve());
      };
      setFrameIndex(index);
    });
  }

  async function postExport(scene: string, path: string, payload: unknown) {
    const response = await fetch(`${apiBase()}/api/scenes/${encodeURIComponent(scene)}${path}`, {
      method: "POST",
      headers: {
        ...authHeaders(effectiveToken),
        "X-Coperceive-Request": "1",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    });
    if (!response.ok) {
      throw await requestError(response);
    }
    return (await response.json()) as {
      path?: unknown;
      capsules?: unknown;
      frames?: unknown;
      width?: unknown;
      height?: unknown;
      fps?: unknown;
      points?: unknown;
      boxes?: unknown;
      map_drawn?: unknown;
    };
  }

  async function downloadExported(relative: string) {
    const file =
      relative.endsWith(".mp4") ||
      relative.endsWith(".gif") ||
      relative.endsWith(".png") ||
      relative.endsWith(".svg") ||
      relative.endsWith(".pdf") ||
      relative.endsWith(".zip");
    if (!file) {
      return;
    }
    const response = await fetch(`${apiBase()}/api/files?path=${encodeURIComponent(relative)}`, {
      headers: authHeaders(effectiveToken),
    });
    if (!response.ok) {
      return;
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = relative.split("/").pop() ?? "sequence";
    link.click();
    URL.revokeObjectURL(url);
  }

  async function exportSequence(still: boolean) {
    if (!summary || exporting) {
      return;
    }
    const length = summary.times_us.length;
    const start = still ? frameIndex : exportStart - 1;
    const end = still ? frameIndex : exportEnd - 1;
    if (start < 0 || end < start || end >= length) {
      setExportNote("The sample range is outside this scene.");
      return;
    }
    const count = end - start + 1;
    if (exportSource === "view" && count > 60) {
      setExportNote("This view exports at most 60 samples. A camera can cover a longer range.");
      return;
    }
    const size = exportSizeChoice();
    const format = still ? "png" : exportFormat;

    let targetPath: string | null = null;
    if (isDesktop) {
      const defaultName = still
        ? `${summary.scene_id}_still_sample${frameIndex + 1}.png`
        : `${summary.scene_id}_clip_${exportSource.replace('/', '_')}_${exportStart}_to_${exportEnd}.${format}`;
      targetPath = await pickSavePath(defaultName, format);
      if (targetPath === null) {
        setExportNote("Export cancelled.");
        return;
      }
    }

    setExporting(true);
    setPlaying(false);
    setPlotNote("");
    setExportNote(still ? "Writing the still…" : "Writing the sequence…");
    try {
      const startUs = summary.times_us[start];
      const endUs = summary.times_us[end];
      let saved: { path?: unknown; frames?: unknown; width?: unknown; height?: unknown; fps?: unknown };
      if (exportSource === "view") {
        const stage = stageRef.current;
        if (!stage) {
          throw new Error("The view is not ready.");
        }
        const frames: string[] = [];
        for (let index = start; index <= end; index += 1) {
          const time = summary.times_us[index];
          if (typeof time !== "number") {
            throw new Error("That sample is not in the scene.");
          }
          setExportNote(`Drawing sample ${index + 1}…`);
          await waitForSample(index, time);
          const url = stage.captureView(size.width, size.height);
          frames.push(url.slice(url.indexOf(",") + 1));
        }
        saved = await postExport(summary.scene_id, "/export/view", {
          format,
          fps: exportFps,
          start_us: startUs,
          end_us: endUs,
          frames_b64: frames,
        });
      } else {
        const slash = exportSource.indexOf("/");
        saved = await postExport(summary.scene_id, "/export/sequence", {
          agent_id: exportSource.slice(0, slash),
          sensor_id: exportSource.slice(slash + 1),
          start_us: startUs,
          end_us: endUs,
          fps: exportFps,
          width: size.width,
          height: size.height,
          format,
        });
      }
      const path = typeof saved.path === "string" ? saved.path : "";
      if (isDesktop && targetPath) {
        await saveExportedFile(path);
        setLastSavedPath(targetPath);
        const fileName = targetPath.split("/").pop() ?? targetPath;
        setExportNote(
          `Wrote ${path} (${String(saved.frames)} frames, ${String(saved.width)}×${String(saved.height)} at ${String(saved.fps)} fps). Saved to ${fileName}.`,
        );
      } else {
        setExportNote(
          `Wrote ${path} (${String(saved.frames)} frames, ${String(saved.width)}×${String(saved.height)} at ${String(saved.fps)} fps).`,
        );
        await downloadExported(path);
      }
    } catch (error) {
      setExportNote(error instanceof Error ? error.message : "Export failed.");
    } finally {
      setExporting(false);
    }
  }

  async function exportPaper() {
    if (!summary || exporting) {
      return;
    }
    const fileName = `${summary.scene_id}-paper.zip`;
    let targetPath: string | null = null;
    if (isDesktop) {
      targetPath = await pickSavePath(fileName, "zip");
      if (targetPath === null) {
        setExportNote("Export cancelled.");
        return;
      }
    }
    setExporting(true);
    setPlotNote("");
    setPaperAddressProblem("");
    setPaperCapsules(null);
    setExportNote("Writing the paper export…");
    try {
      const when = summary.times_us[Math.min(frameIndex, Math.max(summary.times_us.length - 1, 0))];
      const slash = cameraId.indexOf("/");
      const frame =
        typeof when === "number"
          ? {
              scene_id: summary.scene_id,
              time_us: when,
              ...(slash > 0
                ? { agent_id: cameraId.slice(0, slash), sensor_id: cameraId.slice(slash + 1) }
                : {}),
            }
          : null;
      const saved = await postExport(
        summary.scene_id,
        "/export/paper",
        paperRequestBody(paperOptions, run?.evaluated ? run.run_id : null, frame, paperComparison),
      );
      const path = typeof saved.path === "string" ? saved.path : "";
      const savedName = targetPath ? (targetPath.split("/").pop() ?? fileName) : (path.split("/").pop() ?? fileName);
      if (isDesktop && targetPath && path) {
        await saveExportedFile(path);
        setLastSavedPath(targetPath);
      } else if (path) {
        await downloadExported(path);
      }
      setExportNote(paperSavedNote(savedName));
      setPaperCapsules(paperCapsuleReport(saved.capsules));
    } catch (error) {
      if (error instanceof RequestError && error.field === "capsule_base_url") {
        setPaperAddressProblem(error.message);
        setExportNote("The paper export was not written: check the capsules' web address below.");
        return;
      }
      setExportNote(error instanceof Error ? error.message : "Paper export failed.");
    } finally {
      setExporting(false);
    }
  }

  async function exportRerun() {
    if (!summary || exporting) {
      return;
    }
    let targetPath: string | null = null;
    if (isDesktop) {
      const defaultName = `${summary.scene_id}.rrd`;
      targetPath = await pickSavePath(defaultName, "rrd");
      if (targetPath === null) {
        setExportNote("Export cancelled.");
        return;
      }
    }
    setExporting(true);
    setPlotNote("");
    setExportNote("Writing the .rrd…");
    try {
      const response = await fetch(`${apiBase()}/api/scenes/${encodeURIComponent(summary.scene_id)}/export/rerun`, {
        method: "POST",
        headers: { ...authHeaders(effectiveToken), "X-Coperceive-Request": "1" },
      });
      if (!response.ok) {
        setExportNote(await errorDetail(response));
        return;
      }
      const body = (await response.json()) as { path?: unknown; samples?: unknown };
      const path = typeof body.path === "string" ? body.path : "";
      if (isDesktop && targetPath && path) {
        await saveExportedFile(path);
        setLastSavedPath(targetPath);
        const fileName = targetPath.split("/").pop() ?? targetPath;
        setExportNote(`Wrote ${path} (${String(body.samples)} samples). Saved to ${fileName}.`);
      } else {
        setExportNote(`Wrote ${String(body.path)} (${String(body.samples)} samples).`);
      }
    } catch (error) {
      setExportNote(error instanceof Error ? error.message : "Rerun export failed.");
    } finally {
      setExporting(false);
    }
  }

  async function savePlot(kind: "bev" | "overlay") {
    if (!summary || plotting) {
      return;
    }
    const when = summary.times_us[Math.min(frameIndex, Math.max(summary.times_us.length - 1, 0))];
    if (typeof when !== "number") {
      return;
    }
    const shown = summary.agents.filter((agent) => !hidden[agent.agent_id]).map((agent) => agent.agent_id);
    if (shown.length === 0) {
      setPlotNote("Show an agent to draw the plot.");
      return;
    }
    let agentId = "";
    let sensorId = "";
    if (kind === "overlay") {
      const slash = cameraId.indexOf("/");
      if (slash <= 0) {
        setPlotNote("Choose a camera for the overlay.");
        return;
      }
      agentId = cameraId.slice(0, slash);
      sensorId = cameraId.slice(slash + 1);
    }

    let targetPath: string | null = null;
    if (isDesktop) {
      const defaultName = `${summary.scene_id}_${kind}_sample${frameIndex + 1}.${plotFormat}`;
      targetPath = await pickSavePath(defaultName, plotFormat);
      if (targetPath === null) {
        setPlotNote("Export cancelled.");
        return;
      }
    }

    setPlotting(true);
    setExportNote("");
    setPlotNote(kind === "bev" ? "Drawing the bird's-eye plot…" : "Drawing the camera overlay…");
    try {
      const saved = await postExport(summary.scene_id, kind === "bev" ? "/export/bev" : "/export/overlay", {
        time_us: when,
        format: plotFormat,
        theme: appearance.theme,
        ...figureColourFields(appearance.colorBy, plotColours),
        points: appearance.points,
        boxes: appearance.boxes,
        map: appearance.map,
        box_style: appearance.boxStyle,
        hidden_classes: appearance.hiddenClasses,
        agents: shown,
        ...(kind === "overlay" ? { agent_id: agentId, sensor_id: sensorId } : {}),
        ...(kind === "bev" && run?.evaluated ? { run_id: run.run_id } : {}),
      });
      const path = typeof saved.path === "string" ? saved.path : "";
      const mapNote = saved.map_drawn === true ? ", map drawn" : "";
      setPlotAlt(kind === "bev" ? "Bird's-eye plot of the current sample" : "Camera overlay of the current sample");
      const response = await fetch(`${apiBase()}/api/files?path=${encodeURIComponent(path)}`, {
        headers: authHeaders(effectiveToken),
      });
      if (!response.ok) {
        return;
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      setPlotUrl((previous) => {
        if (previous) {
          URL.revokeObjectURL(previous);
        }
        return url;
      });
      if (isDesktop && targetPath) {
        await saveExportedFile(path);
        setLastSavedPath(targetPath);
        const fileName = targetPath.split("/").pop() ?? targetPath;
        setPlotNote(
          `Wrote ${path} (${String(saved.points)} points, ${String(saved.boxes)} boxes${mapNote}). Saved to ${fileName}.`,
        );
      } else {
        setPlotNote(
          `Wrote ${path} (${String(saved.points)} points, ${String(saved.boxes)} boxes${mapNote}).`,
        );
        if (!isDesktop) {
          const link = document.createElement("a");
          link.href = url;
          link.download = path.split("/").pop() ?? `plot.${plotFormat}`;
          link.click();
        }
      }
    } catch (error) {
      setPlotNote(error instanceof Error ? error.message : "Plot failed.");
    } finally {
      setPlotting(false);
    }
  }

  useEffect(() => {
    if (!summary) {
      return;
    }
    let cancelled = false;
    // The telemetry series reads every sample of the scene, and reads them again when Edit boxes
    // opens, closes or appends to a patch (frameSourceKey), so its box counts are the drawn boxes.
    // It must stop at the scene choice, not when the new summary lands: until then each loop
    // iteration would ask for another old-scene frame (the cache was already cleared), and those
    // requests queue the new scene behind them.
    const stillWanted = () => summary.scene_id === sceneIdRef.current;
    if (!stillWanted()) {
      return;
    }
    const times = summary.times_us;
    const waiters = telemetryResumeWaitersRef.current;
    const vehicleId = summary.agents.find((agent) => agent.agent_type === "vehicle")?.agent_id ?? "";
    void (async () => {
      const points: number[] = [];
      const speeds: number[] = [];
      const boxes: number[] = [];
      const agentSpeed: Record<string, number[]> = {};
      for (const agent of summary.agents) {
        agentSpeed[agent.agent_id] = [];
      }
      const markers: Marker[] = [];
      const sweeps: number[] = [];
      let previous: FrameDocument | null = null;
      let previousTime = 0;
      for (let index = 0; index < times.length; index += 1) {
        while (playingRef.current && !cancelled && stillWanted()) {
          await new Promise<void>((resolve) => {
            waiters.add(resolve);
          });
        }
        if (cancelled || !stillWanted()) {
          return;
        }
        const time = times[index];
        if (typeof time !== "number") {
          continue;
        }
        const frame = await cacheRef.current.loadFrame(summary.scene_id, time, effectiveToken);
        if (cancelled || !stillWanted()) {
          return;
        }
        let pointCount = 0;
        for (const sensor of frame.point_sensors) {
          if (appearance.points && !hidden[sensor.agent_id]) {
            pointCount += sensor.count;
          }
        }
        points.push(pointCount);
        sweeps.push(frame.point_sensors.filter((sensor) => sensor.count > 0).length);
        boxes.push(frame.boxes.filter((box) => boxShown(box, hidden, appearance)).length);
        for (const agent of summary.agents) {
          const current = frame.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
          const prior = previous?.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
          const value = isPose(current) && isPose(prior) ? speedMps(prior, current, time - previousTime) : null;
          agentSpeed[agent.agent_id]?.push(value ?? 0);
        }
        const lead = vehicleId ? agentSpeed[vehicleId] : undefined;
        speeds.push(lead && lead.length > 0 ? (lead[lead.length - 1] ?? 0) : 0);
        if (previous && time - previousTime > 150_000 && markers.length < 24) {
          markers.push({ index, label: "Time gap over 0.15 s" });
        }
        const vehicleNow = frame.agents.find((item) => item.agent_id === vehicleId)?.pose;
        const vehicleThen = previous?.agents.find((item) => item.agent_id === vehicleId)?.pose;
        for (const agent of summary.agents) {
          if (markers.length >= 24) {
            break;
          }
          const now = frame.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
          const then = previous?.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
          if (!isPose(then) && isPose(now)) {
            markers.push({ index, label: `${agent.agent_id} enters` });
          } else if (isPose(then) && !isPose(now)) {
            markers.push({ index, label: `${agent.agent_id} leaves` });
          } else if (
            agent.agent_id !== vehicleId &&
            isPose(now) &&
            isPose(vehicleNow) &&
            isPose(then) &&
            isPose(vehicleThen)
          ) {
            const far = (pose: Pose, origin: Pose) => Math.hypot(pose.tx - origin.tx, pose.ty - origin.ty);
            const wasOut = far(then, vehicleThen) > 80;
            const isOut = far(now, vehicleNow) > 80;
            if (wasOut !== isOut) {
              markers.push({
                index,
                label: `${agent.agent_id} ${isOut ? "leaves range" : "enters range"}`,
              });
            }
          }
        }
        previous = frame;
        previousTime = time;
        if (index >= 1) {
          for (const row of Object.values(agentSpeed)) {
            const next = row[1];
            if (typeof next === "number") {
              row[0] = next;
            }
          }
          const leadSpeed = speeds[1];
          if (typeof leadSpeed === "number") {
            speeds[0] = leadSpeed;
          }
        }
        if (index % 12 === 0 || index === times.length - 1) {
          setSeries({
            points: [...points],
            speeds: [...speeds],
            boxes: [...boxes],
            agentSpeed: Object.fromEntries(Object.entries(agentSpeed).map(([id, values]) => [id, [...values]])),
            markers: [...markers],
            sweeps: [...sweeps],
          });
        }
      }
    })().catch(() => undefined);
    return () => {
      cancelled = true;
      for (const resolve of waiters) resolve();
      waiters.clear();
    };
  }, [summary, effectiveToken, hidden, appearance, frameSourceKey]);

  useEffect(() => {
    if (!summary || !cameraFrame) {
      return;
    }
    if (summary.scene_id !== sceneIdRef.current) {
      return;
    }
    const times = summary.times_us;
    const index = times.findIndex((time) => time === cameraFrame.time_us);
    const neighbor = index > 0 ? index - 1 : index + 1;
    const neighborTime = times[neighbor];
    const currentTime = times[index];
    if (index < 0 || typeof neighborTime !== "number" || typeof currentTime !== "number" || neighbor === index) {
      return;
    }
    let cancelled = false;
    const frame = cameraFrame;
    void (async () => {
      const other = await cacheRef.current.loadFrame(summary.scene_id, neighborTime, effectiveToken);
      if (cancelled || summary.scene_id !== sceneIdRef.current) {
        return;
      }
      const next: Record<string, number> = {};
      for (const agent of summary.agents) {
        const here = frame.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
        const there = other.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
        if (!isPose(here) || !isPose(there)) {
          continue;
        }
        const value = index > 0 ? speedMps(there, here, currentTime - neighborTime) : speedMps(here, there, neighborTime - currentTime);
        if (value !== null) {
          next[agent.agent_id] = value;
        }
      }
      setLiveSpeed(next);
    })().catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [summary, cameraFrame, effectiveToken]);

  const last = summary ? Math.max(summary.times_us.length - 1, 0) : 0;
  const timeUs = summary?.times_us[Math.min(frameIndex, last)];
  const cameras = (summary?.sensors ?? []).filter((sensor) => sensor.modality === "camera");
  const viewpointLabel = VIEWPOINTS.find((item) => item.id === viewpoint)?.label ?? "Orbit";
  const categories = useMemo(() => {
    const names = new Set<string>();
    for (const box of cameraFrame?.boxes ?? []) {
      if (typeof box.category === "string" && box.category) {
        names.add(box.category);
      }
    }
    return [...names].sort();
  }, [cameraFrame]);

  const tone =
    /could not|incomplete|refused|failed/i.test(status) ? "bad" : /holding|no frustum|no map/i.test(status) ? "wait" : "live";
  function agentSpeed(agentId: string): number | null {
    const live = liveSpeed[agentId];
    if (typeof live === "number") {
      return live;
    }
    const row = series.agentSpeed[agentId];
    const sample = frameIndex > 0 ? row?.[frameIndex] : row?.[1];
    return typeof sample === "number" ? sample : null;
  }
  // The strip and the split view also show the images of cameras without a frustum.
  const stripCameras: StripCamera[] = cameraFrame
    ? [...cameraFrame.frustums, ...(cameraFrame.uncalibrated_cameras ?? [])]
    : [];
  const splitCamera =
    stripCameras.find((item) => cameraKey(item.agent_id, item.sensor_id) === appearance.splitCamera) ?? null;
  const splitPose = splitCamera ? cameraFrame?.agents.find((agent) => agent.agent_id === splitCamera.agent_id)?.pose : null;
  const splitHud = splitCamera
    ? {
        speed: formatSpeed(agentSpeed(splitCamera.agent_id)),
        heading: isPose(splitPose) ? headingDeg(splitPose) : 0,
        stamp: typeof timeUs === "number" ? formatClock(timeUs) : "0.0 s",
      }
    : null;
  function toggleSplit(key: string) {
    if (cameraKeysRef.current.includes(key)) {
      cameraKeyRef.current = key; // without a frustum there is no camera view to look from
      setCameraId(key);
    }
    setAppearance((current) => ({ ...current, splitCamera: current.splitCamera === key ? null : key }));
  }
  function onDividerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0) {
      return;
    }
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function onDividerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const row = event.currentTarget.parentElement;
    if (!row || !event.currentTarget.hasPointerCapture(event.pointerId)) {
      return;
    }
    const box = row.getBoundingClientRect();
    if (box.width <= 0) {
      return;
    }
    const next = Math.min(SPLIT_MAX, Math.max(SPLIT_MIN, (event.clientX - box.left) / box.width));
    setAppearance((current) => ({ ...current, splitRatio: next }));
  }

  const cameraChoices = useMemo(() => {
    const seen = new Set<string>();
    const rows: { key: string; agent: string; sensor: string }[] = [];
    for (const frustum of cameraFrame?.frustums ?? []) {
      const key = cameraKey(frustum.agent_id, frustum.sensor_id);
      if (seen.has(key)) {
        continue;
      }
      seen.add(key);
      rows.push({ key, agent: frustum.agent_id, sensor: frustum.sensor_id });
    }
    return rows;
  }, [cameraFrame]);
  cameraKeysRef.current = cameraChoices.map((row) => row.key);
  // What the Layers rows count at this sample, after the agent and class filters.
  const pointsNow =
    cameraFrame?.point_sensors
      .filter((sensor) => !hidden[sensor.agent_id])
      .reduce((sum, sensor) => sum + sensor.count, 0) ?? 0;
  const boxesNow = cameraFrame?.boxes.filter((box) => boxShown(box, hidden, appearance)).length ?? 0;
  const frustumsNow = cameraFrame?.frustums.filter((item) => !hidden[item.agent_id]).length ?? 0;
  const imagesOn = cameraChoices.filter((row) => showCameraImage(appearance, row.key)).length;
  onFrustumRef.current = (key) => {
    setAppearance((current) => toggleOneFrustumImage(current, key, cameraKeysRef.current));
  };

  const scheduleLayout = (update: Partial<LayoutSizes>) => {
    pendingLayoutRef.current = { ...pendingLayoutRef.current, ...update };
    if (resizeRafRef.current === null) {
      resizeRafRef.current = window.requestAnimationFrame(() => {
        resizeRafRef.current = null;
        const pending = pendingLayoutRef.current;
        pendingLayoutRef.current = {};
        setLayout((curr) => ({ ...curr, ...pending }));
      });
    }
  };

  const onLeftResizeDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStartRef.current = {
      panel: "left",
      startPos: e.clientX,
      startSize: layout.left_px,
    };
  };

  const onLeftResizeMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragStartRef.current || dragStartRef.current.panel !== "left") return;
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const delta = e.clientX - dragStartRef.current.startPos;
    const containerW = workspaceRef.current?.clientWidth;
    const next = clampLeft(dragStartRef.current.startSize + delta, containerW, layout.right_px);
    scheduleLayout({ left_px: next });
  };

  const onRightResizeDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStartRef.current = {
      panel: "right",
      startPos: e.clientX,
      startSize: layout.right_px,
    };
  };

  const onRightResizeMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragStartRef.current || dragStartRef.current.panel !== "right") return;
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const delta = dragStartRef.current.startPos - e.clientX;
    const containerW = workspaceRef.current?.clientWidth;
    const next = clampRight(dragStartRef.current.startSize + delta, containerW, layout.left_px);
    scheduleLayout({ right_px: next });
  };

  const onStripResizeDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    dragStartRef.current = {
      panel: "strip",
      startPos: e.clientY,
      startSize: layout.strip_px,
    };
  };

  const onStripResizeMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!dragStartRef.current || dragStartRef.current.panel !== "strip") return;
    if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const delta = dragStartRef.current.startPos - e.clientY;
    const containerH = stageDomRef.current?.clientHeight;
    const next = clampStrip(dragStartRef.current.startSize + delta, containerH);
    scheduleLayout({ strip_px: next });
  };

  const onResizeUp = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (dragStartRef.current) {
      dragStartRef.current = null;
      if (resizeRafRef.current !== null) {
        window.cancelAnimationFrame(resizeRafRef.current);
        resizeRafRef.current = null;
        const pending = pendingLayoutRef.current;
        pendingLayoutRef.current = {};
        setLayout((curr) => ({ ...curr, ...pending }));
      }
      try {
        e.currentTarget.releasePointerCapture(e.pointerId);
      } catch {}
      void sendStateRef.current();
    }
  };

  const onLeftReset = () => {
    setLayout((curr) => ({ ...curr, left_px: DEFAULT_LEFT_PX }));
    void sendStateRef.current();
  };

  const onRightReset = () => {
    setLayout((curr) => ({ ...curr, right_px: DEFAULT_RIGHT_PX }));
    void sendStateRef.current();
  };

  const onStripReset = () => {
    setLayout((curr) => ({ ...curr, strip_px: DEFAULT_STRIP_PX }));
    void sendStateRef.current();
  };

  const onLeftKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    e.stopPropagation();
    const step = e.shiftKey ? RESIZE_STEP_LARGE_PX : RESIZE_STEP_PX;
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, left_px: clampLeft(curr.left_px - step) }));
      void sendStateRef.current();
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      const containerW = workspaceRef.current?.clientWidth;
      setLayout((curr) => ({ ...curr, left_px: clampLeft(curr.left_px + step, containerW, layout.right_px) }));
      void sendStateRef.current();
    } else if (e.key === "Home") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, left_px: MIN_LEFT_PX }));
      void sendStateRef.current();
    } else if (e.key === "End") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, left_px: MAX_LEFT_PX }));
      void sendStateRef.current();
    } else if (e.key === "Enter") {
      e.preventDefault();
      onLeftReset();
    }
  };

  const onRightKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    e.stopPropagation();
    const step = e.shiftKey ? RESIZE_STEP_LARGE_PX : RESIZE_STEP_PX;
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      const containerW = workspaceRef.current?.clientWidth;
      setLayout((curr) => ({ ...curr, right_px: clampRight(curr.right_px + step, containerW, layout.left_px) }));
      void sendStateRef.current();
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, right_px: clampRight(curr.right_px - step) }));
      void sendStateRef.current();
    } else if (e.key === "Home") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, right_px: MIN_RIGHT_PX }));
      void sendStateRef.current();
    } else if (e.key === "End") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, right_px: MAX_RIGHT_PX }));
      void sendStateRef.current();
    } else if (e.key === "Enter") {
      e.preventDefault();
      onRightReset();
    }
  };

  const onStripKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    e.stopPropagation();
    const step = e.shiftKey ? RESIZE_STEP_LARGE_PX : RESIZE_STEP_PX;
    if (e.key === "ArrowUp") {
      e.preventDefault();
      const containerH = stageDomRef.current?.clientHeight;
      setLayout((curr) => ({ ...curr, strip_px: clampStrip(curr.strip_px + step, containerH) }));
      void sendStateRef.current();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, strip_px: clampStrip(curr.strip_px - step) }));
      void sendStateRef.current();
    } else if (e.key === "Home") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, strip_px: MIN_STRIP_PX }));
      void sendStateRef.current();
    } else if (e.key === "End") {
      e.preventDefault();
      setLayout((curr) => ({ ...curr, strip_px: MAX_STRIP_PX }));
      void sendStateRef.current();
    } else if (e.key === "Enter") {
      e.preventDefault();
      onStripReset();
    }
  };

  // Where the scene comes from, as the app knows it: the cluster over SSH, this
  // Mac's folder, or the server this page was loaded from.
  const connectionText = activeDatasetAbout?.server
    ? `Streaming over SSH from ${activeDatasetAbout.server}`
    : isDesktop
      ? `Local folder${dataBasename ? ` · ${dataBasename}` : ""}`
      : `Server · ${typeof window !== "undefined" ? window.location.host : ""}`;
  // In the crumb row, after the scene counter: the one part of the top bar that
  // gives way (ellipsis, full text in the tooltip) before anything overlaps.
  const connectionState = (
    <span className={`conn-state ${tone}`} title={status ? `${connectionText}\n${status}` : connectionText}>
      <i aria-hidden="true" />
      <span className="conn-text">{connectionText}</span>
    </span>
  );
  const sceneStem = sceneId.includes("-") ? sceneId.slice(0, sceneId.lastIndexOf("-")) : sceneId || "Scene";
  const crumb = (
    <div className="crumb">
      {isDesktop && !datasetAbout && (
        <div className="dataset-badge" title={dataRoot || undefined}>
          <span className="dataset-folder-icon" aria-hidden="true">📁</span>
          <span className="dataset-name">
            {sceneId === "demo-junction" || dataBasename === "demo-junction" || dataBasename === "Demo (synthetic)"
              ? "Demo (synthetic)"
              : (dataBasename || "Dataset")}
          </span>
          <button
            type="button"
            className="btn-open-dataset"
            onClick={triggerOpenFolder}
            aria-label={`Open dataset folder (${getModifierKey()}O)`}
            title={`Open dataset folder (${getModifierKey()}O)`}
          >
            Open…
          </button>
        </div>
      )}
      <span
        className="crumb-dataset"
        title={activeDatasetAbout?.server ? `${activeDatasetAbout.label} on ${activeDatasetAbout.server}` : undefined}
      >
        {activeDatasetAbout?.label || (sceneId && sceneStem !== sceneId ? sceneStem : "Scenes")}
      </span>
      <span className="crumb-sep" aria-hidden="true">/</span>
      <span className="scene-nav">
      {sceneOrder.length > 1 ? (
        <button
          type="button"
          className="icon ghost scene-step"
          disabled={!prevScene}
          aria-label="Previous scene (P)"
          title="Previous scene (P)"
          onClick={() => goScene(-1)}
        >
          ‹
        </button>
      ) : null}
      <Menu
        id="scene-id"
        ariaLabel="Scene"
        value={sceneId}
        options={
          sceneOrder.length === 0
            ? [{ value: "", label: "No scenes" }]
            : sceneOrder.map((id) => {
                if (readyScenes.has(id)) {
                  return { value: id, label: isLiveScene(id) ? LIVE_SCENE_LABEL : id };
                }
                // A scene of this dataset that the viewer cannot show yet.
                const state = activeDatasetStatuses[id];
                const note = state === "preparing" ? "preparing…" : state === "failed" ? "failed" : "not prepared";
                return { value: id, label: `${id} · ${note}` };
              })
        }
        onChange={(id) => {
          if (id === sceneId) {
            return;
          }
          if (!readyScenes.has(id)) {
            setSceneNotice({
              text:
                activeDatasetStatuses[id] === "preparing"
                  ? `${id} is being prepared. It opens here when it is ready.`
                  : `${id} is not prepared yet.`,
              next: null,
              prepare: activeDatasetStatuses[id] === "preparing" ? null : id,
            });
            return;
          }
          // Pause now, not when the new summary arrives: a playing scene keeps
          // prefetching frames, and over a slow link those queue ahead of the
          // request for the chosen scene.
          setPlaying(false);
          setFrameIndex(0);
          frameRef.current = 0;
          setSceneId(id);
        }}
      />
      {sceneOrder.length > 1 ? (
        <button
          type="button"
          className="icon ghost scene-step"
          disabled={!nextScene}
          aria-label="Next scene (N)"
          title="Next scene (N)"
          onClick={() => goScene(1)}
        >
          ›
        </button>
      ) : null}
      </span>
      {sceneOrder.length > 1 && sceneOrder.indexOf(sceneId) >= 0 ? (
        <span className="crumb-count num">
          {sceneOrder.indexOf(sceneId) + 1} of {sceneOrder.length}
        </span>
      ) : null}
      {connectionState}
    </div>
  );
  const actionTools = (
    <div className="top-actions">
      <button
        type="button"
        className="ghost"
        aria-label={isFullScreen ? "Exit full screen (Esc or F)" : "Enter full screen (F)"}
        title={isFullScreen ? "Exit full screen (Esc or F)" : "Enter full screen (F)"}
        onClick={() => setIsFullScreen((prev) => !prev)}
      >
        {isFullScreen ? "Exit Full Screen" : "Full Screen"}
      </button>
      <button
        type="button"
        className="ghost measure-toggle"
        aria-pressed={measure.state.active}
        aria-keyshortcuts="M"
        title={measure.state.active ? "Stop measuring and clear the measurement (M)" : "Measure a distance between two points (M)"}
        onClick={measure.toggle}
      >
        Measure
      </button>
      <button
        type="button"
        className="ghost"
        onClick={() => setExportOpen(true)}
        disabled={!summary || liveShown}
        title={liveShown ? "Record the live session, then export from the scene it becomes" : undefined}
      >
        Export
      </button>
      <button
        type="button"
        className="icon ghost"
        aria-label={appearance.theme === "dark" ? "Use light theme" : "Use dark theme"}
        aria-pressed={appearance.theme === "dark"}
        onClick={() => {
          userThemeOverrideRef.current = true;
          const next = appearance.theme === "dark" ? "light" : "dark";
          setAppearance((current) => ({ ...current, theme: next }));
          onTheme?.(next);
          saveThemeChoice(next);
        }}
      >
        {appearance.theme === "dark" ? <IconMoon /> : <IconSun />}
      </button>
    </div>
  );

  return (
    <div
      className={poster ? "viewer viewer-poster" : "viewer"}
      data-viewer-style={viewerStyle.style}
      data-overlay={VIEWER_STYLE_TOKENS[viewerStyle.style].overlay}
      style={{ fontFamily: VIEWER_STYLE_TOKENS[viewerStyle.style].font }}
    >
      {summary?.bundle ? <BundleBanner bundle={summary.bundle} /> : null}
      {datasetError && (
        <div className="dataset-error-banner" role="alert">
          <div className="dataset-error-content">
            <span className="dataset-error-icon" aria-hidden="true">⚠️</span>
            <span className="dataset-error-msg">{datasetError}</span>
          </div>
          <div className="dataset-error-actions">
            <button
              type="button"
              className="dataset-error-choose-btn"
              onClick={triggerOpenFolder}
              aria-label="Choose another dataset folder"
            >
              Choose another folder
            </button>
            <button
              type="button"
              className="dataset-error-dismiss-btn"
              onClick={() => setDatasetError(null)}
              aria-label="Dismiss error"
            >
              ×
            </button>
          </div>
        </div>
      )}
      {toast && (
        <div className="toast-container" role="status" aria-live="polite">
          <div className={`toast toast-${toast.type}`}>
            <span className="toast-text">{toast.text}</span>
            <button
              type="button"
              className="toast-close"
              onClick={() => setToast(null)}
              aria-label="Close notification"
            >
              ×
            </button>
          </div>
        </div>
      )}
      {slot ? createPortal(crumb, slot) : null}
      {actions ? createPortal(actionTools, actions) : null}
      <div ref={workspaceRef} className={isFullScreen ? "workspace is-fullscreen" : "workspace"}>
        <aside className="panel" aria-label="Layers and agents" style={{ width: `${layout.left_px}px` }}>
          <details open>
            <summary>
              Layers
              {pointsNow > 0 ? <span className="summary-meta num">{compactCount(pointsNow)} pts</span> : null}
            </summary>
            <div className="checks">
              <EyeToggle
                on={appearance.points}
                label="Points"
                meta={lidarNote(summary) ? null : compactCount(pointsNow)}
                onChange={() => setAppearance((current) => ({ ...current, points: !current.points }))}
              />
              <EyeToggle
                on={appearance.boxes}
                label="Boxes"
                meta={boxesNow}
                onChange={() => setAppearance((current) => ({ ...current, boxes: !current.boxes }))}
              />
              {capabilities.cameras ? (
                <EyeToggle
                  on={appearance.frustums}
                  label="Camera frustums"
                  meta={frustumsNow}
                  onChange={() => setAppearance((current) => ({ ...current, frustums: !current.frustums }))}
                />
              ) : null}
              {capabilities.cameras ? (
                <EyeToggle
                  on={appearance.frustumImages}
                  label="Frustum images"
                  meta={appearance.frustumImages && cameraChoices.length > 0 ? `${imagesOn} of ${cameraChoices.length}` : null}
                  onChange={() => setAppearance((current) => toggleFrustumImages(current))}
                />
              ) : null}
              {mapInfo?.available ? (
                <EyeToggle
                  on={appearance.map}
                  label="Road map"
                  meta={mapInfo?.map_name ? mapInfo.map_name.split("/").pop() : null}
                  onChange={() => setAppearance((current) => ({ ...current, map: !current.map }))}
                />
              ) : null}
              <EyeToggle
                on={appearance.axes}
                label="Axes"
                onChange={() => setAppearance((current) => ({ ...current, axes: !current.axes }))}
              />
              {appearance.frustumImages && capabilities.cameras ? (
                <Slider
                  label="Image opacity"
                  value={appearance.frustumOpacity}
                  min={0.15}
                  max={1}
                  step={0.05}
                  onChange={(value) => setAppearance((current) => ({ ...current, frustumOpacity: value }))}
                />
              ) : null}
              {lidarNote(summary) ? <p className="muted empty-state">Points: {lidarNote(summary)}</p> : null}
              {mapInfo && !mapInfo.available ? (
                <div className="muted empty-state">
                  <p style={{ margin: 0 }}>Map: {mapNoteFor(mapInfo)}</p>
                  {typeof window !== "undefined" &&
                  window.__COPERCEIVE_DESKTOP__ &&
                  mapInfo.map_name === "Carla/Maps/Town03" ? (
                    <div style={{ marginTop: "0.35rem" }}>
                      <button
                        type="button"
                        onClick={() => void installTown03Map()}
                        disabled={mapInstall?.busy === true}
                        title="Downloads the official CARLA 0.9.15 Town03 OpenDRIVE (pinned SHA-256), ingests it and aligns it to this scene. Licence: CARLA 0.9.15 README says the town assets are CC-BY (no version stated)."
                        style={{ marginTop: "0.2rem" }}
                      >
                        Download map for Town03 (CARLA 0.9.15, CC-BY)
                      </button>
                      <div style={{ fontSize: "0.68rem", marginTop: "0.2rem" }}>
                        <a
                          href="https://github.com/carla-simulator/carla/blob/0.9.15/README.md"
                          target="_blank"
                          rel="noreferrer"
                          style={{ color: "inherit" }}
                        >
                          Licence: CC-BY (CARLA 0.9.15 README; version not stated)
                        </a>
                        {mapInstall ? (
                          <div style={{ marginTop: "0.2rem" }}>
                            {mapInstall.error
                              ? `Could not install the map: ${mapInstall.error}`
                              : `${mapInstall.percent}% · ${mapInstall.message}`}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {capabilities.cameras ? (
              <details className="cam-fold">
                <summary>
                  Cameras
                  <span className="num">{camerasFoldCount(appearance, cameraChoices.map((row) => row.key))}</span>
                </summary>
                <div className="cam-actions">
                  <button type="button" onClick={() => setAppearance((current) => setAllFrustumImages(current))}>
                    All
                  </button>
                  <button type="button" onClick={() => setAppearance((current) => setNoFrustumImages(current))}>
                    None
                  </button>
                </div>
                <div className="cam-list">
                  {cameraChoices.length === 0 ? <p className="muted">No cameras in this sample.</p> : null}
                  {cameraChoices.map((row) => (
                    <EyeToggle
                      key={row.key}
                      on={showCameraImage(appearance, row.key)}
                      label={`${agentNames.get(row.agent) ?? row.agent} ${row.sensor}`}
                      onChange={() =>
                        setAppearance((current) =>
                          toggleOneFrustumImage(current, row.key, cameraChoices.map((item) => item.key)),
                        )
                      }
                    />
                  ))}
                </div>
              </details>
              ) : null}
            </div>
          </details>
          <details open>
            <summary>
              Agents
              {(summary?.agents.length ?? 0) > 0 ? (
                <span className="summary-meta num">
                  {(summary?.agents ?? []).filter((agent) => !hidden[agent.agent_id]).length} of {summary?.agents.length} shown
                </span>
              ) : null}
            </summary>
            <ul className="agent-list">
              {(summary?.agents ?? []).map((agent) => {
                const points =
                  cameraFrame?.point_sensors
                    .filter((sensor) => sensor.agent_id === agent.agent_id)
                    .reduce((sum, sensor) => sum + sensor.count, 0) ?? 0;
                return (
                  <li key={agent.agent_id}>
                    <SwatchToggle
                      on={!hidden[agent.agent_id]}
                      label={agentNames.get(agent.agent_id) ?? agent.agent_id}
                      title={agent.agent_id}
                      color={agentInk(agentInks, agent.agent_id).css}
                      meta={
                        <>
                          <span className="agent-role">{agentRole(agent.agent_type)}</span>
                          <span className="num agent-points" title={`${points} points at this sample`}>
                            {compactCount(points)}
                          </span>
                        </>
                      }
                      onChange={() =>
                        setHidden((current) => ({
                          ...current,
                          [agent.agent_id]: !current[agent.agent_id],
                        }))
                      }
                    />
                  </li>
                );
              })}
            </ul>
          </details>
          <details open>
            <summary>Appearance</summary>
            <div className="stack">
              <Segmented
                label="Colour by"
                value={appearance.colorBy === "seen" && !seenByAvailable ? "agent" : appearance.colorBy}
                options={[
                  { value: "agent", label: "Agent" },
                  { value: "class", label: "Class" },
                  ...(seenByAvailable ? [{ value: "seen", label: "Seen by" }] : []),
                ]}
                onChange={(value) =>
                  setAppearance((current) => ({
                    ...current,
                    colorBy: value === "class" || (value === "seen" && seenByAvailable) ? value : "agent",
                  }))
                }
              />
              <Segmented
                label="Boxes"
                value={appearance.boxStyle}
                options={[
                  { value: "wire", label: "Wire" },
                  { value: "solid", label: "Solid" },
                ]}
                onChange={(value) =>
                  setAppearance((current) => ({ ...current, boxStyle: value === "solid" ? "solid" : "wire" }))
                }
              />
              <Slider
                label="Point size"
                value={appearance.pointSize}
                min={1}
                max={4}
                step={1}
                valueText={`${appearance.pointSize} px`}
                onChange={(value) =>
                  setAppearance((current) => ({ ...current, pointSize: Math.round(value), pointSizeChosen: true }))
                }
              />
              <button
                type="button"
                className="ghost"
                onClick={() => setAppearance(defaultAppearance(viewerDefaultsRef.current.pointSize))}
              >
                Reset view
              </button>
            </div>
          </details>
          {liveShown ? (
            sources.length > 0 ? (
              <details open>
                <summary>Predictions</summary>
                <div className="stack">
                  <UnscoredControls
                    sources={sources}
                    hiddenSources={hiddenSources}
                    onToggleSource={(source) => setHiddenSources((current) => toggleIn(current, source))}
                    count={layer?.a.unscored ?? null}
                    score={appearance.predictionScore}
                    scores={scores}
                    onScore={(value) => setAppearance((current) => ({ ...current, predictionScore: value }))}
                  />
                </div>
              </details>
            ) : null
          ) : (
          <PredictionsBlock
            runs={summary ? runs : []}
            note={runs && runs.length === 0 ? runNote : livePredNote || liveSeries?.note || ""}
            runId={runId}
            onRun={(id) => {
              setRunId(id);
              setCompareId((current) => (current === id ? "" : current));
              setOutputChoice("");
              setEvalPick(null);
              dropRunNotes();
            }}
            compareId={activeCompare}
            onCompare={(id) => {
              setCompareId(id);
              dropRunNotes();
            }}
            outputKey={activeOutput ? outputKey(activeOutput.agent_id, activeOutput.source) : ""}
            onOutput={(key) => {
              setOutputChoice(key);
              dropRunNotes();
            }}
            sources={sources}
            hiddenSources={hiddenSources}
            onToggleSource={(source) => setHiddenSources((current) => toggleIn(current, source))}
            hiddenStatuses={hiddenStatuses}
            onToggleStatus={(chip) => setHiddenStatuses((current) => toggleIn(current, chip))}
            cooperative={cooperative}
            onToggleCooperative={(view) => setCooperative((current) => toggleIn(current, view))}
            counts={layer ? layer.a.counts : null}
            unscoredCount={layer ? layer.a.unscored : null}
            cooperativeCounts={evalSummary ? evalSummary.a.cooperative : null}
            score={minScore}
            chosenScore={appearance.predictionScore}
            scoreDefault={scoreDefault}
            scores={scores}
            onScore={(value) => setAppearance((current) => ({ ...current, predictionScore: value }))}
            token={effectiveToken}
          />
          )}
          {poster || liveShown ? null : (
            <ComparisonPanel
              on={comparisonOn}
              onToggle={() => {
                setComparisonOn((current) => !current);
                setDifferencePick({ pair: "", shown: NO_DIFFERENCES });
              }}
              runA={run?.evaluated ? run.run_id : ""}
              runB={activeCompare}
              doc={comparison.doc}
              note={comparison.note}
              agentId={activeOutput?.agent_id ?? ""}
              source={activeOutput?.source ?? ""}
              timeUs={livePred?.time_us ?? null}
              shown={comparison.doc ? differenceShown : NO_DIFFERENCES}
              onDifference={(kind) => setDifferencePick({ pair: comparisonPair, shown: toggleIn(differenceShown, kind) })}
              onAllDifferences={() => setDifferencePick({ pair: comparisonPair, shown: NO_DIFFERENCES })}
              split={splitOn}
              onSplit={() => setSplitOn((current) => !current)}
              splitA={split?.a ?? null}
              splitB={split?.b ?? null}
              name={(agentId) => agentNames.get(agentId) ?? agentId}
            />
          )}
          {poster || liveShown ? null : (
            <DisagreementPanel
              on={disagreeOn}
              onToggle={() => setDisagreeOn((current) => !current)}
              view={liveDisagree?.view ?? null}
              note={liveDisagree?.note ?? ""}
              name={(agentId) => agentNames.get(agentId) ?? agentId}
              previous={summary ? (summary.times_us[neighbourScored(disagreeScored, frameIndex, -1) ?? -1] ?? null) : null}
              next={summary ? (summary.times_us[neighbourScored(disagreeScored, frameIndex, 1) ?? -1] ?? null) : null}
              onJump={(time) => summary && goToViewLocation({ scene: summary.scene_id, timeUs: time })}
            />
          )}
          {poster || liveShown ? null : (
            <FeatureMapsPanel
              on={featureOn}
              onToggle={() => setFeatureOn((current) => !current)}
              index={featureIndex}
              note={featurePanelNote}
              missing={
                featureIndex?.stop === "not_here" ? (
                  <FeatureFetchControls
                    key={featureKey}
                    runId={featureIndex.run_id}
                    sceneId={featureIndex.scene_id}
                    onArrived={() => setFeatureArrivals((count) => count + 1)}
                  />
                ) : null
              }
              choice={featureChoice}
              onChoice={setFeatureWanted}
              plane={featureDrawn ? featurePlane : null}
              name={(agentId) => agentNames.get(agentId) ?? agentId}
            />
          )}
          {poster || liveShown ? null : (
            <ContributionPanel
              on={contribOn}
              onToggle={() => setContribOn((current) => !current)}
              runId={run?.evaluated ? run.run_id : ""}
              view={contribution.view}
              note={contribution.note}
              agentId={contribution.agentId}
              onAgent={contribution.setAgent}
              frame={contribution.frame}
              frameNote={contribution.frameNote}
              focus={contribution.focus}
              onFocus={goToChange}
              name={(agentId) => agentNames.get(agentId) ?? agentId}
              timeUs={frameTime}
              onJump={(time) => summary && goToViewLocation({ scene: summary.scene_id, timeUs: time })}
              token={effectiveToken}
            />
          )}
          {poster || liveShown || !faultStudioOn ? null : (
            <FaultStudioPanel
              sceneId={frameScene}
              timeUs={frameTime}
              token={effectiveToken}
              agents={studioSummary?.agents ?? []}
              sensors={studioSummary?.sensors ?? []}
              name={(agentId) => agentNames.get(agentId) ?? agentId}
              stageRef={stageRef}
              loadPoints={loadFaultPoints}
              hidden={hidden}
              pointsOn={appearance.points}
              pointSize={appearance.pointSize}
              inks={agentInks}
              runs={studioSummary ? runs : null}
              onCompare={(cleanRunId, faultedRunId) => {
                setRunId(cleanRunId);
                setCompareId(faultedRunId);
                setOutputChoice("");
                setEvalPick(null);
                setComparisonOn(true);
                dropRunNotes();
              }}
            />
          )}
          <details>
            <summary>Classes</summary>
            {categories.length === 0 ? <p className="muted">No classes in this sample.</p> : null}
            <div className="checks">
              {categories.map((category) => (
                <SwatchToggle
                  key={category}
                  on={!appearance.hiddenClasses.includes(category)}
                  label={category}
                  color={cssColor(classColor(category))}
                  onChange={() =>
                    setAppearance((current) => {
                      const next = new Set(current.hiddenClasses);
                      if (next.has(category)) {
                        next.delete(category);
                      } else {
                        next.add(category);
                      }
                      return { ...current, hiddenClasses: [...next] };
                    })
                  }
                />
              ))}
            </div>
          </details>
        </aside>
        <div
          className="panel-resizer panel-resizer-vertical panel-resizer-left"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize layers panel"
          aria-valuenow={Math.round(layout.left_px)}
          aria-valuemin={MIN_LEFT_PX}
          aria-valuemax={MAX_LEFT_PX}
          tabIndex={0}
          onPointerDown={onLeftResizeDown}
          onPointerMove={onLeftResizeMove}
          onPointerUp={onResizeUp}
          onDoubleClick={onLeftReset}
          onKeyDown={onLeftKeyDown}
        />
        <div ref={stageDomRef} className="stage">
      <div className={splitCamera ? "stage-row split" : "stage-row"} style={{ ["--split" as string]: appearance.splitRatio }}>
      <div className="viewport">
        <canvas
          ref={canvasRef}
          className={measure.state.active ? "viewer-canvas measuring" : "viewer-canvas"}
          tabIndex={0}
          aria-label="Scene view. Click here, then use Space to play and 1 through 5 for viewpoints."
          aria-describedby={measure.state.active ? MEASURE_HINT_ID : undefined}
          onPointerDown={() => canvasRef.current?.focus()}
        />
        <div className="label-host" />
        <div className="vignette" aria-hidden="true" />
        {webglDiag ? (
          <div className="webgl-missing" role="alert">
            <strong>
              3D view unavailable: this computer&apos;s graphics (WebGL) could not start. Camera images, boxes and scores still work.
            </strong>
            <p className="webgl-readout">{formatWebglGraphicsReadout(webglDiag)}</p>
            <p className="webgl-missing-actions">
              <button
                type="button"
                className="webgl-copy-link"
                data-testid="copy-webgl-diagnostics"
                onClick={() => {
                  void copyWebglDiagnostics(formatWebglDiagnosticsText(webglDiag)).then((ok) => {
                    if (ok) {
                      setWebglCopied(true);
                      window.setTimeout(() => setWebglCopied(false), 2000);
                    }
                  });
                }}
              >
                {webglCopied ? "Copied diagnostics" : "Copy diagnostics"}
              </button>
            </p>
            <p className="mono">{webglDiag.error}</p>
          </div>
        ) : null}
            {summary ? (
              <div className="scale-bar" ref={scaleBarRef} hidden aria-hidden="true">
                <b />
                <span />
              </div>
            ) : null}
            <div className="stage-chips">
            <div
              className="glass status-pill"
              title={summary ? `${summary.scene_id} · ${viewpointLabel} · t = ${typeof timeUs === "number" ? formatClock(timeUs) : "0.0 s"}` : undefined}
            >
              <i className={tone} aria-hidden="true" />
              {summary ? (
                <span className="chip-text">
                  <span className="chip-long">{viewpointLabel} · </span>t = {typeof timeUs === "number" ? formatClock(timeUs) : "0.0 s"}
                </span>
              ) : (
                <span className="chip-text">No scene</span>
              )}
            </div>
            <div className="view-row">
            <div
              className="glass view-pill"
              role="group"
              aria-label="Viewpoint"
              style={{ ["--count" as string]: shownViewpoints.length, ["--index" as string]: Math.max(0, shownViewpoints.findIndex((item) => item.id === viewpoint)) }}
            >
              <span className="view-slide" aria-hidden="true" />
              {shownViewpoints.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={viewpoint === item.id}
                  aria-checked={viewpoint === item.id}
                  aria-label={`${item.label} viewpoint (${item.shortcut})`}
                  aria-keyshortcuts={item.shortcut}
                  data-key={item.shortcut}
                  onClick={() => chooseViewpoint(item.id)}
                >
                  {item.id === "chase" ? "Chase" : item.label}
                </button>
              ))}
            </div>
            </div>
            <div className="chip-end">
            {isFullScreen ? (
              <div className="glass exit-pill">
                <button
                  type="button"
                  className="fullscreen-exit-btn"
                  onClick={() => setIsFullScreen(false)}
                  aria-label="Exit full screen (Esc or F)"
                >
                  Exit full screen <kbd>Esc</kbd>
                </button>
              </div>
            ) : null}
            {summary ? (
              <div className="glass frame-pill" title="The scene's world frame, and the width the view shows at its centre">
                <span className="chip-long">{summary.world_frame || "world"} frame</span>
                <span className="chip-long frame-sep"> · </span>
                <span className="frame-extent" ref={extentRef} />
              </div>
            ) : null}
            </div>
            {missing.length > 0 ? (
              <ul className="glass empty-pill" aria-label="Missing data">
                {missing.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            ) : null}
            {isFullScreen && measure.state.active ? <MeasureStageNote state={measure.state} view={measure.view} /> : null}
            </div>
            <div
              className="glass legend"
              aria-label="Legend"
              style={
                {
                  "--seen-both": VIEWER_STYLE_TOKENS[viewerStyle.style].seen.both,
                  "--seen-ego": VIEWER_STYLE_TOKENS[viewerStyle.style].seen.ego,
                  "--seen-other": VIEWER_STYLE_TOKENS[viewerStyle.style].seen.other,
                } as CSSProperties
              }
            >
              {appearance.colorBy === "seen" && seenByAvailable ? (
                <>
                  <span>
                    <i className="seen-swatch both" /> Both
                  </span>
                  <span>
                    <i className="seen-swatch ego" /> Ego only
                  </span>
                  <span>
                    <i className="seen-swatch other" /> {otherSeenLabel(summary?.agents.map((agent) => agent.agent_type) ?? [])}
                  </span>
                </>
              ) : (
                <>
                  {legendAgents.slice(0, AGENT_PALETTE.length).map((agent) => (
                    <span key={agent.agent_id}>
                      <i style={{ background: agentInk(agentInks, agent.agent_id).css }} />{" "}
                      {agentNames.get(agent.agent_id) ?? agent.agent_id}
                    </span>
                  ))}
                  {legendAgents.length > AGENT_PALETTE.length ? (
                    <span>
                      <i style={{ background: AGENT_FALLBACK }} /> +{legendAgents.length - AGENT_PALETTE.length} more (grey)
                    </span>
                  ) : null}
                </>
              )}
              <span>
                <i style={{ background: "#c6f3dc" }} /> Lane
              </span>
              {run?.evaluated
                ? STATUS_CHIPS.map((chip) => (
                    <span key={chip}>
                      <LineSample chip={chip} /> {STATUS_WORDS[chip]}
                    </span>
                  ))
                : null}
              {unscored && sources.length > 0 ? (
                <span>
                  <LineSample chip="unscored" /> {STATUS_WORDS.unscored}
                </span>
              ) : null}
            </div>
          </div>
          {splitCamera && cameraFrame && summary ? (
            <>
              <div
                className="split-divider"
                role="separator"
                aria-orientation="vertical"
                aria-label="Resize the camera view"
                aria-valuenow={Math.round(appearance.splitRatio * 100)}
                onPointerDown={onDividerDown}
                onPointerMove={onDividerMove}
              />
              <CameraSplit
                token={effectiveToken}
                sceneId={summary.scene_id}
                timeUs={cameraFrame.time_us}
                nextTimeUs={summary.times_us[frameIndex + 1] ?? null}
                camera={splitCamera}
                boxes={cameraFrame.boxes}
                pointSensors={cameraFrame.point_sensors}
                inks={agentInks}
                names={agentNames}
                hidden={hidden}
                cacheRef={cacheRef}
                hud={splitHud}
                onClose={() => setAppearance((current) => ({ ...current, splitCamera: null }))}
                imagesAvailable={imageNote(summary) === null}
                missingText={imageNote(summary) ? `No image: ${imageNote(summary)}` : "No image file for this sample."}
              />
            </>
          ) : null}
          </div>
          {cameraFrame && summary && appearance.stripOpen ? (
            <div
              className="panel-resizer panel-resizer-horizontal panel-resizer-strip"
              role="separator"
              aria-orientation="horizontal"
              aria-label="Resize camera strip"
              aria-valuenow={Math.round(layout.strip_px)}
              aria-valuemin={MIN_STRIP_PX}
              aria-valuemax={MAX_STRIP_PX}
              tabIndex={0}
              onPointerDown={onStripResizeDown}
              onPointerMove={onStripResizeMove}
              onPointerUp={onResizeUp}
              onDoubleClick={onStripReset}
              onKeyDown={onStripKeyDown}
            />
          ) : null}
          {cameraFrame && summary ? (
            <CameraStrip
              token={effectiveToken}
              sceneId={summary.scene_id}
              timeUs={cameraFrame.time_us}
              nextTimeUs={summary.times_us[frameIndex + 1] ?? null}
              frustums={stripCameras}
              inks={agentInks}
              names={agentNames}
              open={appearance.stripOpen}
              playing={playing}
              onToggleOpen={() => setAppearance((current) => ({ ...current, stripOpen: !current.stripOpen }))}
              splitKey={appearance.splitCamera}
              onSplit={toggleSplit}
              imagesAvailable={imageNote(summary) === null}
              missingText={imageNote(summary) ? `No image: ${imageNote(summary)}` : "No image file for this sample."}
              imageOn={(key) => showCameraImage(appearance, key)}
              onToggleImage={(key) =>
                setAppearance((current) => toggleOneFrustumImage(current, key, cameraKeysRef.current))
              }
              heightPx={layout.strip_px}
              focusAgent={focusAgent}
              onSwitchAgent={setFocusAgent}
              mode={stripMode}
              onMode={setStripMode}
              selectedKey={appearance.splitCamera ?? (viewpoint === "camera" ? cameraId || null : null)}
              boxCount={(camera) =>
                hasFrustum(camera) ? boxesInView(camera, cameraFrame.boxes.filter((box) => boxShown(box, hidden, appearance))) : null
              }
            />
          ) : null}
          {sceneNotice ? (
            <div className="scene-notice" role="status">
              <span>{sceneNotice.text}</span>
              {sceneNotice.next ? (
                <button type="button" className="ghost" onClick={() => goScene(1)}>
                  View next scene (N)
                </button>
              ) : null}
              {sceneNotice.prepare ? (
                <button
                  type="button"
                  className="ghost"
                  onClick={() => {
                    const target = sceneNotice.prepare;
                    if (!target) return;
                    void prepareSceneInMainWindow(target).then((shown) =>
                      setSceneNotice({
                        text: shown
                          ? `Confirm the preparation of ${target} in the main window. It opens here when it is ready.`
                          : `Open the dataset in the main window to prepare ${target}.`,
                        next: null,
                        prepare: null,
                      }),
                    );
                  }}
                >
                  Prepare &amp; open {sceneNotice.prepare}
                </button>
              ) : null}
              <button type="button" className="icon ghost" aria-label="Dismiss" onClick={() => setSceneNotice(null)}>
                ×
              </button>
            </div>
          ) : null}
          <p className="status-line">
            {status}
            {placeNote && placeNote.scene === sceneKey
              ? `${placeNote.index === frameIndex ? placeNote.sample : ""}${placeNote.place}${placeNote.runs}`
              : ""}
          </p>
          {streamSettings.showStreamStats && streamStats ? (
            <p
              className="stream-stats num"
              data-testid="stream-stats"
              style={{
                margin: 0,
                padding: "2px 16px 6px",
                background: "var(--panel)",
                color: "var(--muted)",
                fontSize: "10.5px",
                fontVariantNumeric: "tabular-nums",
                whiteSpace: "nowrap",
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {`buffer ${streamStats.bufferedSeconds.toFixed(1)} s / ${streamStats.targetSeconds} s · ${streamStats.mbPerSecond.toFixed(1)} MB/s · frame load p50 ${
                streamStats.loadP50 === null ? "—" : `${Math.round(streamStats.loadP50)} ms`
              } · p95 ${streamStats.loadP95 === null ? "—" : `${Math.round(streamStats.loadP95)} ms`} · cache ${streamStats.cacheMegabytes.toFixed(
                0,
              )} MB · ${streamStats.readyFrames} samples ready · ${streamStats.cancelledRequests} cancelled`}
            </p>
          ) : null}
          <Timeline
            length={summary?.times_us.length ?? 0}
            index={Math.min(frameIndex, last)}
            timeUs={typeof timeUs === "number" ? timeUs : null}
            times={summary?.times_us ?? []}
            playing={playing}
            buffering={buffering}
            bufferedAheadUs={bufferProgress.bufferedAheadUs}
            bufferTargetUs={bufferProgress.targetUs}
            speed={speed}
            loop={loop}
            disabled={!summary || (summary.times_us.length < 2)}
            boxes={series.boxes}
            markers={series.markers}
            sweepGaps={findSweepGaps(series.sweeps, (summary?.point_sweeps ?? 0) > 0 || series.sweeps.some((count) => count > 0))}
            evalSeries={evalSeries}
            evalCompare={evalCompare}
            disagreementMarks={disagreeScored}
            featureRanges={featureTimeline.ranges}
            featureStop={featureTimeline.stop}
            onIndex={(index) => {
              releaseStall();
              setPlaying(false);
              setFrameIndex(index);
            }}
            onStep={(delta) => {
              releaseStall();
              setPlaying(false);
              setFrameIndex((current) => stepIndex(current, delta, lengthRef.current, loop));
            }}
            onToggle={handleTogglePlay}
            onSpeed={setSpeed}
            onLoop={handleToggleLoop}
          />
        </div>
        <div
          className="panel-resizer panel-resizer-vertical panel-resizer-right"
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize telemetry panel"
          aria-valuenow={Math.round(layout.right_px)}
          aria-valuemin={MIN_RIGHT_PX}
          aria-valuemax={MAX_RIGHT_PX}
          tabIndex={0}
          onPointerDown={onRightResizeDown}
          onPointerMove={onRightResizeMove}
          onPointerUp={onResizeUp}
          onDoubleClick={onRightReset}
          onKeyDown={onRightKeyDown}
        />
        <aside className="panel panel-right" aria-label="Agent telemetry" style={{ width: `${layout.right_px}px` }}>
              {liveShown ? (
                <LivePanel
                  live={live}
                  frame={cameraFrame?.scene_id === sceneId ? cameraFrame : null}
                  name={(agentId) => agentNames.get(agentId) ?? agentId}
                  following={frameIndex >= last && !playing}
                  onNewest={() => {
                    releaseStall();
                    setPlaying(false);
                    setFrameIndex(last);
                  }}
                  onSaved={() => setSceneListRev((rev) => rev + 1)}
                  onOpen={(id, run) => goToViewLocation({ scene: id, predictions: run ?? undefined })}
                />
              ) : null}
              <SceneCard summary={summary} frame={cameraFrame} evalSummary={evalSummary} />
              <Inspector
                pick={pick}
                frame={cameraFrame}
                summary={summary}
                token={effectiveToken}
                cache={cacheRef.current}
                evalPick={liveEvalPick}
                gtDetail={gtDetail}
                onClear={() => {
                  setPick(null);
                  setEvalPick(null);
                }}
              />
              {boxEditing && !liveShown && summary && summary.scene_id === sceneId ? (
                <AnnotationEditPanel
                  key={summary.scene_id}
                  sceneId={summary.scene_id}
                  library={sceneLibrary}
                  scenes={scenes}
                  frame={cameraFrame && cameraFrame.scene_id === summary.scene_id ? cameraFrame : null}
                  agents={summary.agents}
                  times={summary.times_us}
                  playheadUs={timeUs ?? null}
                  onJump={(time) => goToViewLocation({ scene: summary.scene_id, timeUs: time })}
                  names={agentNames}
                  runs={runs}
                  runNote={runNote}
                  shownRun={runId}
                  pick={pick}
                  token={effectiveToken}
                  onPick={choosePick}
                  onSource={changeFrameSource}
                  onPause={() => {
                    releaseStall();
                    setPlaying(false);
                  }}
                />
              ) : null}
              {measure.state.active ? (
                <MeasurePanel
                  state={measure.state}
                  view={measure.view}
                  names={agentNames}
                  worldFrame={summary?.world_frame ?? ""}
                  onClear={measure.clear}
                />
              ) : null}
              <Radar
                frame={cameraFrame}
                pick={pick}
                types={agentTypes}
                inks={agentInks}
                names={agentNames}
                focus={focusAgent}
                open={appearance.radarOpen}
                onToggle={() => setAppearance((current) => ({ ...current, radarOpen: !current.radarOpen }))}
              />
              <PoseInspector
                summary={summary && summary.scene_id === sceneId ? summary : null}
                index={Math.min(frameIndex, last)}
                log={poseLog}
                cache={cacheRef}
                token={effectiveToken}
                onIndex={(index) => {
                  releaseStall();
                  setPlaying(false);
                  setFrameIndex(index);
                }}
              />
              {liveShown ? null : (
              <>
              <PayloadPanel
                summary={summary && summary.scene_id === sceneId ? summary : null}
                index={Math.min(frameIndex, last)}
                run={runs === null ? undefined : (run?.run_id ?? null)}
                token={effectiveToken}
                onIndex={(index) => {
                  releaseStall();
                  setPlaying(false);
                  setFrameIndex(index);
                }}
              />
              <AccuracyBytesPanel runs={runs} token={effectiveToken} onOpen={() => setPlaying(false)} />
              <FailuresPanel run={runs === null ? undefined : (run?.run_id ?? null)} runs={runs ?? []} token={effectiveToken} />
              </>
              )}
              <details className="side-fold">
                <summary>Telemetry</summary>
              {(!summary || (summary.agents ?? []).filter((agent) => !hidden[agent.agent_id]).length === 0) ? (
                <PanelState
                  compact
                  kind="empty"
                  title={PANEL_DEFINITIONS.telemetry.empty.title}
                  description={PANEL_DEFINITIONS.telemetry.empty.description}
                  actionLabel={PANEL_DEFINITIONS.telemetry.empty.actionLabel}
                  onAction={() => setHidden({})}
                />
              ) : (
                (summary?.agents ?? []).filter((agent) => !hidden[agent.agent_id]).map((agent) => {
                const pose = cameraFrame?.agents.find((item) => item.agent_id === agent.agent_id)?.pose;
                const sampleSpeed = agentSpeed(agent.agent_id);
                const history = series.agentSpeed[agent.agent_id] ?? [];
                const paths = sparkPaths(history, 22);
                const points =
                  cameraFrame?.point_sensors
                    .filter((sensor) => sensor.agent_id === agent.agent_id)
                    .reduce((sum, sensor) => sum + sensor.count, 0) ?? 0;
                const ink = agentInk(agentInks, agent.agent_id).css;
                return (
                  <article key={agent.agent_id} className="tele">
                    <header>
                      <i style={{ background: ink }} aria-hidden="true" />
                      <strong title={agent.agent_id}>{agentNames.get(agent.agent_id) ?? agent.agent_id}</strong>
                      <span>{agent.agent_type}</span>
                    </header>
                    <dl>
                      <div className="span-2">
                        <dt>Speed</dt>
                        <dd className="num">{formatSpeed(sampleSpeed)}</dd>
                      </div>
                      <div>
                        <dt>Heading</dt>
                        <dd className="num">{formatHeading(isPose(pose) ? headingDeg(pose) : null)}</dd>
                      </div>
                      {agent.agent_type === "uav" && isPose(pose) ? (
                        <div>
                          <dt>Altitude</dt>
                          <dd className="num">{pose.tz.toFixed(1)} m</dd>
                        </div>
                      ) : null}
                      <div>
                        <dt>Points</dt>
                        <dd className="num">{points}</dd>
                      </div>
                    </dl>
                    <svg className="tele-spark" viewBox="0 0 100 22" preserveAspectRatio="none" aria-hidden="true">
                      <path d={paths.area} fill={ink} opacity="0.18" />
                      <path d={paths.line} stroke={ink} />
                    </svg>
                  </article>
                );
              }))}
              </details>
            </aside>
      </div>
      <ExportDialog
        open={exportOpen}
        onClose={() => {
          setExportOpen(false);
          setLinkNote(null);
        }}
        detail={run?.evaluated ? `The bird's-eye figure also draws prediction run ${run.run_id}.` : undefined}
      >
        <div className="plot-bar link-bar">
          <button type="button" className="ghost copy-link" onClick={copyLink} disabled={placeShown === null}>
            Copy link
          </button>
          <span className="muted link-note" role="status" style={{ flex: "1 1 240px", overflowWrap: "anywhere" }}>
            {linkNote ?? linkHint(placeShown)}
          </span>
        </div>
        <div className="export-bar">
          <Menu
            id="export-source"
            label="Source"
            value={exportSource}
            options={[
              { value: "view", label: "This view" },
              ...cameras.map((sensor) => {
                const key = cameraKey(sensor.agent_id, sensor.sensor_id);
                return { value: key, label: `${sensor.sensor_id} · ${sensor.agent_id}` };
              }),
            ]}
            onChange={setExportSource}
          />
          <Menu
            id="export-format"
            label="Format"
            value={exportFormat}
            options={[
              { value: "mp4", label: "MP4" },
              { value: "gif", label: "GIF" },
              { value: "png", label: "PNG frames" },
            ]}
            onChange={(value) => {
              if (value === "mp4" || value === "gif" || value === "png") {
                setExportFormat(value);
              }
            }}
          />
          <Menu
            id="export-fps"
            label="fps"
            value={String(exportFps)}
            options={EXPORT_FPS.map((item) => ({ value: String(item), label: String(item) }))}
            onChange={(value) => setExportFps(Number(value))}
          />
          <Menu
            id="export-size"
            label="Size"
            value={exportSize}
            options={EXPORT_SIZES.map((item) => ({ value: item.id, label: item.label }))}
            onChange={setExportSize}
          />
          <label htmlFor="export-start">
            From
            <input
              id="export-start"
              type="number"
              min={1}
              max={summary ? summary.times_us.length : 1}
              value={exportStart}
              onChange={(event) => {
                const next = Number(event.target.value);
                if (Number.isInteger(next)) {
                  setExportStart(next);
                }
              }}
            />
          </label>
          <label htmlFor="export-end">
            To
            <input
              id="export-end"
              type="number"
              min={1}
              max={summary ? summary.times_us.length : 1}
              value={exportEnd}
              onChange={(event) => {
                const next = Number(event.target.value);
                if (Number.isInteger(next)) {
                  setExportEnd(next);
                }
              }}
            />
          </label>
          <button type="button" className="ghost" onClick={() => void exportSequence(true)} disabled={!summary || exporting}>
            Save still
          </button>
          <button type="button" className="ghost" onClick={() => void exportSequence(false)} disabled={!summary || exporting}>
            Export sequence
          </button>
        </div>
        <div className="plot-bar">
          <Menu
            id="plot-format"
            label="Plot"
            value={plotFormat}
            options={[
              { value: "png", label: "PNG" },
              { value: "svg", label: "SVG" },
            ]}
            onChange={(value) => {
              if (value === "png" || value === "svg") {
                setPlotFormat(value);
              }
            }}
          />
          <Menu
            id="plot-colour-by"
            label="Colour agents by"
            value={plotColours}
            options={AGENT_COLOUR_OPTIONS}
            onChange={(value) => {
              if (isAgentColourMode(value)) {
                setPlotColours(value);
              }
            }}
          />
          <button type="button" className="ghost" onClick={() => void savePlot("bev")} disabled={!summary || plotting}>
            Bird's-eye
          </button>
          <button
            type="button"
            className="ghost"
            onClick={() => void savePlot("overlay")}
            disabled={!summary || plotting || cameras.length === 0}
          >
            Camera overlay
          </button>
          <button type="button" className="ghost" onClick={() => void exportRerun()} disabled={!summary || exporting}>
            Export Rerun
          </button>
        </div>
        <p id="plot-colour-note" className="paper-note">
          {AGENT_COLOUR_NOTE}
          {appearance.colorBy === "seen" && seenByAvailable ? ` ${SEEN_BY_FIGURE_NOTE}` : ""}
        </p>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "1rem", marginTop: "0.8rem" }}>
          <p className="muted" style={{ margin: 0 }}>
            {exportNote || plotNote || "Sequence, still, bird's-eye, camera overlay, and Rerun use the current sample and layers."}
          </p>
          {lastSavedPath && isDesktop && (
            <button
              type="button"
              className="ghost"
              onClick={() => void revealInFinder(lastSavedPath)}
              style={{ whiteSpace: "nowrap", flexShrink: 0 }}
              aria-label={`Show exported file in ${getRevealLabel()}`}
            >
              {getRevealLabel()}
            </button>
          )}
        </div>
        <PaperExportPanel
          options={paperOptions}
          disabled={!summary || exporting}
          runA={run?.evaluated ? run.run_id : ""}
          comparison={paperComparison}
          addressProblem={paperAddressProblem}
          capsuleReport={paperCapsules}
          onChange={(next) => {
            setPaperOptions(next);
            setPaperAddressProblem("");
          }}
          onExport={() => void exportPaper()}
        />
        {plotUrl ? <img className="plot-preview" src={plotUrl} alt={plotAlt} /> : null}
      </ExportDialog>
    </div>
  );
}
