import type { TextureSource } from "@deck.gl/core";
import type {
  TileLayerProps,
  _TileLoadProps as TileLoadProps,
} from "@deck.gl/geo-layers";
import { TileLayer } from "@deck.gl/geo-layers";
import { BitmapLayer } from "@deck.gl/layers";
import type {
  GetTileDataOptions,
  MinimalTileData,
} from "@developmentseed/deck.gl-raster";
import {
  RasterTileLayer,
  TileMatrixSetAdaptor,
} from "@developmentseed/deck.gl-raster";
import type { TileMatrixSet } from "@developmentseed/morecantile";
import type { Pipeline } from "@developmentseed/raster-expr-webgpu-runtime";
import { createPipeline } from "@developmentseed/raster-expr-webgpu-runtime";
import type { WidgetModel } from "@jupyter-widgets/base";
import memoizeOne from "memoize-one";
import proj4 from "proj4";
import type { Converter, PROJJSONDefinition } from "proj4/dist/lib/core.js";
import { gpuDevice, WebGpuUnavailableError } from "../../../gpu/device.js";
import {
  ShaderRefusedError,
  shaderReport,
} from "../../../gpu/raster/shader-report.js";
import type { TileRecord } from "../../../gpu/raster/tile-runner.js";
import { TileRunner } from "../../../gpu/raster/tile-runner.js";
import { omitUndefined } from "../../../util.js";
import { invoke } from "../../dispatch.js";
import { initializeChildModels } from "../../initialize.js";
import { BaseLayerModel } from "../base.js";
import type { ArraysReply } from "./arrays.js";
import { decodeTileArrays } from "./arrays.js";
import { ParameterModel } from "./parameters.js";

// These must be kept in sync with lonboard/layer/_raster.py
const MSG_KIND = "raster-get-tile-data";
const MSG_KIND_ERROR = "raster-error";

type TileResponse =
  | { type: "empty" }
  | { type: "encoded-image"; media_type: string }
  | { error: string };

/** The reply of Python to a tile request of a layer that draws an expression. */
type ExpressionTileResponse =
  | { type: "empty" }
  | ArraysReply
  | { error: string };

type TileData = MinimalTileData & {
  image: TextureSource;
  /**
   * The bytes of the image in memory. deck.gl removes tiles that it does not
   * show when the sum is above `maxCacheByteSize`.
   */
  byteLength: number;
};

export class RasterModel extends BaseLayerModel {
  static layerType = "raster";

  protected tileMatrixSet: TileMatrixSet | null | undefined;
  /** PROJJSON CRS */
  protected crs: PROJJSONDefinition | undefined;
  protected tileSize: TileLayerProps["tileSize"];
  protected zoomOffset: TileLayerProps["zoomOffset"];
  protected maxZoom: TileLayerProps["maxZoom"];
  protected minZoom: TileLayerProps["minZoom"];
  protected extent: TileLayerProps["extent"];
  protected maxCacheSize: TileLayerProps["maxCacheSize"];
  protected maxCacheByteSize: TileLayerProps["maxCacheByteSize"];
  protected debounceTime: TileLayerProps["debounceTime"];

  /** proj4 converters from the source CRS to EPSG:4326 and EPSG:3857 */
  protected converters?: {
    4326: Converter;
    3857: Converter;
  };

  /**
   * The JSON text of the shader that the page runs on each tile, or `null` for
   * a layer that draws the images of Python.
   */
  protected shader: string | null | undefined;

  /** The runner of `shader` on the tiles, which the first tile starts to make. */
  protected loadingTileRunner: Promise<TileRunner> | null = null;

  /** The runner of `shader` on the tiles, once it is made. */
  protected tileRunner: TileRunner | null = null;

  /** The text of each error that the page sent to Python, which it sends once. */
  protected reportedErrors = new Set<string>();

  /** Whether the WebGPU device of the runner is lost. The layer then loads no tile. */
  protected deviceLost = false;

  /** The widget of each parameter of the expression, by the id of its model. */
  protected parameters: Record<string, ParameterModel> = {};

  constructor(model: WidgetModel, updateStateCallback: () => void) {
    super(model, updateStateCallback);

    this.initRegularAttribute("_tile_matrix_set", "tileMatrixSet");
    this.initCrs("_crs");
    this.initRegularAttribute("_shader", "shader");
    this.initRegularAttribute("_tile_size", "tileSize");
    this.initRegularAttribute("zoom_offset", "zoomOffset");
    this.initRegularAttribute("max_zoom", "maxZoom");
    this.initRegularAttribute("min_zoom", "minZoom");
    this.initRegularAttribute("extent", "extent");
    this.initRegularAttribute("max_cache_size", "maxCacheSize");
    this.initRegularAttribute("max_cache_byte_size", "maxCacheByteSize");
    this.initRegularAttribute("debounce_time", "debounceTime");
  }

