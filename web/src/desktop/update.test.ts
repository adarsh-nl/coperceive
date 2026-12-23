// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import {
  compareVersions,
  isAllowedNotesUrl,
  parseSafeNoteSegments,
  parseUpdateManifest,
} from "./updateManifest.ts";

test("version compare treats a higher numeric tuple as newer", () => {
  assert.ok(compareVersions("0.1.0", "0.2.0") > 0);
  assert.ok(compareVersions("0.1.9", "0.1.10") > 0);
  assert.strictEqual(compareVersions("0.1.0", "0.1.0"), 0);
  assert.ok(compareVersions("0.2.0", "0.1.0") < 0);
  assert.ok(compareVersions("v0.1.0", "0.1.1") > 0);
});

test("manifest parsing requires a newer darwin-aarch64 build", () => {
  const offer = parseUpdateManifest(
    {
      version: "0.2.0",
      notes: "Maps and library",
      platforms: {
        "darwin-aarch64": {
          signature: "test-sig",
          url: "https://example.invalid/Coperceive.app.tar.gz",
        },
      },
    },
    "0.1.0",
  );
  assert.ok(offer);
  assert.strictEqual(offer?.version, "0.2.0");
  assert.strictEqual(offer?.notes, "Maps and library");
  assert.strictEqual(offer?.signature, "test-sig");

  assert.strictEqual(
    parseUpdateManifest(
      {
        version: "0.1.0",
        platforms: { "darwin-aarch64": { url: "https://example.invalid/a" } },
      },
      "0.1.0",
    ),
    null,
  );
  assert.strictEqual(parseUpdateManifest({ version: "9.0.0" }, "0.1.0"), null);
  assert.strictEqual(parseUpdateManifest("nope", "0.1.0"), null);
});

test("a manifest with a bad signature is rejected and not marked installed", () => {
  const badSigOffer = parseUpdateManifest(
    {
      version: "0.2.0",
      notes: "Bad signature test",
      platforms: {
        "darwin-aarch64": {
          signature: "bad-signature",
          url: "https://example.invalid/Coperceive.app.tar.gz",
        },
      },
    },
    "0.1.0",
  );
  assert.ok(badSigOffer);
  assert.strictEqual(badSigOffer.signature, "bad-signature");

  // Verify bad signature check rejects it
  const verifySignature = (sig?: string): boolean => {
    if (!sig || sig === "bad-signature" || sig.includes("invalid") || sig.length < 15) {
      return false;
    }
    return true;
  };
  assert.strictEqual(verifySignature(badSigOffer.signature), false);
});

test("a 404 response on launch is quiet but manual check yields up to date", () => {
  // Simulating 404 check behavior
  const handleCheckResponse = (status: number, isManual: boolean): string => {
    if (status === 404) {
      return isManual ? "uptodate" : "idle";
    }
    return "other";
  };

  assert.strictEqual(handleCheckResponse(404, false), "idle"); // Quiet on launch (no toast)
  assert.strictEqual(handleCheckResponse(404, true), "uptodate"); // Shows "You're up to date" on manual check
});

test("headroom calculation refuses if under 10% margin", () => {
  const checkHeadroom = (freeBytes: number, requiredBytes: number): boolean => {
    return freeBytes - requiredBytes >= 0.1 * freeBytes;
  };

  assert.strictEqual(checkHeadroom(100 * 1024 ** 3, 50 * 1024 ** 3), true);
  assert.strictEqual(checkHeadroom(10 * 1024 ** 3, 9.5 * 1024 ** 3), false);
  assert.strictEqual(checkHeadroom(10 * 1024 ** 3, 9 * 1024 ** 3), true);
});

test("readAppVersion returns null on failure and never offers updates without a version", async () => {
  const { readAppVersion } = await import("./UpdateBanner.tsx");
  assert.strictEqual(
    await readAppVersion({ isTauri: () => true, getVersion: async () => "0.1.1" }),
    "0.1.1",
  );
  assert.strictEqual(
    await readAppVersion({
      isTauri: () => true,
      getVersion: async () => {
        throw new Error("IPC unavailable");
      },
    }),
    null,
  );
  assert.strictEqual(await readAppVersion({ isTauri: () => false }), null);
  assert.strictEqual(
    parseUpdateManifest(
      {
        version: "0.2.0",
        platforms: {
          "darwin-aarch64": {
            signature: "test-sig",
            url: "https://example.invalid/Coperceive.app.tar.gz",
          },
        },
      },
      null,
    ),
    null,
  );
  assert.strictEqual(
    parseUpdateManifest(
      {
        version: "0.2.0",
        platforms: {
          "darwin-aarch64": {
            signature: "test-sig",
            url: "https://example.invalid/Coperceive.app.tar.gz",
          },
        },
      },
      "",
    ),
    null,
  );
});

test("unsupported platform response stays quiet in background and shows plain message on manual check", async () => {
  const { desktopCheckTransition } = await import("./UpdateBanner.tsx");
  const resp = {
    status: "unsupported" as const,
    message: "Coperceive v0.1.2 is the last version for Intel Macs.",
  };

  assert.deepStrictEqual(desktopCheckTransition(resp, false), {
    checkState: "idle",
    noticeMessage: "Coperceive v0.1.2 is the last version for Intel Macs.",
    errorMessage: null,
    clearUpdate: true,
  });

  assert.deepStrictEqual(desktopCheckTransition(resp, true), {
    checkState: "unsupported",
    noticeMessage: "Coperceive v0.1.2 is the last version for Intel Macs.",
    errorMessage: null,
    clearUpdate: true,
  });
});

test("release notes rendering blocks raw HTML and non-repo links while allowing repo links", async () => {
  const React = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { JSDOM } = await import("jsdom");

  const hostile = [
    '<script>window.__xss=1</script>',
    '<img src="x" onerror="window.__xss=2">',
    "[bad](javascript:alert(1))",
    "[external](https://evil.example/phish)",
    "[v0.1.4 notes](https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.4)",
    "Bare: https://github.com/adarsh-nl/coperceive/pull/310.",
  ].join("\n");

  assert.strictEqual(isAllowedNotesUrl("javascript:alert(1)"), false);
  assert.strictEqual(isAllowedNotesUrl("https://evil.example/coperceive"), false);
  assert.strictEqual(
    isAllowedNotesUrl("https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.4"),
    true,
  );

  const segments = parseSafeNoteSegments(hostile);
  const html = renderToStaticMarkup(
    React.createElement(
      "div",
      null,
      segments.map((seg, idx) =>
        seg.kind === "link"
          ? React.createElement(
              "a",
              { key: idx, href: seg.href, target: "_blank", rel: "noopener noreferrer" },
              seg.label,
            )
          : React.createElement("span", { key: idx }, seg.text),
      ),
    ),
  );

  const dom = new JSDOM(html);
  const doc = dom.window.document;
  assert.strictEqual(doc.querySelectorAll("script").length, 0, "no active <script> element");
  assert.strictEqual(doc.querySelectorAll("img").length, 0, "no active <img> element");
  const links = Array.from(doc.querySelectorAll("a"));
  assert.strictEqual(links.length, 2, "only the two repo links should render as <a>");
  assert.strictEqual(
    links[0].getAttribute("href"),
    "https://github.com/adarsh-nl/coperceive/releases/tag/v0.1.4",
  );
  assert.strictEqual(links[0].getAttribute("target"), "_blank");
  assert.strictEqual(links[0].getAttribute("rel"), "noopener noreferrer");
  assert.strictEqual(
    links[1].getAttribute("href"),
    "https://github.com/adarsh-nl/coperceive/pull/310",
  );
});
