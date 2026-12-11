import { describe, expect, it } from "vitest";

import { shaderReport } from "../gpu/raster/shader-report.js";

/** The JSON text of a shader of one input, as Python makes it. */
const SHADER = JSON.stringify({
  wgsl: "@compute\nfn main() {}\n",
  inputs: [{ name: "cog-1", storageType: "uint8", axes: ["y", "x", 3] }],
  masks: [],
  parameters: [],
  output: "rgb",
});

describe("shaderReport", () => {
  it("has the browser, the GPU, the shader and its WGSL with line breaks", () => {
    const adapter = {
      vendor: "nvidia",
      architecture: "maxwell",
      device: "",
      description: "",
    } as GPUAdapterInfo;

    expect(shaderReport(SHADER, { userAgent: "Mozilla/5.0", adapter })).toBe(
      [
        "Browser: Mozilla/5.0",
        "GPU: nvidia, maxwell",
        'Shader, with no WGSL: {"inputs":[{"name":"cog-1","storageType":"uint8","axes":["y","x",3]}],"masks":[],"parameters":[],"output":"rgb"}',
        "WGSL:",
        "@compute",
        "fn main() {}",
        "",
      ].join("\n"),
    );
  });

  it("says that the GPU is not known in a browser that does not give it", () => {
    const report = shaderReport(SHADER, {
      userAgent: "Mozilla/5.0",
      adapter: undefined,
    });

    expect(report).toContain("GPU: not known\n");
  });
});