  /**
   * Initialize the CRS on the model, along with the proj4 converters derived
   * from it.
   *
   * This also watches for changes on the Jupyter model and propagates those
   * changes to this class' internal state.
   *
   * @param   {string}  pythonName  Name of attribute on Python model (usually snake-cased)
   */
  initCrs(pythonName: string) {
    const callback = () => {
      const crs = this.model.get(pythonName);
      this.crs = crs;
      this.converters = crs
        ? {
            4326: proj4(crs, "EPSG:4326"),
            3857: proj4(crs, "EPSG:3857"),
          }
        : undefined;
    };
    callback();

    // Remove all existing change callbacks for this attribute
    this.model.off(`change:${pythonName}`);

    this.model.on(`change:${pythonName}`, callback);

    this.callbacks.set(`change:${pythonName}`, callback);
  }

  accessConverters() {
    const converters = this.converters;
    if (!converters) {
      throw new Error("CRS converters are not initialized");
    }

    return {
      forwardTo4326: (x: number, y: number): [number, number] =>
        converters[4326].forward([x, y]),
      inverseFrom4326: (x: number, y: number): [number, number] =>
        converters[4326].inverse([x, y]),
      forwardTo3857: (x: number, y: number): [number, number] =>
        converters[3857].forward([x, y]),
    };
  }

  layerProps(): TileLayerProps {
    return {
      id: `${this.model.model_id}`,
      data: null,
      ...omitUndefined({
        tileSize: this.tileSize,
        zoomOffset: this.zoomOffset,
        maxZoom: this.maxZoom,
        minZoom: this.minZoom,
        extent: this.extent,
        maxCacheSize: this.maxCacheSize,
        maxCacheByteSize: this.maxCacheByteSize,
        debounceTime: this.debounceTime,
      }),
    };
  }

  getTileData = async (
    tile: Parameters<NonNullable<TileLayerProps["getTileData"]>>[0],
  ): Promise<TileData | null> => {
    const { index } = tile;
    const { signal } = tile;
    const { x, y, z } = index;

    const [message, buffers] = await invoke<TileResponse>(
      this.model,
      {
        tile: {
          index: { x, y, z },
        },
      },
      MSG_KIND,
      { signal, timeout: 10000 },
    );

    // A tile intentionally out of bounds may return an "empty" message, which
    // is not an error.
    if ("type" in message && message.type === "empty") {
      return null;
    }

    if ("error" in message) {
      console.error("Error fetching tile data:", message.error);
      return null;
    }

    if (signal?.aborted) {
      return null;
    }

    const image = await dataViewToImageBitmap(buffers[0], message.media_type);

    // A decoded image has 4 bytes for each pixel.
    const byteLength = image.width * image.height * 4;
    return { image, width: image.width, height: image.height, byteLength };
  };

  /**
   * Load a tile of a layer that draws an expression: ask Python for the arrays
   * of the tile, and run the shader on them.
   */
  getExpressionTileData = async (
    tile: TileLoadProps,
    options: GetTileDataOptions,
  ): Promise<TileRecord | null> => {
    // The page sent the error of a runner that it could not make to Python
    // one time, and it draws no tile.
    const runner = await this.loadTileRunner().catch(() => null);
    if (runner === null || this.deviceLost) {
      return null;
    }

    const { device, signal } = options;
    const { x, y, z } = tile.index;

    try {
      const [message, buffers] = await invoke<ExpressionTileResponse>(
        this.model,
        {
          tile: {
            index: { x, y, z },
          },
        },
        MSG_KIND,
        { signal, timeout: 10000 },
      );

      if ("error" in message) {
        console.error("Error fetching tile data:", message.error);
        return null;
      }

      if (message.type === "empty") {
        return null;
      }

      const arrays = decodeTileArrays(message, buffers);
      return await runner.loadTile(arrays, {
        device,
        index: { x, y, z },
        signal,
      });
    } catch (error) {
      // A tile that leaves the view aborts, which is not an error. A lost
      // device has a text of its own.
      if (!signal?.aborted && !this.deviceLost) {
        this.reportError(error);
      }
      return null;
    }
  };

