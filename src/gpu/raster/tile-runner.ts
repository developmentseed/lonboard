/// <reference types="@webgpu/types" />

import type {
  RasterModule,
  RenderTileResult,
} from "@developmentseed/deck.gl-raster";
import {
  CreateTexture,
  MaskTexture,
} from "@developmentseed/deck.gl-raster/gpu-modules";
import type {
  ArrayWithAxes,
  Color,
  ParameterValues,
  Pipeline,
  TileInputs,
} from "@developmentseed/raster-expr-webgpu-runtime";
import {
  dispatch,
  readBackColors,
  uploadInputs,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { Device } from "@luma.gl/core";
import type { ColorTextures, TextureBytes } from "./textures.js";
import {
  createColorTextures,
  destroyColorTextures,
  readColorTextures,
  TEXTURE_BYTES_PER_PIXEL,
  writeColorTextures,
} from "./textures.js";

/** The arrays of one tile, as Python sent them. */
export interface SourceTile {
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /**
   * Each array of the tile with its axes, by the name of the input that reads
   * it. The axes are those that the source declared, and the runtime refuses
   * axes that differ from those of the shader.
   */
  readonly arrays: ReadonlyMap<string, ArrayWithAxes>;
  /**
   * Each mask of the tile, by its name: one byte for each pixel, 0 where the
   * pixel is not valid.
   */
  readonly masks: ReadonlyMap<string, Uint8Array>;
}

/** A program that runs on the tiles: its pipeline, and its parameters. */
export interface RunningProgram {
  /** The pipeline of the shader of the program. */
  readonly pipeline: Pipeline;
  /** The values of the parameters of the shader, on the GPU. */
  readonly values: ParameterValues;
}

/** The position of a tile in the tile grid. */
export interface TileIndex {
  /** The column of the tile. */
  readonly x: number;
  /** The row of the tile. */
  readonly y: number;
  /** The level of the tile in the grid. */
  readonly z: number;
}

/** One tile that deck.gl keeps: the textures of its color. */
export interface TileRecord {
  /** The position of the tile in the tile grid. */
  readonly index: TileIndex;
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /**
   * The bytes of the textures of the tile. deck.gl removes tiles that it does
   * not show when the sum is above `maxCacheByteSize`.
   */
  readonly byteLength: number;
  /** The color of the tile on the device of deck.gl. */
  readonly textures: ColorTextures;
  /** Whether the textures are destroyed. */
  released: boolean;
}

/** The bytes in the textures of one tile, which the map draws. */
export interface DrawnTile extends TextureBytes {
  /** The position of the tile in the tile grid. */
  readonly index: TileIndex;
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
}

/** The bytes of one pixel of the two textures of a tile. */
const TEXTURE_BYTES =
  TEXTURE_BYTES_PER_PIXEL.rgba8unorm + TEXTURE_BYTES_PER_PIXEL.r8unorm;

/**
 * Runs a program on the tiles of a deck.gl-raster layer, and gives deck.gl the
 * color of each tile as two textures.
 *
 * The runtime runs on its own WebGPU device, and deck.gl draws with WebGL2.
 * So the output of each tile goes back to the CPU, and then into the textures
 * of the tile on the device of deck.gl. The arrays of a tile are freed on the
 * GPU when its colors are on the CPU.
 */
export class TileRunner {
  /** The device of the runtime. */
  private readonly device: GPUDevice;
  /** The program that runs on each tile. */
  private readonly program: RunningProgram;
  /** The tiles that deck.gl keeps. */
  private readonly records = new Set<TileRecord>();

  /** Make a runner of `program` on the device of the runtime. */
  constructor(device: GPUDevice, program: RunningProgram) {
    this.device = device;
    this.program = program;
  }

  /** The number of tiles that deck.gl keeps. */
  get tileCount(): number {
    return this.records.size;
  }

  /**
   * Run the program on a tile, and put its color in two textures on `device`,
   * the device of deck.gl.
   *
   * The promise rejects with the reason of `signal` if it aborts, and with
   * the error of the runtime if the program does not run on the tile.
   */
  async loadTile(
    tile: SourceTile,
    options: {
      readonly device: Device;
      readonly index: TileIndex;
      readonly signal?: AbortSignal;
    },
  ): Promise<TileRecord> {
    const { device, index, signal } = options;
    const { width, height } = tile;
    const inputs = this.upload(tile);
    let color: Color;
    try {
      color = await this.run(inputs);
    } finally {
      inputs.destroy();
    }
    signal?.throwIfAborted();

    const textures = createColorTextures(
      device,
      width,
      height,
      `tile-${index.x}-${index.y}-${index.z}`,
    );
    writeColorTextures(textures, color);

    const record: TileRecord = {
      index,
      width,
      height,
      byteLength: width * height * TEXTURE_BYTES,
      textures,
      released: false,
    };
    this.records.add(record);
    return record;
  }

  /**
   * Return the render pipeline of a tile: its color, masked by its validity.
   * Return `null` for a tile that deck.gl unloaded.
   */
  renderTile(record: TileRecord): RenderTileResult | null {
    if (record.released) {
      return null;
    }

    const renderPipeline: RasterModule[] = [
      { module: CreateTexture, props: { textureName: record.textures.color } },
      { module: MaskTexture, props: { maskTexture: record.textures.valid } },
    ];
    return { renderPipeline };
  }

  /** Destroy the textures of a tile. Call it from `onTileUnload`. */
  release(record: TileRecord | null | undefined): void {
    if (record === null || record === undefined || record.released) {
      return;
    }

    this.records.delete(record);
    record.released = true;
    destroyColorTextures(record.textures);
  }

  /**
   * Return the bytes in the textures of each tile that deck.gl keeps, which
   * are the bytes that the map draws. This is for tests, which compare them
   * with a reference on the CPU.
   */
  readTextures(): DrawnTile[] {
    return [...this.records].map(({ index, width, height, textures }) => ({
      index,
      width,
      height,
      ...readColorTextures(textures),
    }));
  }

  /** Destroy the values of the program and each tile, when the layer goes. */
  destroy(): void {
    for (const record of [...this.records]) {
      this.release(record);
    }
    this.program.values.destroy();
  }

  /**
   * Upload the arrays and the masks of a tile, in the order of the inputs and
   * of the masks of the shader.
   */
  private upload(tile: SourceTile): TileInputs {
    const inputs = this.program.pipeline.inputs.map(({ name }) => {
      const array = tile.arrays.get(name);
      if (array === undefined) {
        throw new Error(`The tile has no array "${name}"`);
      }
      return array;
    });
    const masks = this.program.pipeline.masks.map(({ name }) => {
      const mask = tile.masks.get(name);
      if (mask === undefined) {
        throw new Error(`The tile has no mask "${name}"`);
      }
      return mask;
    });
    const { width, height } = tile;
    return uploadInputs(this.device, { width, height, inputs, masks });
  }

  /** Dispatch the program on the inputs of a tile, and read its colors back. */
  private async run(inputs: TileInputs): Promise<Color> {
    const { pipeline, values } = this.program;
    const output = dispatch(pipeline, inputs, values);
    try {
      const [color] = await readBackColors([output]);
      return color as Color;
    } finally {
      output.destroy();
    }
  }
}
