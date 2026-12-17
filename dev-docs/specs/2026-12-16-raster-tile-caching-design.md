# Raster tile caching design

**Date:** 2026-12-15
**PRs:** [#1432](https://github.com/developmentseed/lonboard/pull/1432) (step 1), [#1433](https://github.com/developmentseed/lonboard/pull/1433) (step 2) and [#1434](https://github.com/developmentseed/lonboard/pull/1434) (step 3), one stack. [#1359](https://github.com/developmentseed/lonboard/pull/1359) goes on top of it.
**Status:** The choices are decided ([#1431](https://github.com/developmentseed/lonboard/pull/1431)). The page memory is in review in the PRs above. The shared reads in Python and the disk cache are not started.
**Scope:** The data of the tiles of a `RasterLayer`, on the GPU, in the page, in the browser's disk storage, in the Python kernel and on Python's disk. Not in scope: a public API for caching, a change to the public API of deck.gl-raster, animation.
**Amended:** 2026-12-16: the choices are decided. A sharded Zarr array is the work of the later `ZarrSource`. The page memory is written and measured. It needs a small change in Python, because only #1359 named the arrays of a tile request.
**Amended:** 2026-12-16, in the review of #1431: the disk holds raw bytes, and the memory holds decoded arrays. So no two levels hold the same data. Lonboard gets a disk cache with the later `ZarrSource`, and the browser disk goes to deck.gl-raster. An `XarraySource` takes any query, and Lonboard does not look for the store behind it. A disk cache lives for one session, and each source has a UUID for the keys of its arrays.
**Amended:** 2026-12-17, with [#1432](https://github.com/developmentseed/lonboard/pull/1432): in a reply, a mask is a part of its array. So a reply with masks and more than one array is not an error, and the note on it in the order of the work is gone.

## The question

> Shouldn't it be instant to just set a new expression on `render`. That's crucial for us.

How should Lonboard cache raster tile data so that a change of `render`, of a parameter or of the view is instant when the data is already close? Kyle named the levels: "We have GPU, CPU, browser disk, and, in the case of Lonboard, Python disk." The memory of the Python kernel is a fifth one.

His rules for the answer:

- **Never show old data, and never a mix of old and new data.** The complete old picture can stay for a moment, until the new one is ready (choice 6). Where data is missing, "it's ok and proper for the map to go blank temporarily IF the frontend doesn't have the required data." A coarser tile of the correct data is fine while a fine tile loads.
- **Fetch only what is missing.** "It should ideally ONLY fetch the new bands/attributes, not all the data."
- **Keep it internal.** No public API and no promise about caching, so that the design can move to deck.gl-raster later. The one exception is a preliminary switch for the later disk cache (choice 2).
- **The target is data that comes from an object store over a network.** Data in memory needs no cache in Python, and a local file needs no disk cache.

## Choices

Kyle took the recommendation of each one "for now" on 2026-12-15, and the review of #1431 then changed choices 1 to 3 and made the others clearer. The alternatives stay here for a later change. Only choices 4, 5 and 6 affect the first PRs.

1. **How does a disk cache know that its data is current?** An object can change at the same URL.
   - *Decided:* the cache lives for one session, and the next session starts with an empty one. Kyle's words: "if you close JupyterLab and reopen it tomorrow, it shouldn't render yesterday's data". Here, a session is the life of the Python kernel. Lonboard does not check an object again within a session.
   - *Not taken:* data that stays on disk between sessions, with a version that Lonboard checks, such as an Icechunk snapshot or an `ETag`.
2. **Can a user turn the disk cache off?** It writes data, which can be private, to the disk.
   - *Decided:* yes, with a preliminary API, "so that we can start with a disk cache supported. We'll just specify that it isn't a public API and could change".
   - *Decided:* one switch for the whole kernel, in `lonboard.experimental`, on by default. It comes with the Python disk of `ZarrSource`. Kyle's words, of this proposal: "Yes, I like the idea of having configs in `lonboard.experimental`". The limits of the caches can go there too, when a user needs to change one.
3. **What does each level hold?** Kyle: "are all of these caches storing the _SAME_ data? That seems duplicative".
   - *Decided:* "disk holds raw bytes, memory holds decoded arrays", which Kyle called "a good target". Raw bytes are those of the store, still compressed. They take less space, and one read of the store serves each time step and each tile of a chunk.
   - *So a source needs its store for a disk cache.* The later `ZarrSource` has it. An `XarraySource` does not: it "should not look for the store behind it". Lonboard does not compress its arrays again to store them: "Not sure if we really want to compress Xarray chunks to store them".
4. **How much memory?**
   - *Decided:* 1 GiB for each cache, "as long as it gets cleaned up when the session ends": the arrays of each map in the page, and later the raw bytes of each kernel on the disk. Python keeps no chunks in its own memory, because the user needs that for the analysis. The GPU keeps the limit that it has: the trait `max_cache_byte_size`, 256 MiB for each layer.
   - *Alternative:* less, such as 512 MiB each, for small laptops and shared hubs. On a computer whose GPU uses the main memory, an array on the GPU and in the page takes that memory two times.
5. **Is a source that is made again new data?** This happens when a user runs a cell with `XarraySource(ds)` again.
   - *Decided:* yes. Nothing is reused, so to run the cell again is also the way to refresh the data. Kyle: "I think that's a good heuristic. In theory the user should only need to do `XarraySource(ds)` a single time for a given Xarray input." The docs then advise one cell for the source and another for `render`.
   - *The cost:* a new source reads only metadata, but the old expressions and the old layer read the old source. So the user makes the expressions and the layer again too, and opens the `Dataset` again if its shape changed. Kyle first asked if this is "too heavy-handed", and then agreed that "data that changes within a session is a rare case and we shouldn't design for that up front".
   - *Possible later:* a preliminary method that drops the data of a source, in the kernel and in the page, and keeps the source, its expressions and its layers. It can be added with no break, when a user needs it.
   - *Alternative:* reuse the data when the arrays of the `Dataset` are the same objects. This works for `ds["air"]`. It does not work for `ds.isel(time=0)["air"]`, which is a new object at each call.
6. **What does the map show while the page computes new colors?** This takes about 0.1 s when the page has the arrays.
   - *Decided:* the complete old picture, and then the whole map changes in one step. Kyle's words: "it's ok to render old data temporarily but never as a **mix** of old data and new data". In that step, a tile shows its new colors, or goes blank if it lacks an array. If the browser refuses the new shader, the map goes blank and shows the error. Today it keeps the old colors, which breaks the rule.
   - *Alternative:* go blank at once. The map then flashes at each change of `render`.

## Short answer

- **The page is the level that matters, and it has no cache of arrays today.** Its only cache is the tile cache of deck.gl, which holds the arrays on the GPU in the form that one shader reads. A shader that reads other arrays drops everything.
- **Keep each array in the memory of the page, by its source, its name and its tile.** A new `render` then uploads the arrays that the page has, and asks Python only for those that it lacks. In #1359 the tile request names its arrays already, and the first PR brings that to `main`.
- **Change the tiles in place.** deck.gl can empty one tile, load it again and show a coarser tile meanwhile. It needs no change in deck.gl or deck.gl-raster.
- **Next, let the tiles that load together share one read of a chunk** in Python. Today, each one reads and decodes it.
- **Later, keep raw bytes on the disk where the store is:** in Python for a `ZarrSource`, and in the browser for deck.gl-raster.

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
| **Page memory** | Each array of a tile, as Python sent it, with its mask | Source, array name, `z`, `x`, `y` | The map, shared by its layers | 1 GiB per map | **first** |
| **Python disk** | The raw bytes of the store | Source, path in the store, byte range | A temporary directory of the kernel | 1 GiB per kernel | with `ZarrSource` |
| **Browser disk** | The raw bytes of the store | File, byte range | The origin of the page | To decide | in deck.gl-raster |

The page of Lonboard has no raw bytes, because Python opens the store. So the browser disk is a level of deck.gl-raster and not of Lonboard. Kyle decided this on 2026-12-16: "it's fine for OPFS to not exist for Lonboard, only for deck.gl-raster".

Each level evicts what was used least recently.

### GPU

The GPU keeps only what the current shader reads. It does not need to keep other arrays, because an upload from the page is fast. For 16 tiles of 512 px, one `float32` array uploads in 19 ms, and the shader runs and gives its colors back in 33 ms.

If that becomes too slow, an array can stay on the GPU when only the others change. The runtime of raster-expr takes all the inputs of a tile in one call, but its `TileInputs` is a plain object, and one that I composed from two uploads gave the same colors. This is not part of the first step. An animation can need more than this, because it shows many arrays one after another. It is not in scope here.

A lost device frees this level. The page memory stays valid.

### Page memory

- **The unit is one array of one tile,** with its mask. It is the buffer of the message, with no copy. The JupyterLab code for both of its protocols gives each buffer its own memory, so an evicted array frees its bytes. Another front end could share one block of memory between buffers, and then the count of bytes is too low.
- **The UUID of the source and the name of the array are the identity.** Each source gets a random UUID when it is made (#1433). The names alone are not enough: they come from a counter, such as `xarray-3/DEM`, which starts again in each kernel. The grid, the data type and the nodata value belong to the source, and they do not change.
- **It lives in the map.** Each map loads its own copy of the page code, so two layers of one map share the cache, and two maps do not. A second map asks Python again.
- **Nothing else invalidates an entry.** A source is a snapshot: to see data that changed, make a new source. A new kernel makes new sources, so it finds nothing old.
- **An error is not cached,** so a later load of the tile asks Python again.

### What each source does

| Source | What the user gives | What Lonboard can cache |
|---|---|---|
| `XarraySource` | Any query of xarray | The decoded arrays, in the page |
| `COGSource` | An open `GeoTIFF` | The decoded arrays, in the page |
| `ZarrSource`, later | An array of zarr-python or of Zarrista | The decoded arrays, in the page, and the raw bytes, on Python's disk |

**An `XarraySource` takes any query of xarray.** Kyle: "I like the idea where the user just passes in any arbitrary xarray query". So Lonboard treats its data as decoded arrays from an unknown place. For a query that computes, such as a mean over time in dask, a tile that the page dropped computes again. The user can call `.persist()` first, and then dask keeps the result.

### Python: one read for each chunk

Python keeps no decoded chunk for later, not in memory and not on the disk. Kyle, of its memory: "The user could be doing other things with their notebook analysis."

A tile that needs a chunk that is being read waits for that read, and Python drops the chunk when those tiles have it. Today, 16 tiles inside one large chunk start 16 reads and 16 decodes at the same time, so this also takes less memory than today. It works for each source.

A pan inside a large chunk still reads it again later. If that is too slow in use, Python can keep such a chunk as a decoded file and map it into memory. I measured this with chunks of 64 MiB: a tile of 512 px takes 5 ms the first time and 0.15 ms after that, the process gets no private memory, and a new decode takes 189 ms. It breaks the rule of raw bytes on the disk, so it is only for a chunk that covers more than one tile.

### Python disk

This level comes with the later `ZarrSource`.

**The raw bytes pass the store, so a store that wraps the real one can keep them.** It needs no hook in a codec. I tested this with zarr-python on an array that was open already, which is what a user gives to a `ZarrSource`: the source opens the array again on a wrapped store. A second read of the whole array then read nothing from the real store. The files took 8 MiB for 16 MiB of decoded data.

- **The array and the store of the user do not change.** Kyle: "we shouldn't be modifying the user's input zarr store". The source makes a second array of its own, on a wrapper that only reads. I tested it: the array of the user has the same store object after that, its files are the same, and a write through the second array is an error.
- **It lives for one session.** The files are in a temporary directory of the kernel, which deletes it at its end. A kernel that is killed cannot do that, so Lonboard also deletes the directories of kernels that no longer run.
- **A `CacheStore` of zarr-python does this already, as an experiment.** It keeps reads of a byte range in memory only, so it does not fit a sharded array as it is.
- **Zarrista:** the source takes its arrays too. I have not tested how to wrap a store there.
- **A `COGSource`** gets an open `GeoTIFF`, which gives no public way to its store.

**A user of xarray can have the same cache today,** with no code of Lonboard: open the `Dataset` on a `CacheStore` whose second store is a temporary directory. I tested this too, and a window that was read before came from the disk. The bytes stay as the store has them, so nothing is compressed again. The docs can show it as a recipe.

### Browser disk

This is for deck.gl-raster, where the page opens the store. Its range reader has an interface for this, `ByteCache`, which holds byte ranges of a file, and its design names OPFS as a later option. There, the cache saves the download. In Lonboard it would hold the decoded arrays of the page memory a second time.

What I learned for that work:

- **OPFS is private from other sites, and not from everything else.** I tested this in Chromium and in Firefox. A page of another port cannot read a file. Another path of the same origin can, and so can a program on the computer, because the bytes are not encrypted.
- **It can disappear.** Storage is "best-effort" at first, and the browser [should clear it under storage pressure](https://storage.spec.whatwg.org/#storage-pressure). It then clears all the storage of the origin.
- **It does not end with the session.** The files were still there after I closed the browser and opened it again. A page can hold a [lock](https://w3c.github.io/web-locks/) for what it uses, and delete the files with no lock when it starts. I tested this in both browsers. Each browser that has WebGPU has Web Locks and OPFS too, by the [compatibility data of MDN](https://github.com/mdn/browser-compat-data).
- **Some pages have none.** A page with an opaque origin, such as a sandboxed frame, [gets no storage](https://storage.spec.whatwg.org/#obtain-a-storage-key).
- **It is fast enough.** 16 files of 1 MiB read back in 15 to 30 ms, when the system had them in its cache.
- **The Cache API is no shortcut:** [`put` refuses a response with status 206](https://w3c.github.io/ServiceWorker/#cache-put), which is the answer to a range request.

## What each action costs

This is with the page memory in place, and with one read for each chunk. "Run" is the shader and its colors back from the GPU: 33 ms for 16 tiles of 512 px.

| Action | GPU | Page memory | Store |
|---|---|---|---|
| A parameter changes | run | – | – |
| New `render`, same arrays | compile, run | – | – |
| New `render`, arrays that the page has | compile, upload, run | **hit** | – |
| New `render`, one new array | compile, upload, run | hit for the others | the chunks of **the new array only** |
| Pan or zoom back | nothing, or upload and run | hit | – |
| Pan or zoom to a new place | upload, run | miss | its chunks, one time each |
| A second layer of the source, same map | upload, run | **hit** | – |
| A second map of the source | upload, run | empty | all chunks in view |
| The page reloads, the kernel runs | upload, run | empty | all chunks in view |
| The source is made again | upload, run | miss | all chunks in view |
| The kernel restarts | upload, run | empty | all chunks in view |

With the Python disk of a `ZarrSource`, a second map, a reload of the page and a pan inside a large chunk decode again, and they download nothing.

The compile of a shader took 0.3 to 23 ms, and 147 ms for the first one after the browser started.

**The shader runs only on visible tiles.** This is in #1434. Before it, a change of a parameter ran the shader on each tile that deck.gl keeps, also on hidden ones. With one `float32` array, 256 MiB holds about 113 tiles of 512 px, so after a long pan a step of a slider did about 7 times the work of 16 visible tiles. Now a change empties the hidden tiles, and a hidden tile runs when it comes back, on its arrays in the page memory. One kind of hidden tile still runs: a coarser tile that the same change makes visible, in the place of a tile that waits for an array.

## How a new `render` works in the page

1. Compile the new shader. A newer `render` replaces this one, as today.
2. Take the visible tiles, and for each one that lacks an array, its coarser ancestors. Where the page memory has each array, upload the arrays and run the shader.
3. In one step, show the new colors and empty each other tile that the layer keeps. An empty tile frees its memory on the GPU.
4. deck.gl loads the empty tiles in view again. It draws a coarser tile that has the new colors, or nothing.
5. For each of those tiles, the page asks Python for the missing arrays only.

A tile that was loading during the change is not emptied. When its arrays arrive, it checks the newest shader, and it asks for another array if that shader needs one. It appears only when the rest of the map shows the same shader and the same values of the parameters, so the map is never a mix.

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
| Another variable has other chunks | 9 reads of 4 chunks | Shared reads: 4, if the tiles load together |
| A chunk is larger than 2048 px | Tiles of 512 px, and each one reads the whole chunk | Shared reads: 1, if the tiles load together |
| **The array is sharded** | **A tile is a whole shard:** 2048 px for inner chunks of 512 px, because xarray gives the shard as the preferred chunk | The later `ZarrSource` knows the shards, and its tiles follow the inner chunks |
| A chunk has many time steps | The next time step reads the same chunks again | The later `ZarrSource` keeps the bytes of the store |

**Rechunk in the kernel, and not in the page or for the GPU.** The kernel reads whole chunks and cuts tiles from them. The page then has one array for each tile, which is what the GPU draws. To cut in the page would send data that the map does not show.

A cache cannot fix the first view of a store that is made for analysis, with small chunks in space and long ones in time. Such a store needs a second copy with other chunks, which is the work of the person who makes the data ([deck.gl-raster#601](https://github.com/developmentseed/deck.gl-raster/issues/601)). Lonboard must not write one without a request.

## What can move to deck.gl-raster

Everything above works with the public API of deck.gl-raster 0.10. The design of [deck.gl-raster#516](https://github.com/developmentseed/deck.gl-raster/issues/516) has the same two steps, and Lonboard keeps them apart from the start:

| In Lonboard | In the design of #516 |
|---|---|
| Get the arrays of a tile, from the page memory or Python | `getTileData` |
| Upload the arrays, run the shader, make the textures | `makeTileResources` |
| Free them | `releaseTileResources` |
| The page memory, by the source and the name of the array | The cache on the source, instead of on the layer |

The cache of the page is a module of its own, `src/tile-cache/`. It imports no widget, no deck.gl and no raster-expr. That module is the part that moves, and it fits the cache of decoded tiles of #516. The raw bytes in OPFS belong to the range reader of deck.gl-raster, and not to this module.

Two things need a better form upstream than Lonboard can give them:

- **A way to empty one tile.** Lonboard writes to a field of `Tile2DHeader`. deck.gl v10 rewrites `Tileset2D` ([deck.gl-raster#846](https://github.com/developmentseed/deck.gl-raster/issues/846)), so a test must fail if this stops to work.
- **The arrays that a render needs.** #516 has one `getTileData` for all data of a tile. Upstream needs a way to say that a new `renderTile` reads other arrays.

## Order of the work

1. **The page names the arrays of a tile request.** This part of #1359 comes first, so that the page can ask for one array.
2. **The page memory, and the change in place.** #1359 goes on top of it.
3. **Only visible tiles run** for a change of a parameter.
4. **One read for each chunk** in Python, for the tiles that load together.
5. **The Python disk,** with `ZarrSource` and the preliminary switch.

In deck.gl-raster, on its own: raw bytes in OPFS, as a `ByteCache`.

**After step 2, #1359 can merge.** This is the time from the new value of `render` in Python until each of 16 tiles of 512 px shows it. The data is in the memory of Python, so a store on a network adds its own time to each request:

| New `render` | #1359 alone | With steps 1 to 3 |
|---|---|---|
| An array that the page never had | 0.9 s, 16 requests | 0.9 s, 16 requests |
| One array that the page had before | 0.9 s, 16 requests | **0.12 s, no request** |
| Two arrays that the page had before | 1.7 s, 16 requests | **0.15 s, no request** |

## What I would not build yet

- **A cache in the memory of Python.** That memory is for the analysis of the user.
- **A disk cache of decoded chunks in Python,** until a pan inside a large chunk is too slow in use.
- **Data that stays on disk between sessions** (choice 1).
- **Loading arrays before an expression reads them.** It costs network and memory for data that a user may not draw.
- **A coarse tile that is loaded only as a placeholder** ([deck.gl-raster#748](https://github.com/developmentseed/deck.gl-raster/issues/748)). It belongs upstream.
- **Arrays shared between maps in the page.** Each map has its own GPU device and its own copy of the code.
- **A cache of GPU arrays apart from the tiles.** The upload is too fast to need it.
- **New traits for the limits.** They would be a promise about caching. The switch of the disk cache says that it can change.

## How I measured

- **GPU times:** the WebGPU runtime of raster-expr 0.1.0-alpha.3 in headless Chromium, on an NVIDIA GTX 950, the median of 9 runs. For 8 tiles of 1024 px, an array uploads in 27 ms and a run takes 59 ms.
- **Requests:** a script that counts the calls of Python at #1359, in Chromium with a software GPU.
- **Mapped files:** chunks of 4096 px of `float32`, with the default compression of Zarr, on an NVMe disk with Linux.
- **Raw bytes on the disk:** the `CacheStore` of zarr-python 3.4.2 on a store that counts its reads, for an array that was open and for a `Dataset`. For an array with shards, I did not count the reads of the inner chunks.
- **OPFS:** files and locks in Chromium and Firefox on Linux, with the browser closed and opened again.
- **Reads of chunks:** a Zarr store that counts its reads, with zarr-python 3.4.2 and xarray 2026.12.0, on a local disk.
- **Privacy of OPFS:** a page that writes a marker, other origins that read it, and a search for the marker in the profile directory, in Chromium and Firefox on Linux.
- **Tiles of deck.gl:** the class `Tileset2D` alone, in Node.
- **Time of a new `render`:** the prototype on top of #1359, on the same GPU, the median of 6 changes.
- **JupyterLab:** the prototype on top of #1359 ran in a notebook with the DEM, and each tile asked for each array one time.

**Not run:** the widgets after a reload of the page, other front ends, such as VS Code, and Safari. The factor of 7 for hidden tiles is a calculation.
