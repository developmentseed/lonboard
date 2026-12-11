import { describe, expect, it } from "vitest";

import { slotOfWidget } from "../model/layer/raster/parameters.js";

/** The widget of the slots 0 and 2 of a shader, as `_parameters` holds them. */
const slots = { "0": "IPY_MODEL_first", "2": "IPY_MODEL_second" };

describe("slotOfWidget", () => {
  it("gives the slot of a widget as a number", () => {
    expect(slotOfWidget(slots, "IPY_MODEL_second")).toBe(2);
  });

  it("gives no slot for a widget whose parameter the shader does not use", () => {
    expect(slotOfWidget(slots, "IPY_MODEL_other")).toBeUndefined();
  });
});