  /** Return the runner of the shader on the tiles, and make it at the first call. */
  protected loadTileRunner(): Promise<TileRunner> {
    const { shader } = this;
    if (!shader) {
      throw new Error("This layer draws no expression");
    }

    if (this.loadingTileRunner === null) {
      this.loadingTileRunner = this.makeTileRunner(shader);
      this.loadingTileRunner.catch((error: unknown) => this.reportError(error));
    }
    return this.loadingTileRunner;
  }

  /**
   * Send the text of an error to Python, which shows it under the map. Each
   * text goes one time, and not one time for each tile.
   */
  protected reportError(error: unknown): void {
    // The text of a missing WebGPU names its cause, and the name of its class
    // says nothing more.
    let message =
      error instanceof WebGpuUnavailableError ? error.message : String(error);

    // A shader of raster-expr that WebGPU refuses is a bug of raster-expr, so
    // the text says where to report it, and Python shows the report after it.
    let report: string | undefined;
    if (error instanceof ShaderRefusedError) {
      message = `${error.message}\n\nA shader of raster-expr must not get this error. Report it at https://github.com/developmentseed/raster-expr/issues/new, with all of the text here.`;
      report = error.report;
    }

    if (this.reportedErrors.has(message)) {
      return;
    }

    this.reportedErrors.add(message);
    this.model.send(omitUndefined({ kind: MSG_KIND_ERROR, message, report }));
  }

  /**
   * Make the pipeline of a shader. A shader that WebGPU refuses gives a
   * {@link ShaderRefusedError}, with the text for a bug report.
   */
  private async makePipeline(
    device: GPUDevice,
    shader: string,
  ): Promise<Pipeline> {
    try {
      return await createPipeline(device, JSON.parse(shader));
    } catch (error) {
      // The runtime gives this error no class of its own, so its first words
      // tell it from each other error.
      const message = String(error);
      if (!message.includes("WebGPU rejected the compute shader")) {
        throw error;
      }

      throw new ShaderRefusedError(
        message,
        shaderReport(shader, {
          userAgent: navigator.userAgent,
          adapter: device.adapterInfo,
        }),
      );
    }
  }

  /** Make the runner of a shader, on the WebGPU device of the page. */
  private async makeTileRunner(shader: string): Promise<TileRunner> {
    const device = await gpuDevice();
    const pipeline = await this.makePipeline(device, shader);
    const runner = TileRunner.create(device, pipeline, {
      // A render of the layer draws the loaded tiles again, with the colors
      // that the pass wrote into their textures: deck.gl-raster renders the
      // loaded tiles again at each render of its layer.
      onPass: () => this.updateStateCallback(),
      onPassError: (error) => {
        // A lost device has a text of its own.
        if (!this.deviceLost) {
          this.reportError(error);
        }
      },
    });
    this.tileRunner = runner;
    tileRunnersForTests().set(this.model.model_id, runner);
    void device.lost.then(() => this.loseDevice());

    // A widget can hold a value that differs from the default of the shader.
    for (const parameter of Object.values(this.parameters)) {
      this.setParameter(parameter);
    }
    return runner;
  }

  async loadSubModels() {
    await super.loadSubModels();
    await this.initParameters();
  }

  /** Load the widget of each parameter, and follow the changes of the list. */
  async initParameters() {
    const initParametersCallback = async () => {
      this.parameters = await initializeChildModels<ParameterModel>(
        this.model.widget_manager,
        this.model.get("_parameters"),
        this.parameters,
        async (childModel: WidgetModel) => {
          const parameter = new ParameterModel(childModel, () =>
            this.setParameter(parameter),
          );
          return parameter;
        },
      );
    };

    await initParametersCallback();

    // Remove all existing change callbacks for this attribute
    this.model.off("change:_parameters");

    this.model.on("change:_parameters", initParametersCallback);

    this.callbacks.set("change:_parameters", initParametersCallback);
  }

  /**
   * Give the value of a parameter to the runner, which runs the shader again on
   * each tile. A runner that is not made yet takes the values when it is made.
   */
  private setParameter(parameter: ParameterModel): void {
    const runner = this.tileRunner;
    if (runner === null) {
      return;
    }

    try {
      runner.setParameter(parameter.slot, parameter.value);
    } catch (error) {
      // The runtime refuses a value that the parameter cannot take.
      this.reportError(error);
    }
  }

  /**
   * Load no new tile after the WebGPU device is lost, and say so under the map.
   * The tiles on the map stay, because their textures are on the device of
   * deck.gl. A new view of the map makes a new runner on a new device.
   */
  private loseDevice(): void {
    this.deviceLost = true;
    this.reportError(
      new WebGpuUnavailableError(
        "The browser lost the WebGPU device, and this layer draws no new tile until you show the map again.",
      ),
    );
  }

