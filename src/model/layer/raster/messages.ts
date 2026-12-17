/**
 * The messages between a raster layer in the page and the same layer in Python.
 *
 * Python has the same messages in `lonboard/raster/_messages.py`. The examples
 * in `tests/raster_messages.json` are the layout, and the tests of both sides
 * read them.
 */

import type {
  InputAxis,
  StorageType,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { TileIndex } from "../../../tile-cache/array-cache.js";

/** The kind of a request for a tile. `invoke` adds the kinds of its reply and of its cancel. */
export const TILE_REQUEST_KIND = "raster-get-tile-data";

/** The kind of a message with an error of the page. */
export const PAGE_ERROR_KIND = "raster-error";

/** A request for the image of a tile, which a callback renders. */
export type ImageRequest = {
  /** The kind of the request. */
  readonly type: "image";
  /** The position of the tile. */
  readonly index: TileIndexJson;
};

/** A request for arrays of a tile, which the shader of the page reads. */
export type ArraysRequest = {
  /** The kind of the request. */
  readonly type: "arrays";
  /** The position of the tile. */
  readonly index: TileIndexJson;
  /**
   * The name of each array that the page asks for. The reply has no other array.
   * These are the names of the inputs of the shader.
   */
  readonly arrays: string[];
};

/** The position of a tile, as a message has it. */
type TileIndexJson = { x: number; y: number; z: number };

/** The reply for a tile with nothing to draw. */
export interface EmptyReply {
  /** The kind of the reply. */
  readonly type: "empty";
}

/** The reply to an {@link ImageRequest}. The one buffer has the bytes of the image. */
export interface ImageReply {
  /** The kind of the reply. */
  readonly type: "encoded-image";
  /** The media type of the image, such as `image/png`. */
  readonly media_type: string;
}

/** One array of an {@link ArraysReply}. */
export interface ArrayDescription {
  /** The name of the input that reads the array. */
  readonly name: string;
  /** The data type of the elements of the array. */
  readonly dtype: StorageType;
  /** The axes of the array, in the order of its bytes. */
  readonly axes: readonly InputAxis[];
  /**
   * The name of the mask of the array, or `null` for an array with no mask. A
   * mask has one byte for each pixel, 0 where the pixel is not valid.
   */
  readonly mask: string | null;
}

/**
 * The reply to an {@link ArraysRequest}. The buffers are the bytes of each
 * array, and then those of its mask if it has one, in the order of `arrays`.
 */
export interface ArraysReply {
  /** The kind of the reply. */
  readonly type: "arrays";
  /** The width of the tile in pixels. */
  readonly width: number;
  /** The height of the tile in pixels. */
  readonly height: number;
  /** Each array of the tile. */
  readonly arrays: readonly ArrayDescription[];
}

/** The reply to a request that failed. */
export interface ErrorReply {
  /** The kind of the reply. */
  readonly type: "error";
  /** The text of the error. */
  readonly error: string;
}

/** Return the request for the image of a tile. */
export function imageRequest({ x, y, z }: TileIndex): ImageRequest {
  return { type: "image", index: { x, y, z } };
}

/** Return the request for the arrays `names` of a tile. */
export function arraysRequest(
  { x, y, z }: TileIndex,
  names: readonly string[],
): ArraysRequest {
  return { type: "arrays", index: { x, y, z }, arrays: [...names] };
}
