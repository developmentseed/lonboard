/// <reference types="@webgpu/types" />

/**
 * An error for a page that has no WebGPU device, or that lost it. Its message
 * names the cause.
 */
export class WebGpuUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WebGpuUnavailableError";
  }
}

/** The time before the second request for an adapter, in ms. */
const ADAPTER_RETRY_MS = 1000;

/**
 * The device of this copy of the module, requested at the first call of
 * `gpuDevice`. Each map loads a copy of the bundle, so each map has a device of
 * its own.
 */
let device: Promise<GPUDevice> | null = null;

/**
 * Return the WebGPU device that the raster layers of one map share.
 *
 * The first call requests the device, and so does the first call after the
 * device is lost. The promise rejects with a {@link WebGpuUnavailableError}
 * for a page with no WebGPU device.
 */
export function gpuDevice(): Promise<GPUDevice> {
  device ??= requestDevice().then((requested) => {
    // A lost device runs nothing more, so the next call requests a new one.
    void requested.lost.then(() => {
      device = null;
    });
    return requested;
  });
  return device;
}

/**
 * Request a WebGPU device.
 *
 * On some machines, the first request for an adapter after the browser starts
 * gives `null`, so this function asks a second time. It throws a
 * {@link WebGpuUnavailableError} that names the cause, because the fix differs
 * for each one.
 */
async function requestDevice(): Promise<GPUDevice> {
  if (!("gpu" in navigator)) {
    // The browser gives WebGPU only to a secure context.
    throw new WebGpuUnavailableError(
      window.isSecureContext
        ? "This browser has no WebGPU."
        : "WebGPU needs HTTPS or localhost. This page is on plain HTTP.",
    );
  }

  let adapter = await navigator.gpu.requestAdapter();
  if (adapter === null) {
    await new Promise((resolve) => setTimeout(resolve, ADAPTER_RETRY_MS));
    adapter = await navigator.gpu.requestAdapter();
  }
  if (adapter === null) {
    throw new WebGpuUnavailableError(
      "This browser has WebGPU, but it found no GPU that it can use.",
    );
  }

  return adapter.requestDevice();
}
