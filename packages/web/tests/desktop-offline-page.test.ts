// @vitest-environment node
// The desktop shell's bundled offline page (native/UnifiedAgentDesktop/ui/offline.js)
// is plain script with no build, so its navigation decision is tested here (#3265).
import { readFileSync } from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { describe, expect, it } from "vitest";

const source = readFileSync(path.resolve(__dirname, "../../../native/UnifiedAgentDesktop/ui/offline.js"), "utf8");
const HUB = "http://hub.test:8765";

/** Open the page with these parameters, let its hub probe succeed, and return where it went. */
async function open(hub: string, next: string) {
  const went: string[] = [];
  const probed: string[] = [];
  let retry = () => {};
  const element = { textContent: "", hidden: true, addEventListener: (_type: string, run: () => void) => (retry = run) };
  vm.runInNewContext(source, {
    URL,
    URLSearchParams,
    setInterval: () => 0,
    fetch: (url: string) => {
      probed.push(url);
      return Promise.resolve();
    },
    location: { search: `?${new URLSearchParams({ hub, next })}`, replace: (url: string) => went.push(url) },
    document: { getElementById: () => element },
  });
  retry();
  await new Promise((resolve) => setTimeout(resolve, 0));
  return { went, probed };
}

describe("desktop offline page", () => {
  it("returns to the requested page on its own hub", async () => {
    expect(await open(HUB, `${HUB}/ui?view=work#top`)).toEqual({
      went: [`${HUB}/ui?view=work#top`],
      probed: [`${HUB}/healthz`],
    });
  });

  it.each([
    ["another origin", "https://other.test/ui"],
    ["a javascript: URL", "javascript:alert(1)"],
    ["a blob: URL made on the hub", `blob:${HUB}/0b1c`],
    ["text that is not a URL", "nonsense"],
  ])("falls back to the hub's /ui for %s", async (_name, next) => {
    expect((await open(HUB, next)).went).toEqual([`${HUB}/ui`]);
  });

  it.each([
    ["javascript:", "javascript:1", "javascript:alert(1)"],
    ["data:", "data:x", "data:text/html,x"],
    ["file:", "file:///a", "file:///b"],
    ["missing", "", `${HUB}/ui`],
  ])("neither probes nor navigates when the hub address is %s", async (_name, hub, next) => {
    expect(await open(hub, next)).toEqual({ went: [], probed: [] });
  });
});
