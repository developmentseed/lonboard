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
  TileOutput,
} from "@developmentseed/raster-expr-webgpu-runtime";
import {
  createParameterValues,
  dispatch,
  readBackColors,
  uploadInputs,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { Device } from "@luma.gl/core";
import { sameShaderInputs } from "./shader-inputs.js";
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

/** One tile that deck.gl keeps: its arrays on the GPU, and the textures of its color. */
export interface TileRecord {
  /** The position of the tile in the tile grid. */
  readonly index: TileIndex;
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /**
   * The bytes of the arrays and the masks of the tile on the device of the
   * runtime, and of its textures on the device of deck.gl. deck.gl removes
   * tiles that it does not show when the sum is above `maxCacheByteSize`.
   */
  readonly byteLength: number;
  /** The arrays and the masks of the tile on the device of the runtime. */
  readonly inputs: TileInputs;
  /** The color of the tile on the device of deck.gl. */
  readonly textures: ColorTextures;
  /** The generation of the values of the parameters that the textures show. */
  shown: number;
  /** Whether the arrays and the textures are destroyed. */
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

/** The count of each step that a runner takes on the GPU. Tests read it. */
export interface RunnerCounters {
  /** The pipelines that the runner ran: one when it is made, and one for each new shader. */
  pipelines: number;
  /** The tiles whose arrays the runner uploaded to the GPU. */
  uploads: number;
  /** The tiles whose arrays are on the GPU now: uploaded, and not freed. */
  inputsOnGpu: number;
  /** The runs of the program on one tile. */
  dispatches: number;
  /** The runs of the program on each tile that deck.gl keeps, after a change. */
  passes: number;
}

/**
 * The state of a runner: `"running"`; `"lost"`, after its device is lost; or
 * `"destroyed"`, after the layer dropped it and it freed its tiles and its
 * values. A runner that is not running runs no pass.
 */
type RunnerState = "running" | "lost" | "destroyed";

/** What the owner of a runner hears from it. */
export interface RunnerListener {
  /** A pass wrote new colors into the textures of the tiles. */
  readonly onPass: () => void;
  /** A pass failed. The tiles keep the colors that they had. */
  readonly onPassError: (error: unknown) => void;
}

/** The bytes of one pixel of the two textures of a tile. */
const TEXTURE_BYTES =
  TEXTURE_BYTES_PER_PIXEL.rgba8unorm + TEXTURE_BYTES_PER_PIXEL.r8unorm;

/**
 * The bytes of one pixel of an output in the buffer of a read back, as the
 * runtime documents `readBack`.
 */
const READ_BACK_BYTES_PER_PIXEL = 8;

/**
 * Runs a program on the tiles of a deck.gl-raster layer, and gives deck.gl the
 * color of each tile as two textures.
 *
 * The runtime runs on its own WebGPU device, and deck.gl draws with WebGL2.
 * So the output of each tile goes back to the CPU, and then into the textures
 * of the tile on the device of deck.gl. The arrays of a tile stay on the GPU
 * while deck.gl keeps the tile, so that a change of a parameter, or a new
 * shader that reads the same arrays, runs again with no new upload.
 */
export class TileRunner {
  /** The device of the runtime. */
  private readonly device: GPUDevice;
  /** The program that runs on each tile. */
  private program: RunningProgram;
  /** What the owner of the runner hears from it. */
  private readonly listener: RunnerListener;
  /** The tiles that deck.gl keeps. */
  private readonly records = new Set<TileRecord>();
  /** The value of each parameter, by its slot, as the buffer of the values holds it. */
  private values: (number | boolean)[];
  /** One more at each change of a parameter, and at each new program. */
  private generation = 0;
  /** Whether a loop of passes runs. */
  private passing = false;
  /** Whether the runner runs, or why it does not. */
  private state: RunnerState = "running";
  /** The count of each step that the runner takes on the GPU. */
  readonly counters: RunnerCounters = {
    pipelines: 0,
    uploads: 0,
    inputsOnGpu: 0,
    dispatches: 0,
    passes: 0,
  };

  /**
   * Make a runner of the pipeline of a shader on the device of the runtime,
   * with the default value of each parameter.
   */
  static create(
    device: GPUDevice,
    pipeline: Pipeline,
    listener: RunnerListener,
  ): TileRunner {
    const values = createParameterValues(pipeline);
    const runner = new TileRunner(device, { pipeline, values }, listener);
    runner.counters.pipelines += 1;
    return runner;
  }

  /** Make a runner of `program` on the device of the runtime. */
  private constructor(
    device: GPUDevice,
    program: RunningProgram,
    listener: RunnerListener,
  ) {
    this.device = device;
    this.program = program;
    this.listener = listener;
    this.values = program.pipeline.parameters.map(
      (parameter) => parameter.default,
    );
    void device.lost.then(() => {
      if (this.state === "running") {
        this.state = "lost";
      }
    });
  }

  /** The number of tiles that deck.gl keeps. */
  get tileCount(): number {
    return this.records.size;
  }

  /**
   * The name of each array that the shader reads, in binding order. A new
   * program of the runner reads the same arrays, so the names do not change.
   */
  get inputNames(): string[] {
    return this.program.pipeline.inputs.map(({ name }) => name);
  }

  /**
   * Run the program on a tile, and put its color in two textures on `device`,
   * the device of deck.gl.
   *
   * The promise rejects with the reason of `signal` if it aborts, and with
   * the error of the runtime if the program does not run on the tile. It
   * rejects too if the layer destroys the runner before the tile has loaded:
   * the tile then has no color of this program.
   */
  async loadTile(
    tile: SourceTile,
    options: {
      readonly device: Device;
      readonly index: TileIndex;
      readonly signal?: AbortSignal;
    },
  ): Promise<TileRecord> {
    this.throwIfDestroyed();
    const { device, index, signal } = options;
    const { width, height } = tile;
    const inputs = this.upload(tile);
    const shown = this.generation;
    let color: Color;
    try {
      color = await this.run(inputs);
      signal?.throwIfAborted();
      this.throwIfDestroyed();
    } catch (error) {
      this.free(inputs);
      throw error;
    }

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
      byteLength: width * height * TEXTURE_BYTES + inputByteLength(tile),
      inputs,
      textures,
      shown,
      released: false,
    };
    this.records.add(record);

    // A parameter that changed while the tile loaded needs one more run.
    if (record.shown !== this.generation) {
      this.startPasses();
    }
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

  /** Destroy the arrays and the textures of a tile. Call it from `onTileUnload`. */
  release(record: TileRecord | null | undefined): void {
    if (record === null || record === undefined || record.released) {
      return;
    }

    this.records.delete(record);
    record.released = true;
    this.free(record.inputs);
    destroyColorTextures(record.textures);
  }

  /**
   * Set the value of a parameter, and run the program again on each tile that
   * deck.gl keeps, with no new upload.
   *
   * One pass runs at a time. A change during a pass waits for it, and the next
   * pass takes the newest values, so the values between are not drawn. A value
   * that the parameter has already runs nothing, and a runner on a lost device
   * runs no pass.
   *
   * This method throws the `TypeError` or the `RangeError` of the runtime for a
   * value that the parameter cannot take.
   */
  setParameter(slot: number, value: number | boolean): void {
    if (Object.is(this.values[slot], value)) {
      return;
    }

    this.program.values.set(slot, value);
    this.values[slot] = value;
    this.generation += 1;
    this.startPasses();
  }

  /**
   * Whether the runner can run `pipeline` on the arrays of its tiles: the
   * pipeline is on the device of the runner, and its shader reads the same
   * arrays as the shader that runs now.
   */
  canRun(pipeline: Pipeline): boolean {
    return (
      pipeline.device === this.device &&
      sameShaderInputs(this.program.pipeline, pipeline)
    );
  }

  /**
   * Run the pipeline of a new shader on each tile that deck.gl keeps, on the
   * arrays that are on the GPU, with no new upload. The old values of the
   * parameters are freed. The tiles keep the colors of the old shader until a
   * pass writes the new ones. One pass runs at a time, as for a change of a
   * parameter, so the next pass takes the newest shader.
   *
   * `values` holds the value of each slot that a widget gives, and each other
   * slot takes its default. This method returns the error of each value that
   * the new shader refuses, and that slot takes its default.
   *
   * This method throws an `Error` for a pipeline that {@link TileRunner.canRun}
   * refuses.
   */
  setProgram(
    pipeline: Pipeline,
    values: ReadonlyMap<number, number | boolean>,
  ): unknown[] {
    if (!this.canRun(pipeline)) {
      throw new Error("The arrays of the tiles do not fit the new shader");
    }

    const program = { pipeline, values: createParameterValues(pipeline) };
    const current = pipeline.parameters.map((parameter) => parameter.default);
    const errors: unknown[] = [];
    for (const [slot, value] of values) {
      try {
        program.values.set(slot, value);
        current[slot] = value;
      } catch (error) {
        errors.push(error);
      }
    }

    this.program.values.destroy();
    this.program = program;
    this.values = current;
    this.counters.pipelines += 1;
    this.generation += 1;
    this.startPasses();
    return errors;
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

  /**
   * Destroy the values of the program and each tile, when the layer goes or
   * draws a shader that reads other arrays. The runner then loads no tile.
   */
  destroy(): void {
    this.state = "destroyed";
    for (const record of [...this.records]) {
      this.release(record);
    }
    this.program.values.destroy();
  }

  /** Throw if the layer destroyed the runner, which then runs nothing. */
  private throwIfDestroyed(): void {
    if (this.state === "destroyed") {
      throw new Error("The layer destroyed this runner of the shader");
    }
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
    const uploaded = uploadInputs(this.device, {
      width,
      height,
      inputs,
      masks,
    });
    this.counters.uploads += 1;
    this.counters.inputsOnGpu += 1;
    return uploaded;
  }

  /** Free the arrays and the masks of a tile on the GPU. */
  private free(inputs: TileInputs): void {
    inputs.destroy();
    this.counters.inputsOnGpu -= 1;
  }

  /** Dispatch the program on the inputs of a tile, and read its colors back. */
  private async run(inputs: TileInputs): Promise<Color> {
    const output = this.dispatch(inputs);
    try {
      const [color] = await readBackColors([output]);
      return color as Color;
    } finally {
      output.destroy();
    }
  }

  /** Dispatch the program on the inputs of a tile, with the values as they are now. */
  private dispatch(inputs: TileInputs): TileOutput {
    const { pipeline, values } = this.program;
    this.counters.dispatches += 1;
    return dispatch(pipeline, inputs, values);
  }

  /** Start the loop of passes, unless it runs: it takes the newest values. */
  private startPasses(): void {
    if (this.passing) {
      return;
    }

    this.passing = true;
    void this.passLoop();
  }

  /**
   * Run passes until each tile shows the newest values, and stop at the first
   * pass that fails. The loop stops in the same task as its last check, so a
   * change after that check starts a new loop.
   */
  private async passLoop(): Promise<void> {
    for (;;) {
      const generation = this.generation;
      const stale = [...this.records].filter(
        (record) => record.shown !== generation,
      );
      if (stale.length === 0 || this.state !== "running") {
        this.passing = false;
        return;
      }

      try {
        await this.pass(stale, generation);
      } catch (error) {
        this.passing = false;
        this.listener.onPassError(error);
        return;
      }
    }
  }

  /**
   * Run the program on each tile of `stale` with the values of `generation`,
   * and write the colors into the textures of the tiles.
   */
  private async pass(
    stale: readonly TileRecord[],
    generation: number,
  ): Promise<void> {
    const outputs = stale.map((record) => this.dispatch(record.inputs));
    try {
      const colors = await this.readBack(outputs);
      stale.forEach((record, position) => {
        const color = colors[position];
        // deck.gl can drop a tile while its run is on the GPU.
        if (color !== undefined && !record.released) {
          writeColorTextures(record.textures, color);
          record.shown = generation;
        }
      });
    } finally {
      for (const output of outputs) {
        output.destroy();
      }
    }

    this.counters.passes += 1;
    this.listener.onPass();
  }

  /**
   * Read the colors of the outputs back, in groups that each fit one buffer
   * of the device, as the runtime asks.
   */
  private async readBack(outputs: readonly TileOutput[]): Promise<Color[]> {
    const groups = readBackGroups(
      outputs,
      ({ width, height }) => width * height * READ_BACK_BYTES_PER_PIXEL,
      this.device.limits.maxBufferSize,
    );
    const colors: Color[] = [];
    for (const group of groups) {
      colors.push(...(await readBackColors(group)));
    }
    return colors;
  }
}

/**
 * Split `items` in groups, in order, so that the bytes of each group are at
 * most `limit`. An item that is larger than `limit` is a group of its own,
 * which the runtime refuses with an error.
 */
export function readBackGroups<T>(
  items: readonly T[],
  bytesOf: (item: T) => number,
  limit: number,
): T[][] {
  const groups: T[][] = [];
  let group: T[] = [];
  let bytes = 0;
  for (const item of items) {
    const size = bytesOf(item);
    if (group.length > 0 && bytes + size > limit) {
      groups.push(group);
      group = [];
      bytes = 0;
    }

    group.push(item);
    bytes += size;
  }
  if (group.length > 0) {
    groups.push(group);
  }
  return groups;
}

/** Return the bytes of the arrays and the masks of a tile. */
function inputByteLength(tile: SourceTile): number {
  let bytes = 0;
  for (const { data } of tile.arrays.values()) {
    bytes += data.byteLength;
  }
  for (const mask of tile.masks.values()) {
    bytes += mask.byteLength;
  }
  return bytes;
}
