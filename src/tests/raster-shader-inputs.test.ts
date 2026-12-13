import type { ShaderInput } from "@developmentseed/raster-expr-webgpu-runtime";
import { describe, expect, it } from "vitest";

import type { ShaderInputs } from "../gpu/raster/shader-inputs.js";
import { sameShaderInputs } from "../gpu/raster/shader-inputs.js";

/** An input of three bands, as a source of a GeoTIFF gives it. */
const bands: ShaderInput = {
  name: "cog-0",
  storageType: "uint8",
  axes: ["y", "x", 3],
  dimensionNames: ["y", "x", "band"],
};

/** The inputs and the mask of a shader of `bands`. */
const shader: ShaderInputs = {
  inputs: [bands],
  masks: [{ name: "cog-0-mask" }],
};

describe("sameShaderInputs", () => {
  it("is true for the same inputs and masks", () => {
    const other = { inputs: [{ ...bands }], masks: [{ name: "cog-0-mask" }] };
    expect(sameShaderInputs(shader, other)).toBe(true);
  });

  it("is false for another name, storage type, axis or dimension name", () => {
    const others: ShaderInput[] = [
      { ...bands, name: "cog-1" },
      { ...bands, storageType: "uint16" },
      { ...bands, axes: ["y", "x", 4] },
      { ...bands, dimensionNames: ["y", "x", "channel"] },
    ];
    for (const input of others) {
      expect(sameShaderInputs(shader, { ...shader, inputs: [input] })).toBe(
        false,
      );
    }
  });

  it("is false for the same inputs in another order", () => {
    const second = { ...bands, name: "cog-1" };
    expect(
      sameShaderInputs(
        { inputs: [bands, second], masks: [] },
        { inputs: [second, bands], masks: [] },
      ),
    ).toBe(false);
  });

  it("is false for another mask, or no mask", () => {
    expect(
      sameShaderInputs(shader, { ...shader, masks: [{ name: "other" }] }),
    ).toBe(false);
    expect(sameShaderInputs(shader, { ...shader, masks: [] })).toBe(false);
  });
});
