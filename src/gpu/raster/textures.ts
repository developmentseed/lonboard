import type { Color } from "@developmentseed/raster-expr-webgpu-runtime";
import type { Device, SamplerProps, TextureFormat } from "@luma.gl/core";
import { Texture } from "@luma.gl/core";

/** The two textures on the device of deck.gl that hold the color of a tile. */
export interface ColorTextures {
  /** `rgba8unorm`: the red, green, blue and alpha of each pixel. */
  readonly color: Texture;
  /** `r8unorm`: 1 (read as 1/255) where the pixel is valid, and 0 where not. */
  readonly valid: Texture;
}

/** Nearest sampling with no mipmaps, so that the colors of pixels never blend. */
const NEAREST: SamplerProps = {
  minFilter: "nearest",
  magFilter: "nearest",
  mipmapFilter: "none",
  addressModeU: "clamp-to-edge",
  addressModeV: "clamp-to-edge",
};

/** The number of bytes of one pixel of each texture. */
export const TEXTURE_BYTES_PER_PIXEL = {
  r8unorm: 1,
  rgba8unorm: 4,
} as const;

/** Create the two textures of the color of a tile on `device`, with no data. */
export function createColorTextures(
  device: Device,
  width: number,
  height: number,
  label: string,
): ColorTextures {
  return {
    color: createTexture(device, "rgba8unorm", width, height, `${label}-color`),
    valid: createTexture(device, "r8unorm", width, height, `${label}-valid`),
  };
}

/**
 * Write `color` into the two textures, in place. The color must have the size
 * of the textures.
 */
export function writeColorTextures(
  textures: ColorTextures,
  color: Color,
): void {
  const { width, height } = textures.valid;
  if (color.valid.length !== width * height) {
    throw new Error(
      `The color has ${color.valid.length} pixels, and the textures are ${width} x ${height}`,
    );
  }

  write(textures.color, color.bytes, TEXTURE_BYTES_PER_PIXEL.rgba8unorm);
  write(textures.valid, color.valid, TEXTURE_BYTES_PER_PIXEL.r8unorm);
}

/** Make each pixel of the two textures not valid, so that a tile draws nothing. */
export function clearColorTextures({ valid }: ColorTextures): void {
  const pixels = new Uint8Array(valid.width * valid.height);
  write(valid, pixels, TEXTURE_BYTES_PER_PIXEL.r8unorm);
}

/** Destroy the two textures. */
export function destroyColorTextures(textures: ColorTextures): void {
  textures.color.destroy();
  textures.valid.destroy();
}

/** The bytes of the two textures of a tile, row after row. */
export interface TextureBytes {
  /** Four bytes for each pixel: red, green, blue and alpha. */
  readonly color: Uint8Array;
  /** One byte for each pixel: 1 where the pixel is valid, and 0 where not. */
  readonly valid: Uint8Array;
}

/** Read the bytes of the two textures back from the GPU. */
export function readColorTextures(textures: ColorTextures): TextureBytes {
  return {
    color: read(textures.color, TEXTURE_BYTES_PER_PIXEL.rgba8unorm),
    valid: read(textures.valid, TEXTURE_BYTES_PER_PIXEL.r8unorm),
  };
}

/**
 * Read the data of a texture back from the GPU, with no padding between its
 * rows.
 */
function read(texture: Texture, bytesPerPixel: number): Uint8Array {
  const { width, height } = texture;
  const { bytesPerRow } = texture.computeMemoryLayout();
  const data = texture.readDataSyncWebGL();
  const bytes = ArrayBuffer.isView(data)
    ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength)
    : new Uint8Array(data);
  const rowLength = width * bytesPerPixel;
  const rows = new Uint8Array(rowLength * height);
  for (let row = 0; row < height; row++) {
    const start = row * bytesPerRow;
    rows.set(bytes.subarray(start, start + rowLength), row * rowLength);
  }
  return rows;
}

/** Write the data of each pixel into a texture, row after row. */
function write(
  texture: Texture,
  data: Uint8Array | Uint8ClampedArray,
  bytesPerPixel: number,
): void {
  texture.writeData(data, {
    bytesPerRow: texture.width * bytesPerPixel,
    rowsPerImage: texture.height,
  });
}

/** Create an empty texture with nearest sampling. */
function createTexture(
  device: Device,
  format: TextureFormat & keyof typeof TEXTURE_BYTES_PER_PIXEL,
  width: number,
  height: number,
  id: string,
): Texture {
  return device.createTexture({
    id,
    format,
    width,
    height,
    mipLevels: 1,
    usage: Texture.SAMPLE | Texture.COPY_DST,
    sampler: NEAREST,
  });
}
