# Raster tile caching design

**Date:** 2026-12-15
**PRs:** [#1432](https://github.com/developmentseed/lonboard/pull/1432) (step 1), [#1433](https://github.com/developmentseed/lonboard/pull/1433) (step 2) and [#1434](https://github.com/developmentseed/lonboard/pull/1434) (step 3), one stack. [#1359](https://github.com/developmentseed/lonboard/pull/1359) goes on top of it.
**Status:** Kyle accepted the recommendations on 2026-12-15 ("all of those recommendations sound good for now"). The page memory is a prototype in the PRs above. The kernel memory is not started.
**Scope:** The data of the tiles of a `RasterLayer`, on the GPU, in the page, in the browser's disk storage, in the Python kernel and on Python's disk. Not in scope: a public API for caching, a change to the public API of deck.gl-raster, animation.
**Amended:** 2026-12-16: the choices are decided. A sharded Zarr array is the work of the later `ZarrSource`. The page memory is written and measured. It needs a small change in Python, because only #1359 named the arrays of a tile request.

## The question

> Shouldn't it be instant to just set a new expression on `render`. That's crucial for us.

How should Lonboard cache raster tile data so that a change of `render`, of a parameter or of the view is instant when the data is already close? Kyle named the levels: "We have GPU, CPU, browser disk, and, in the case of Lonboard, Python disk." The memory of the Python kernel is a fifth one.

His rules for the answer:

- **Never show old data.** "It's ok and proper for the map to go blank temporarily IF the frontend doesn't have the required data." A coarser tile of the correct data is fine while a fine tile loads.
- **Fetch only what is missing.** "It should ideally ONLY fetch the new bands/attributes, not all the data."
- **Keep it internal.** No public API and no promise about caching, so that the design can move to deck.gl-raster later.
- **The target is data that comes from an object store over a network.** Data in memory needs no cache in Python, and a local file needs no disk cache.

## Choices

Kyle took the recommendation of each one "for now". The alternatives stay here for a later change. Only choices 4, 5 and 6 affect the first PRs.

1. **How does a disk cache know that its data is current?** An object can change at the same URL.
   - *Recommended:* keep data on disk only with a version that can be checked: an Icechunk snapshot, or an `ETag` that is checked again once per session. Data with no version does not go to disk.
   - *Alternative:* trust a URL for a fixed time, such as one day. This covers more stores, and it can show old data.
2. **Is a disk cache on by default?** It writes data, which can be private, to a home directory or a browser profile. With no public API, a user could not turn it off.
   - *Recommended:* no disk cache until there is a setting for it.
   - *Alternative:* on from the start, with a size limit.
3. **Which sources get a Python disk cache?** No source of today holds its store: the user opens the `GeoTIFF`, the `Dataset` or the `DataTree`, and Lonboard gets the opened object.
   - *Recommended:* only a source that opens its store itself, such as a later Zarr source. Until then, a user can open the data through a store that caches.
   - *Alternative:* take the store out of the private attributes of xarray and Async-GeoTIFF.
4. **How much memory?**
   - *Recommended:* 1 GiB of arrays for each map in the page, and 1 GiB of chunks for each kernel. The GPU keeps the limit that it has: the trait `max_cache_byte_size`, 256 MiB for each layer.
   - *Alternative:* less, such as 512 MiB each, for small laptops and shared hubs. On a computer whose GPU uses the main memory, an array on the GPU and in the page takes that memory two times.
5. **Is a source that is made again new data?** This happens when a user runs a cell with `XarraySource(ds)` again.
   - *Recommended:* yes. Nothing is reused, so to run the cell again is also the way to refresh the data. The docs then advise one cell for the source and another for `render`.
   - *Alternative:* reuse the data when the arrays of the `Dataset` are the same objects. This works for `ds["air"]`. It does not work for `ds.isel(time=0)["air"]`, which is a new object at each call.
6. **What does the map show while the page computes new colors?** This takes about 0.1 s when the page has the arrays.
   - *Recommended:* the complete old picture, and then the whole map changes in one step: a tile shows its new colors, or goes blank if it lacks an array. If the browser refuses the new shader, the map goes blank and shows the error. Today it keeps the old colors, which breaks the rule.
   - *Alternative:* go blank at once. The map then flashes at each change of `render`.

## Short answer

- **The page is the level that matters, and it has no cache of arrays today.** Its only cache is the tile cache of deck.gl, which holds the arrays on the GPU in the form that one shader reads. A shader that reads other arrays drops everything.
- **Keep each array in the memory of the page, by its name and its tile.** A new `render` then uploads the arrays that the page has, and asks Python only for those that it lacks. In #1359 the tile request names its arrays already, and the first PR brings that to `main`.
- **Change the tiles in place.** deck.gl can empty one tile, load it again and show a coarser tile meanwhile. It needs no change in deck.gl or deck.gl-raster.
- **Next, keep decoded chunks in the kernel.** Today, tiles that share a chunk each read it from the store.
- **Build no disk cache now.** Both need an identity for the data that the current sources cannot give.

## Today

At `c3c0cb9`, the head of #1359. I measured these on a tree of two variables, `DEM` and `hillshade`, with two tiles in view:

| New `render` | Tile requests | Arrays asked | What is really missing |
|---|---|---|---|
| The same variable, another formula | 0 | none | nothing |
| `DEM` → `hillshade` | 2 | `hillshade` | `hillshade` |
| → both | **2** | `DEM`, `hillshade` | nothing: the page had both before |
| Both, in the other order | **2** | `DEM`, `hillshade` | nothing |
| → `DEM` only | **2** | `DEM` | nothing |

The cause is [`canRun`](https://github.com/developmentseed/lonboard/blob/c3c0cb972e3ded7965b19147f60c69692fbf2782/src/gpu/raster/tile-runner.ts), which accepts a new shader only if it reads the same arrays in the same order. If not, `reloadTiles` makes a new deck.gl layer with an empty cache. A `COGSource` does not have this problem, because all bands of the file are one array.

Python has no cache. For each tile request it reads the store again:

| Tiles asked | Reads of chunks | Distinct chunks |
|---|---|---|
| One tile, two times | 2 | 1 |
| 4 tiles of 300 px, on chunks of 400 px | **9** | 4 |
| 16 tiles of 512 px, inside one chunk of 4096 px | **16** | 1 |

With the page memory, on the same tree, the five changes make 2 requests in place of 10: each tile asks for `hillshade` one time.

## The levels

| Level | What it keeps | Key | Where it lives | Limit | Build it? |
|---|---|---|---|---|---|
| **GPU** | The arrays that the current shader reads, and the colors | The tile of a layer | The tile cache of deck.gl, as today | `max_cache_byte_size`, 256 MiB per layer | exists |
| **Page memory** | Each array of a tile, as Python sent it, with its mask | Array name, `z`, `x`, `y` | The map, shared by its layers | 1 GiB per map | **first** |
| **Browser disk** | The same arrays | Version of the data, array, tile | The origin of the page | The quota of the browser | no |
| **Kernel memory** | Each decoded chunk | Source, level, array, chunk | The kernel, shared by all maps | 1 GiB per kernel | **second** |
| **Python disk** | The bytes of the store, still compressed | Store, object, byte range, version | A directory | To decide | later |

Each level evicts what was used least recently.

### GPU

The GPU keeps only what the current shader reads. It does not need to keep other arrays, because an upload from the page is fast. For 16 tiles of 512 px, one `float32` array uploads in 19 ms, and the shader runs and gives its colors back in 33 ms.

If that becomes too slow, an array can stay on the GPU when only the others change. The runtime of raster-expr takes all the inputs of a tile in one call, but its `TileInputs` is a plain object, and one that I composed from two uploads gave the same colors. This is not part of the first step.

A lost device frees this level. The page memory stays valid.

### Page memory

- **The unit is one array of one tile,** with its mask. It is the buffer of the message, with no copy. The JupyterLab code for both of its protocols gives each buffer its own memory, so an evicted array frees its bytes. Another front end could share one block of memory between buffers, and then the count of bytes is too low.
- **The name of an array is its identity.** Each source makes its names from a counter, such as `xarray-3/DEM`, so one name never means two sources in one kernel. The grid, the data type and the nodata value belong to the source, and they do not change.
- **It lives in the map.** Each map loads its own copy of the page code, so two layers of one map share the cache, and two maps do not. The memory of the kernel serves a second map.
- **Nothing else invalidates an entry.** A source is a snapshot: to see data that changed, make a new source. After a kernel restart, a new map starts with an empty cache, so a name that the counter gives again finds nothing old.
- **An error is not cached,** so a later load of the tile asks Python again.

### Kernel memory

- **The unit is one decoded chunk of one array,** after the selection that the user made, such as one time step. For a `COGSource`, it is an internal tile of the file.
- **One read for each chunk.** A tile that needs a chunk that is being read waits for that read. This matters as much as the cache: 16 tiles inside one large chunk start 16 reads and 16 decodes today.
- **The key has the source object,** so the chunks go when the source goes (choice 5).
- **Data in memory is not cached.** xarray has only a private test for this, `_in_memory`, so the PR must choose between that and a check of its own.
- **A callback uses it too.** A new callback as `render` makes Python draw each tile again, and then it does not read the store again.
- **No added copy when a tile is one chunk:** the tile is a view of it. Else Python joins the parts of several chunks, which is a copy that the read of today makes too.

### Python disk

The right unit is the bytes of the store, in a store that wraps the real one. They are compressed, and each source, time step and kernel can share them.

The cost of a check depends on the layout, if choice 1 is as recommended:

| Data | Checks in a session |
|---|---|
| Icechunk | One for the store, because a snapshot does not change |
| COG | One for each file |
| Plain Zarr | One for each chunk or shard that is read. This saves the download and not the round trip |

obstore has the conditional read for this, `if_none_match`.

zarr-python has an experimental `CacheStore`, and it does not fit as it is. In 3.4.2 it answered from the disk after a restart of the store object, which is good. But it also gave **the old values after the store changed**, because it checks only an age. It keeps reads of a byte range in memory only, which are the reads of a sharded array.

### Browser disk

I would not build this one. When the page reloads and the kernel still runs, the kernel memory has the chunks. So this level helps only when the kernel restarted or the link from the kernel to the browser is slow. It has these limits:

- **It can disappear.** Storage is "best-effort" at first, and the browser [should clear it under storage pressure](https://storage.spec.whatwg.org/#storage-pressure).
- **It belongs to one origin,** and the port is part of an origin. Jupyter on another port starts with an empty cache.
- **Some pages have none.** A page with an opaque origin, such as a sandboxed frame, [gets no storage](https://storage.spec.whatwg.org/#obtain-a-storage-key).
- **The fast file API works [only in a dedicated worker](https://fs.spec.whatwg.org/#api-filesystemfilehandle-createsyncaccesshandle),** so this needs a worker in the bundle of Lonboard.

The Cache API is no shortcut for deck.gl-raster either: [`put` refuses a response with status 206](https://w3c.github.io/ServiceWorker/#cache-put), which is the answer to a range request.

## What each action costs

This is with page memory and kernel memory in place. "Run" is the shader and its colors back from the GPU: 33 ms for 16 tiles of 512 px.

| Action | GPU | Page memory | Kernel memory | Store |
|---|---|---|---|---|
| A parameter changes | run | – | – | – |
| New `render`, same arrays | compile, run | – | – | – |
| New `render`, arrays that the page has | compile, upload, run | **hit** | – | – |
| New `render`, one new array | compile, upload, run | hit for the others | asked for **the new array only** | only its chunks |
| Pan or zoom back | nothing, or upload and run | hit | – | – |
| Pan or zoom to a new place | upload, run | miss | hit for a shared chunk | the other chunks |
| A second layer of the source, same map | upload, run | **hit** | – | – |
| A second map of the source | upload, run | empty | **hit** | – |
| The page reloads, the kernel runs | upload, run | empty | **hit** | – |
| The source is made again | upload, run | miss | miss | all chunks in view |
| The kernel restarts | upload, run | empty | empty | all, or the Python disk if it exists |

The compile of a shader took 0.3 to 23 ms, and 147 ms for the first one after the browser started.

**One cost here is not a cache miss.** A parameter runs the shader on each tile that deck.gl keeps, also on hidden ones. With one `float32` array, 256 MiB holds about 113 tiles of 512 px, so after a long pan a step of a slider does about 7 times the work of 16 visible tiles. So a change runs only the visible tiles and empties the hidden ones. A hidden tile runs when it comes back, on its arrays in the page memory.

## How a new `render` works in the page

1. Compile the new shader. A newer `render` replaces this one, as today.
2. Take the tiles in view, and their coarser ancestors. Where the page memory has each array, upload the arrays and run the shader.
3. In one step, show the new colors and empty each other tile that the layer keeps. An empty tile frees its memory on the GPU.
4. deck.gl loads the empty tiles in view again. It draws a coarser tile that has the new colors, or nothing.
5. For each of those tiles, the page asks Python for the missing arrays only.

A tile that was loading during the change is not emptied. When its arrays arrive, it checks the newest shader, and it asks for another array if that shader needs one.

**To empty a tile** is to set its `content` to `null` and to call `setNeedsReload()`, on the `Tile2DHeader` that `onTileLoad` gives. I ran this on the `Tileset2D` of deck.gl 9.4.2:

- The tiles in view load again, and the coarser tiles show meanwhile.
- A hidden tile loads only when the view comes back to it.
- **deck.gl counts the bytes of a reloaded tile again** and does not subtract the old ones. With a limit in bytes, it then drops tiles too early. The page must add the bytes of the emptied tiles to the `maxCacheByteSize` that it passes. With that, no tile was dropped.
- deck.gl does not call `onTileUnload` for the old content, so the page must free it first.

The simple alternative is to keep `reloadTiles`, and to answer it from the page memory. It is a smaller change, but the map flashes blank at each change, and it loses the coarser tiles.

## Chunks and tiles

The grid of the tiles follows the chunks of the first variable. Four cases do not fit:

| Case | Today | Proposal |
|---|---|---|
| Another variable has other chunks | 9 reads of 4 chunks | Kernel memory: 4 reads |
| A chunk is larger than 2048 px | Tiles of 512 px, and each one reads the whole chunk | Kernel memory: 1 read |
| **The array is sharded** | **A tile is a whole shard:** 2048 px for inner chunks of 512 px, because xarray gives the shard as the preferred chunk | The later `ZarrSource` knows the shards, and its tiles follow the inner chunks |
| A chunk has many time steps | The next time step reads the same chunks again | Python disk, or a user's own caching store |

**Rechunk in the kernel, and not in the page or for the GPU.** The kernel reads whole chunks and cuts tiles from them. The page then has one array for each tile, which is what the GPU draws. To cut in the page would send data that the map does not show.

A cache cannot fix the first view of a store that is made for analysis, with small chunks in space and long ones in time. Such a store needs a second copy with other chunks, which is the work of the person who makes the data ([deck.gl-raster#601](https://github.com/developmentseed/deck.gl-raster/issues/601)). Lonboard must not write one without a request.

## What can move to deck.gl-raster

Everything above works with the public API of deck.gl-raster 0.10. The design of [deck.gl-raster#516](https://github.com/developmentseed/deck.gl-raster/issues/516) has the same two steps, and Lonboard keeps them apart from the start:

| In Lonboard | In the design of #516 |
|---|---|
| Get the arrays of a tile, from the page memory or Python | `getTileData` |
| Upload the arrays, run the shader, make the textures | `makeTileResources` |
| Free them | `releaseTileResources` |
| The page memory, by the name of the array | The cache on the source, instead of on the layer |

The cache of the page is a module of its own, `src/tile-cache/`. It imports no widget, no deck.gl and no raster-expr: it takes a function that loads the missing arrays. That module is the part that moves.

Two things need a better form upstream than Lonboard can give them:

- **A way to empty one tile.** Lonboard writes to a field of `Tile2DHeader`. deck.gl v10 rewrites `Tileset2D` ([deck.gl-raster#846](https://github.com/developmentseed/deck.gl-raster/issues/846)), so a test must fail if this stops to work.
- **The arrays that a render needs.** #516 has one `getTileData` for all data of a tile. Upstream needs a way to say that a new `renderTile` reads other arrays.

## Order of the work

1. **The page names the arrays of a tile request.** This part of #1359 comes first, so that the page can ask for one array.
2. **The page memory, and the change in place.** #1359 goes on top of it.
   - A reply with a mask and more than one array is an error for now, because the message does not say which array a mask belongs to. No source sends one yet.
3. **Only visible tiles run** for a change of a parameter.
4. **The kernel memory,** with one read for each chunk.

**After step 2, #1359 can merge.** This is the time from the new value of `render` in Python until each of 16 tiles of 512 px shows it. The data is in the memory of Python, so a store on a network adds its own time to each request:

| New `render` | #1359 alone | With steps 1 to 3 |
|---|---|---|
| An array that the page never had | 0.9 s, 16 requests | 0.9 s, 16 requests |
| One array that the page had before | 0.9 s, 16 requests | **0.12 s, no request** |
| Two arrays that the page had before | 1.7 s, 16 requests | **0.15 s, no request** |

## What I would not build yet

- **Both disk caches,** for the reasons above. Python disk comes back with the source that opens its own Zarr store.
- **Loading arrays before an expression reads them.** It costs network and memory for data that a user may not draw.
- **A coarse tile that is loaded only as a placeholder** ([deck.gl-raster#748](https://github.com/developmentseed/deck.gl-raster/issues/748)). It belongs upstream.
- **Arrays shared between maps in the page.** Each map has its own GPU device and its own copy of the code. The kernel memory serves this case.
- **A cache of GPU arrays apart from the tiles.** The upload is too fast to need it.
- **New traits for the limits.** They would be a promise about caching.

## How I measured

- **GPU times:** the WebGPU runtime of raster-expr 0.1.0-alpha.3 in headless Chromium, on an NVIDIA GTX 950, the median of 9 runs. For 8 tiles of 1024 px, an array uploads in 27 ms and a run takes 59 ms.
- **Requests:** a script that counts the calls of Python at #1359, in Chromium with a software GPU.
- **Reads of chunks:** a Zarr store that counts its reads, with zarr-python 3.4.2 and xarray 2026.12.0, on a local disk.
- **Tiles of deck.gl:** the class `Tileset2D` alone, in Node.
- **Time of a new `render`:** the prototype on top of #1359, on the same GPU, the median of 6 changes.

**Not run:** the widgets after a reload of the page, and front ends other than the test page of Solara. The factor of 7 for hidden tiles is a calculation.
