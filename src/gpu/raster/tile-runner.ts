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
import type { TileIndex } from "../../tile-cache/array-cache.js";
import { sameShaderInputs } from "./shader-inputs.js";
import type { ColorTextures, TextureBytes } from "./textures.js";
import {
  clearColorTextures,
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

/**
 * A tile of deck.gl that has a record as its content. It is the part of the
 * `Tile2DHeader` of deck.gl that a runner uses.
 */
export interface DeckTile {
  /**
   * Whether deck.gl drew the tile at its last update, also in the place of
   * another tile. It is false for a tile that loaded after that update.
   */
  readonly isVisible: boolean;
  /** Whether the tile is one of the tiles of the view. */
  readonly isSelected: boolean;
  /** The nearest coarser tile that deck.gl has. */
  readonly parent: DeckTile | null;
  /** What deck.gl draws the tile with. */
  content: TileRecord | null;
  /** Make deck.gl load the tile again when it is in view. */
  setNeedsReload(): void;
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
  byteLength: number;
  /** The arrays and the masks of the tile on the device of the runtime. */
  inputs: TileInputs;
  /** The pipeline whose inputs `inputs` are, in its order. */
  pipeline: Pipeline;
  /** The tile of deck.gl, or `null` until deck.gl has the record as its content. */
  tile: DeckTile | null;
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
  /** The runs of the program on each tile that deck.gl draws, after a change. */
  passes: number;
}

/**
 * The state of a runner: `"running"`; `"lost"`, after its device is lost; or
 * `"destroyed"`, after the layer dropped it and it freed its tiles and its
 * values. A runner that is not running runs no pass.
 */
type RunnerState = "running" | "lost" | "destroyed";

/** What a runner asks its owner, and what it tells it. */
export interface RunnerOwner {
  /**
   * Return the arrays `names` of a tile if the page has each one in its memory,
   * or else `null`.
   */
  readonly arraysOf: (
    index: TileIndex,
    names: readonly string[],
  ) => SourceTile | null;
  /** A pass wrote new colors into the textures of the tiles. */
  readonly onPass: () => void;
  /** A pass failed. The tiles are empty, and deck.gl loads those in view again. */
  readonly onPassError: (error: unknown) => void;
}

/** One run of a pass: a tile, and the arrays that its run reads. */
interface TileRun {
  /** The tile. */
  readonly record: TileRecord;
  /** The arrays of the tile on the GPU. */
  readonly inputs: TileInputs;
  /** The pipeline of the run. */
  readonly pipeline: Pipeline;
  /**
   * The bytes of arrays that the pass uploaded for the run, or `null` for a run
   * on the arrays that the tile has.
   */
  readonly uploadedBytes: number | null;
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
 * while deck.gl draws the tile, so that a change of a parameter, or a new
 * shader that reads the same arrays, runs again with no new upload.
 *
 * For a shader that reads other arrays, the runner uploads the arrays that the
 * page has in its memory. It empties a tile that lacks an array: deck.gl draws a
 * coarser tile or nothing there, and loads the tile again when it is in view.
 * Each change empties the hidden tiles too, so that it runs only those that
 * deck.gl draws.
 */
export class TileRunner {
  /** The device of the runtime. */
  private readonly device: GPUDevice;
  /** The program that runs on each tile. */
  private program: RunningProgram;
  /** The layer of the runner. */
  private readonly owner: RunnerOwner;
  /** The tiles that deck.gl keeps. */
  private readonly records = new Set<TileRecord>();
  /**
   * The textures of the emptied tiles that deck.gl drew at its last update. It
   * can still draw them until its next update. They are clear, so they draw
   * nothing.
   */
  private cleared: ColorTextures[] = [];
  /** The value of each parameter, by its slot, as the buffer of the values holds it. */
  private values: (number | boolean)[];
  /** One more at each change of a parameter, and at each new program. */
  private generation = 0;
  /**
   * The generation that the map shows. Each tile on the map has the colors of
   * this one, so the map is never a mix of old and new colors.
   */
  private drawn = 0;
  /** Whether a loop of passes runs. */
  private passing = false;
  /** What to call at the end of the pass that runs now. */
  private passWaiters: (() => void)[] = [];
  /** Whether the runner runs, or why it does not. */
  private state: RunnerState = "running";
  /** The value of {@link TileRunner.overcountedBytes}. */
  private overcount = 0;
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
    owner: RunnerOwner,
  ): TileRunner {
    const values = createParameterValues(pipeline);
    const runner = new TileRunner(device, { pipeline, values }, owner);
    runner.counters.pipelines += 1;
    return runner;
  }

  /** Make a runner of `program` on the device of the runtime. */
  private constructor(
    device: GPUDevice,
    program: RunningProgram,
    owner: RunnerOwner,
  ) {
    this.device = device;
    this.program = program;
    this.owner = owner;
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
   * The bytes that deck.gl counts for tiles that do not have them any more.
   *
   * deck.gl adds the bytes of a tile when it loads, and subtracts those that the
   * tile has when deck.gl drops it. So it does not see that the runner emptied a
   * tile, or gave it other arrays. Add this number to the `maxCacheByteSize` of
   * deck.gl. It is negative if the tiles have more bytes than deck.gl counts.
   */
  get overcountedBytes(): number {
    return this.overcount;
  }

  /** The name of each array that the shader reads, in binding order. */
  get inputNames(): string[] {
    return this.program.pipeline.inputs.map(({ name }) => name);
  }

  /**
   * Run the program on a tile, and put its color in two textures on `device`,
   * the device of deck.gl. Return `null` if the shader reads an array that the
   * tile lacks, also when the shader changes during the load. Then load the
   * arrays of {@link TileRunner.inputNames} and call this method again.
   *
   * The promise resolves when the map shows the shader and the values that the
   * tile ran with. A change during the load makes the tile wait for its pass, or
   * run again.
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
  ): Promise<TileRecord | null> {
    this.throwIfDestroyed();
    // deck.gl loads a tile at an update, so it draws no emptied tile any more.
    this.destroyCleared();
    const { signal } = options;
    for (;;) {
      if (!this.hasInputs(tile)) {
        return null;
      }

      const { pipeline } = this.program;
      const shown = this.generation;
      const inputs = this.upload(tile);
      let color: Color;
      try {
        color = await this.run(inputs);
        if (this.passing) {
          await this.passEnd();
        }
        signal?.throwIfAborted();
        this.throwIfDestroyed();
      } catch (error) {
        this.free(inputs);
        throw error;
      }

      if (shown === this.drawn) {
        return this.keep(tile, options, { inputs, pipeline, color, shown });
      }

      this.free(inputs);
    }
  }

  /** Keep a tile that ran, with its color in two new textures. */
  private keep(
    tile: SourceTile,
    options: { readonly device: Device; readonly index: TileIndex },
    ran: {
      readonly inputs: TileInputs;
      readonly pipeline: Pipeline;
      readonly color: Color;
      readonly shown: number;
    },
  ): TileRecord {
    const { device, index } = options;
    const { width, height } = tile;
    const { inputs, pipeline, color, shown } = ran;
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
      pipeline,
      tile: null,
      textures,
      shown,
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

  /**
   * Take the tile of deck.gl that has a record as its content. Call it from
   * `onTileLoad`. A change that came before this call now reaches the tile.
   */
  attach(tile: DeckTile): void {
    const record = tile.content;
    if (record === null || record.released) {
      return;
    }

    // The map changed since the tile ran. deck.gl counts the bytes of the tile
    // after this call, so the tile must be empty now.
    if (record.shown !== this.drawn) {
      this.release(record);
      tile.content = null;
      tile.setNeedsReload();
      return;
    }

    record.tile = tile;
    if (record.shown !== this.generation) {
      this.startPasses();
    }
  }

  /** Destroy the arrays and the textures of a tile. Call it from `onTileUnload`. */
  release(record: TileRecord | null | undefined): void {
    if (record === null || record === undefined || record.released) {
      return;
    }

    this.drop(record);
    destroyColorTextures(record.textures);
  }

  /**
   * Set the value of a parameter, and run the program again on each tile that
   * deck.gl draws, with no new upload. Empty each hidden tile.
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
   * Run the pipeline of a new shader on the tiles that deck.gl keeps. The old
   * values of the parameters are freed. The tiles keep the colors of the old
   * shader until a pass writes the new ones, and the same pass empties each tile
   * that lacks an array or is hidden, so the map changes in one step. One pass runs at a time,
   * as for a change of a parameter, so the next pass takes the newest shader.
   *
   * `values` holds the value of each slot that a widget gives, and each other
   * slot takes its default. This method returns the error of each value that
   * the new shader refuses, and that slot takes its default.
   *
   * This method throws an `Error` for a pipeline of another device.
   */
  setProgram(
    pipeline: Pipeline,
    values: ReadonlyMap<number, number | boolean>,
  ): unknown[] {
    if (pipeline.device !== this.device) {
      throw new Error("The new shader is on another device than the tiles");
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
   * draws no expression any more. The runner then loads no tile.
   */
  destroy(): void {
    this.state = "destroyed";
    for (const record of [...this.records]) {
      this.release(record);
    }
    this.destroyCleared();
    this.program.values.destroy();
  }

  /** Keep a tile no more, and free its arrays. The caller destroys its textures. */
  private drop(record: TileRecord): void {
    this.records.delete(record);
    record.released = true;
    this.free(record.inputs);
  }

  /** Destroy the textures of the emptied tiles. */
  private destroyCleared(): void {
    for (const textures of this.cleared.splice(0)) {
      destroyColorTextures(textures);
    }
  }

  /** Throw if the layer destroyed the runner, which then runs nothing. */
  private throwIfDestroyed(): void {
    if (this.state === "destroyed") {
      throw new Error("The layer destroyed this runner of the shader");
    }
  }

  /** Whether a tile has each array that the shader reads. */
  private hasInputs(tile: SourceTile): boolean {
    return this.inputNames.every((name) => tile.arrays.has(name));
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
        (record) => record.shown !== generation && !this.waitsForDeck(record),
      );
      if (stale.length === 0 || this.state !== "running") {
        // No tile on the map is older than the newest generation.
        if (this.state === "running") {
          this.drawn = generation;
        }
        this.passing = false;
        this.endPass();
        return;
      }

      try {
        await this.pass(stale, generation);
      } catch (error) {
        // The map cannot show the new colors, and the old ones are not valid. A
        // change that came during the pass has a newer generation, and a tile
        // that loads again runs with it.
        if (this.state === "running") {
          this.commit([], this.generation);
        }
        this.passing = false;
        this.endPass();
        this.owner.onPassError(error);
        return;
      }
    }
  }

  /** Wait until the pass that runs now ends. */
  private passEnd(): Promise<void> {
    return new Promise((resolve) => this.passWaiters.push(resolve));
  }

  /** Continue each load that waits for the end of a pass. */
  private endPass(): void {
    for (const resolve of this.passWaiters.splice(0)) {
      resolve();
    }
  }

  /**
   * Show the results of a pass, in one step: write the new colors, and empty
   * each other tile that has older ones.
   */
  private commit(
    results: readonly { readonly run: TileRun; readonly color: Color }[],
    generation: number,
  ): void {
    this.drawn = generation;
    for (const { run, color } of results) {
      this.show(run, { color, generation });
    }
    for (const record of [...this.records]) {
      if (record.shown !== generation) {
        this.empty(record);
      }
    }
  }

  /**
   * Whether a tile lacks an array and is not yet the content of a tile of
   * deck.gl. A pass cannot empty it, and {@link TileRunner.attach} starts one.
   */
  private waitsForDeck(record: TileRecord): boolean {
    return (
      record.tile === null &&
      !sameShaderInputs(record.pipeline, this.program.pipeline) &&
      this.owner.arraysOf(record.index, this.inputNames) === null
    );
  }

  /**
   * Run the program on the tiles of `stale` with the values of `generation`, and
   * show the results in one step.
   */
  private async pass(
    stale: readonly TileRecord[],
    generation: number,
  ): Promise<void> {
    const runs: TileRun[] = [];
    const outputs: TileOutput[] = [];
    let committed = false;
    try {
      for (const run of this.runsOf(stale)) {
        runs.push(run);
        outputs.push(this.dispatch(run.inputs));
      }

      const colors = await this.readBack(outputs);
      committed = true;
      this.commit(
        runs.map((run, position) => ({ run, color: colors[position] })),
        generation,
      );
    } finally {
      for (const output of outputs) {
        output.destroy();
      }

      // A pass that failed shows none of its runs, so it frees their uploads.
      if (!committed) {
        for (const { inputs, uploadedBytes } of runs) {
          if (uploadedBytes !== null) {
            this.free(inputs);
          }
        }
      }
    }

    this.counters.passes += 1;
    this.endPass();
    this.owner.onPass();
  }

  /**
   * Give a run for each tile of `stale` that deck.gl can draw after the change,
   * and that has each array that the shader reads. A hidden tile gets a run only
   * if deck.gl can draw it in the place of a tile that lacks an array. The
   * others can be many, and each one runs when it comes back into view.
   */
  private *runsOf(stale: readonly TileRecord[]): Generator<TileRun> {
    // The coarser tiles that deck.gl can draw in the place of a tile that lacks
    // an array.
    const placeholders = new Set<DeckTile>();
    const hidden: TileRecord[] = [];
    for (const record of stale) {
      if (isHidden(record)) {
        hidden.push(record);
        continue;
      }

      const run = this.runOf(record);
      if (run !== null) {
        yield run;
        continue;
      }

      let parent = record.tile?.parent ?? null;
      while (parent !== null && !placeholders.has(parent)) {
        placeholders.add(parent);
        parent = parent.parent;
      }
    }

    for (const record of hidden) {
      const isPlaceholder =
        record.tile !== null && placeholders.has(record.tile);
      const run = isPlaceholder ? this.runOf(record) : null;
      if (run !== null) {
        yield run;
      }
    }
  }

  /**
   * Return a run of a tile on its arrays on the GPU, or on new uploads of the
   * arrays in the memory of the page if the shader reads others. Return `null`
   * if the page lacks an array.
   */
  private runOf(record: TileRecord): TileRun | null {
    if (sameShaderInputs(record.pipeline, this.program.pipeline)) {
      const { inputs } = record;
      return {
        record,
        inputs,
        pipeline: this.program.pipeline,
        uploadedBytes: null,
      };
    }

    const tile = this.owner.arraysOf(record.index, this.inputNames);
    if (tile === null) {
      return null;
    }

    return {
      record,
      inputs: this.upload(tile),
      pipeline: this.program.pipeline,
      uploadedBytes: inputByteLength(tile),
    };
  }

  /**
   * Show the color of a run on its tile, and free the arrays that the tile no
   * longer reads.
   */
  private show(
    { record, inputs, pipeline, uploadedBytes }: TileRun,
    shown: { readonly color: Color; readonly generation: number },
  ): void {
    // deck.gl can drop a tile while its run is on the GPU.
    if (record.released) {
      if (uploadedBytes !== null) {
        this.free(inputs);
      }
      return;
    }

    writeColorTextures(record.textures, shown.color);
    record.shown = shown.generation;
    if (uploadedBytes === null) {
      return;
    }

    this.free(record.inputs);
    record.inputs = inputs;
    record.pipeline = pipeline;
    const byteLength =
      record.width * record.height * TEXTURE_BYTES + uploadedBytes;
    if (record.tile !== null) {
      this.overcount += record.byteLength - byteLength;
    }
    record.byteLength = byteLength;
  }

  /**
   * Free a tile, and make deck.gl load it again when it is in view. Until then,
   * deck.gl draws a coarser tile in its place, or nothing.
   */
  private empty(record: TileRecord): void {
    const { tile } = record;
    // deck.gl dropped the tile during the pass, or it does not have it yet.
    if (record.released || tile === null) {
      return;
    }

    this.drop(record);
    if (tile.isVisible) {
      clearColorTextures(record.textures);
      this.cleared.push(record.textures);
    } else {
      // deck.gl does not draw the tile, so its textures can go at once.
      destroyColorTextures(record.textures);
    }

    this.overcount += record.byteLength;
    tile.content = null;
    tile.setNeedsReload();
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

/**
 * Return whether deck.gl has a tile that it does not draw. A tile of the view
 * that has just loaded is not hidden, because the next update draws it.
 */
function isHidden({ tile }: TileRecord): boolean {
  return tile !== null && !tile.isVisible && !tile.isSelected;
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