  /**
   * The tile grid of `tileMatrixSet` in the source CRS. Memoized because
   * deck.gl-raster reloads every tile when it gets a new descriptor object.
   */
  protected tilesetDescriptor = memoizeOne(
    (
      tileMatrixSet: TileMatrixSet,
      converters: NonNullable<RasterModel["converters"]>,
    ) =>
      new TileMatrixSetAdaptor(tileMatrixSet, {
        projectTo4326: (x, y) => converters[4326].forward([x, y]),
        projectFrom4326: (x, y) => converters[4326].inverse([x, y]),
        projectTo3857: (x, y) => converters[3857].forward([x, y]),
        projectFrom3857: (x, y) => converters[3857].inverse([x, y]),
      }),
  );

  renderTileMatrixSet(
    tilesetDescriptor: TileMatrixSetAdaptor,
  ): RasterTileLayer<TileData | null> {
    return new RasterTileLayer<TileData | null>({
      ...this.baseLayerProps(),
      ...this.layerProps(),
      tilesetDescriptor,
      getTileData: this.getTileData,
      renderTile: (data) => (data ? { image: data.image } : null),
    });
  }

  renderExpression(
    tilesetDescriptor: TileMatrixSetAdaptor,
  ): RasterTileLayer<TileRecord | null> {
    return new RasterTileLayer<TileRecord | null>({
      ...this.baseLayerProps(),
      ...this.layerProps(),
      tilesetDescriptor,
      getTileData: this.getExpressionTileData,
      renderTile: (record) =>
        record && this.tileRunner ? this.tileRunner.renderTile(record) : null,
      onTileUnload: (tile) => this.tileRunner?.release(tile.content),
    });
  }

  /**
   * Render the images of Python in the Web Mercator tile grid of deck.gl (the
   * XYZ indexing of OSM), each tile with a `BitmapLayer`.
   */
  renderWebMercatorTiles(): TileLayer<TileData | null> {
    return new TileLayer<TileData | null>({
      ...this.baseLayerProps(),
      ...this.layerProps(),
      getTileData: this.getTileData,
      renderSubLayers: (props) => {
        const { tile } = props;
        const { boundingBox } = tile;

        if (!props.data || props.data === null) {
          return null;
        }

        const { image } = props.data;

        // @ts-expect-error props.data null not assignable to undefined
        return new BitmapLayer(props, {
          image,
          bounds: [
            boundingBox[0][0],
            boundingBox[0][1],
            boundingBox[1][0],
            boundingBox[1][1],
          ],
        });
      },
    });
  }

  render():
    | TileLayer
    | RasterTileLayer<TileData | null>
    | RasterTileLayer<TileRecord | null> {
    const tileMatrixSet = this.tileMatrixSet;
    const converters = this.converters;
    if (!tileMatrixSet || !converters) {
      return this.renderWebMercatorTiles();
    }

    const tilesetDescriptor = this.tilesetDescriptor(tileMatrixSet, converters);
    if (this.shader) {
      return this.renderExpression(tilesetDescriptor);
    }

    return this.renderTileMatrixSet(tilesetDescriptor);
  }

  finalize(): void {
    super.finalize();

    for (const parameter of Object.values(this.parameters)) {
      parameter.finalize();
    }

    const id = this.model.model_id;
    void this.loadingTileRunner?.then(
      (runner) => {
        tileRunnersForTests().delete(id);
        runner.destroy();
      },
      () => undefined,
    );
  }
}

/**
 * The runner of each layer that draws an expression, by the id of its model.
 * Tests read the tiles from it, as they read the deck from `window.__deck`.
 */
function tileRunnersForTests(): Map<string, TileRunner> {
  const scope = globalThis as {
    __lonboardTileRunners?: Map<string, TileRunner>;
  };
  scope.__lonboardTileRunners ??= new Map();
  return scope.__lonboardTileRunners;
}

function dataViewToImageBitmap(
  dataView: DataView,
  mimeType: string,
): Promise<ImageBitmap> {
  const { buffer, byteOffset, byteLength } = dataView;

  if (!(buffer instanceof ArrayBuffer)) {
    throw new TypeError("SharedArrayBuffer is not supported");
  }

  const bytes = new Uint8Array(buffer, byteOffset, byteLength);
  const blob = new Blob([bytes], { type: mimeType });
  return createImageBitmap(blob);
}
