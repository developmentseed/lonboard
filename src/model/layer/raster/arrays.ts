import type {
  ArrayWithAxes,
  InputArray,
  StorageType,
} from "@developmentseed/raster-expr-webgpu-runtime";
import type { SourceTile } from "../../../gpu/raster/tile-runner.js";
import type { ArraysReply } from "./messages.js";

/** The typed array of each data type. */
const TYPED_ARRAYS = {
  int8: Int8Array,
  int16: Int16Array,
  int32: Int32Array,
  uint8: Uint8Array,
  uint16: Uint16Array,
  uint32: Uint32Array,
  float32: Float32Array,
} as const;

/**
 * Return the arrays of a tile from an `arrays` reply and the buffers of its
 * message.
 *
 * An array is a view of its buffer, with no copy. A typed array cannot start
 * at an offset that is not a multiple of the size of its elements, so an
 * array of such a buffer is a copy.
 */
export function decodeTileArrays(
  reply: ArraysReply,
  buffers: readonly DataView[],
): SourceTile {
  const maskCount = reply.arrays.filter(({ mask }) => mask !== null).length;
  if (buffers.length !== reply.arrays.length + maskCount) {
    throw new Error(
      `The reply has ${reply.arrays.length} arrays, ${maskCount} masks and ${buffers.length} buffers`,
    );
  }

  const arrays = new Map<string, ArrayWithAxes>();
  const masks = new Map<string, Uint8Array>();
  let next = 0;
  for (const { name, dtype, axes, mask } of reply.arrays) {
    arrays.set(name, { data: typedArray(dtype, buffers[next]), axes });
    next += 1;

    if (mask !== null) {
      const { buffer, byteOffset, byteLength } = buffers[next];
      masks.set(mask, new Uint8Array(buffer, byteOffset, byteLength));
      next += 1;
    }
  }
  return { width: reply.width, height: reply.height, arrays, masks };
}

/** Return the elements of a buffer as the typed array of `dtype`. */
function typedArray(dtype: StorageType, view: DataView): InputArray {
  const TypedArray = TYPED_ARRAYS[dtype];
  // TypeScript does not let this happen. Python can send any data type.
  if (TypedArray === undefined) {
    throw new TypeError(`The data type ${dtype} is not one that a tile has`);
  }

  const { buffer, byteOffset, byteLength } = view;
  if (!(buffer instanceof ArrayBuffer)) {
    throw new TypeError("SharedArrayBuffer is not supported");
  }

  const length = byteLength / TypedArray.BYTES_PER_ELEMENT;
  if (byteOffset % TypedArray.BYTES_PER_ELEMENT === 0) {
    return new TypedArray(buffer, byteOffset, length);
  }

  return new TypedArray(buffer.slice(byteOffset, byteOffset + byteLength));
}
