import type { AffineTilesetLevelOptions } from "@developmentseed/deck.gl-raster";
import { AffineTileset } from "@developmentseed/deck.gl-raster";
import { describe, expect, it, vi } from "vitest";

import { RasterModel } from "../model/layer/raster/index.js";
import { FakeWidgetModel } from "./fake-widget-model.js";

const LEVEL: AffineTilesetLevelOptions = {
  affine: [1, 0, -180, 0, -1, 90],
  arrayWidth: 360,
  arrayHeight: 180,
  tileWidth: 512,
  tileHeight: 512,
  mpu: 111319.4907932736,
};

describe("RasterModel affine levels", () => {
  it("builds an AffineTileset from _tileset", () => {
    const model = new FakeWidgetModel({
      _crs: "EPSG:4326",
      _tileset: [LEVEL],
    });
    const raster = new RasterModel(model.asWidgetModel(), vi.fn());

    const tileset = raster.affineTileset();

    expect(tileset).toBeInstanceOf(AffineTileset);
    expect(tileset!.levels).toHaveLength(1);
    expect(tileset!.levels[0].matrixWidth).toBe(1);
    expect(tileset!.projectedBounds).toEqual([-180, -90, 180, 90]);
  });

  it("keeps the order of the levels of Python, which is coarsest first", () => {
    const fine: AffineTilesetLevelOptions = {
      ...LEVEL,
      affine: [0.5, 0, -180, 0, -0.5, 90],
      arrayWidth: 720,
      arrayHeight: 360,
    };
    const model = new FakeWidgetModel({
      _crs: "EPSG:4326",
      _tileset: [LEVEL, fine],
    });
    const raster = new RasterModel(model.asWidgetModel(), vi.fn());

    const tileset = raster.affineTileset();

    expect(tileset!.levels.map((l) => l.matrixWidth)).toEqual([1, 2]);
  });

  it("returns null without levels", () => {
    const model = new FakeWidgetModel({
      _crs: "EPSG:4326",
      _tileset: null,
    });
    const raster = new RasterModel(model.asWidgetModel(), vi.fn());

    expect(raster.affineTileset()).toBeNull();
  });

  it("keeps the same tileset across calls and rebuilds when the levels change", () => {
    const model = new FakeWidgetModel({
      _crs: "EPSG:4326",
      _tileset: [LEVEL],
    });
    const raster = new RasterModel(model.asWidgetModel(), vi.fn());

    const first = raster.affineTileset();
    expect(raster.affineTileset()).toBe(first);

    model.set("_tileset", [{ ...LEVEL, tileWidth: 256 }]);
    const second = raster.affineTileset();
    expect(second).not.toBe(first);
    expect(second!.levels[0].matrixWidth).toBe(2);
  });
});

describe("RasterModel render of the other kind", () => {
  // The text of a shader, which the model keeps and does not parse until a tile
  // loads.
  const SHADER = '{"wgsl": ""}';

  it.each([
    { from: "a callback", to: "a color", old: null, new: SHADER },
    { from: "a color", to: "a callback", old: SHADER, new: null },
  ])("loads its tiles again when $to follows $from", (change) => {
    const model = new FakeWidgetModel({
      _crs: "EPSG:4326",
      _tileset: [LEVEL],
      _shader: change.old,
      _render_version: 0,
      _parameters: {},
    });
    const raster = new RasterModel(model.asWidgetModel(), vi.fn());
    const before = raster.layerProps().id;

    // Python sends the shader and the version of `render` in one message.
    model.set("_shader", change.new);
    model.set("_render_version", 1);

    expect(raster.layerProps().id).not.toBe(before);
  });
});
