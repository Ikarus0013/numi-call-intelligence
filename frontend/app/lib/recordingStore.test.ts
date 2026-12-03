import { beforeEach, describe, expect, it } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import * as store from "./recordingStore";

// A fresh database per test so nothing leaks between cases.
beforeEach(() => {
  (globalThis as { indexedDB: IDBFactory }).indexedDB = new IDBFactory();
  store.__resetForTests();
});

function seed(id: string) {
  return store.createRecording({
    id,
    title: "Interview",
    mime: "audio/webm",
    durationSec: 0,
    status: "recording",
    silent: false,
    attestedAt: null,
    consentCopyVersion: null,
  });
}

describe("recordingStore (NUM-1591 crash-safe persistence)", () => {
  it("recovers checkpointed chunks and reassembles a byte-identical blob after an interrupted upload", async () => {
    const id = store.newRecordingId();
    await seed(id);

    // Three chunks arrive over the recording, exactly as ondataavailable fires.
    const parts = [
      new Uint8Array([1, 2, 3]),
      new Uint8Array([4, 5, 6, 7]),
      new Uint8Array([8, 9]),
    ];
    for (let i = 0; i < parts.length; i++) {
      await store.appendChunk(id, i, new Blob([parts[i]], { type: "audio/webm" }));
    }

    // Simulate a tab reload BEFORE any upload: drop the cached connection and
    // reopen the same on-disk database.
    store.__resetForTests();

    // The recovery prompt would find exactly this recording.
    const unfinished = await store.listUnfinished();
    expect(unfinished.map((r) => r.id)).toContain(id);

    // The reassembled blob is byte-identical to the concatenated chunks.
    const assembled = await store.assembleBlob(id);
    expect(assembled).not.toBeNull();
    const got = new Uint8Array(await assembled!.arrayBuffer());
    expect(Array.from(got)).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9]);

    // Aggregate metadata was updated atomically alongside each chunk.
    const meta = await store.getRecording(id);
    expect(meta?.size).toBe(9);
    expect(meta?.chunkCount).toBe(3);
  });

  it("reassembles chunks in seq order regardless of write order", async () => {
    const id = store.newRecordingId();
    await seed(id);
    await store.appendChunk(id, 2, new Blob([new Uint8Array([30])]));
    await store.appendChunk(id, 0, new Blob([new Uint8Array([10])]));
    await store.appendChunk(id, 1, new Blob([new Uint8Array([20])]));

    const assembled = await store.assembleBlob(id);
    const got = new Uint8Array(await assembled!.arrayBuffer());
    expect(Array.from(got)).toEqual([10, 20, 30]);
  });

  it("deleteRecording purges the metadata row and every chunk", async () => {
    const id = store.newRecordingId();
    await seed(id);
    await store.appendChunk(id, 0, new Blob([new Uint8Array([1])]));
    await store.appendChunk(id, 1, new Blob([new Uint8Array([2])]));

    await store.deleteRecording(id);

    expect(await store.getRecording(id)).toBeNull();
    expect(await store.assembleBlob(id)).toBeNull();
    expect(await store.listUnfinished()).toHaveLength(0);
  });

  it("listUnfinished excludes recordings confirmed as uploaded", async () => {
    const a = store.newRecordingId();
    const b = store.newRecordingId();
    await seed(a);
    await seed(b);
    await store.setStatus(a, "uploaded");

    const ids = (await store.listUnfinished()).map((r) => r.id);
    expect(ids).toContain(b);
    expect(ids).not.toContain(a);
  });
});

// NUM-1592 (Ron's failed QA, 2026-09-07): the store opened at a hardcoded
// version 1 and created its stores only in `onupgradeneeded`. A profile that
// already had a `numi-recordings` database at that version WITHOUT the stores
// therefore never upgraded, and every transaction threw NotFoundError forever:
// chunk persistence failed on the first timeslice and the recovery scan
// rejected, so the prompt never rendered. Opening version-less and repairing
// the schema fixes the whole class, so each broken shape is pinned here.
describe("recordingStore schema repair", () => {
  /** Pre-create `numi-recordings` in a deliberately broken shape. */
  function preCreate(
    version: number,
    build: (db: IDBDatabase) => void,
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      const req = globalThis.indexedDB.open("numi-recordings", version);
      req.onupgradeneeded = () => build(req.result);
      req.onsuccess = () => {
        req.result.close();
        resolve();
      };
      req.onerror = () => reject(req.error);
    });
  }

  /** A full write/read/delete round-trip proves the repaired schema works. */
  async function expectRoundTrip() {
    const id = store.newRecordingId();
    await seed(id);
    await store.appendChunk(id, 0, new Blob([new Uint8Array([1, 2])]));
    await store.appendChunk(id, 1, new Blob([new Uint8Array([3])]));

    expect((await store.listUnfinished()).map((r) => r.id)).toContain(id);
    const assembled = await store.assembleBlob(id);
    const got = new Uint8Array(await assembled!.arrayBuffer());
    expect(Array.from(got)).toEqual([1, 2, 3]);

    await store.deleteRecording(id);
    expect(await store.listUnfinished()).toHaveLength(0);
  }

  it("repairs a database that exists at version 1 with no object stores", async () => {
    await preCreate(1, () => {});
    store.__resetForTests();
    await expectRoundTrip();
  });

  it("repairs a database missing only the chunks store", async () => {
    await preCreate(3, (db) => {
      db.createObjectStore("recordings", { keyPath: "id" });
    });
    store.__resetForTests();
    await expectRoundTrip();
  });

  it("repairs a chunks store that is missing the by_recording index", async () => {
    await preCreate(2, (db) => {
      db.createObjectStore("recordings", { keyPath: "id" });
      db.createObjectStore("chunks", { keyPath: ["recordingId", "seq"] });
    });
    store.__resetForTests();
    await expectRoundTrip();
  });

  it("rescues chunks whose metadata row was never created", async () => {
    // `createRecording` failing used to leave orphan chunks that
    // `listUnfinished()` could never surface, i.e. audio on disk that no
    // recovery path could reach.
    const id = store.newRecordingId();
    await store.appendChunk(id, 0, new Blob([new Uint8Array([7, 8])]));

    const rows = await store.listUnfinished();
    expect(rows.map((r) => r.id)).toContain(id);
    expect(rows.find((r) => r.id === id)?.size).toBe(2);
    const assembled = await store.assembleBlob(id);
    expect(new Uint8Array(await assembled!.arrayBuffer())).toEqual(
      new Uint8Array([7, 8]),
    );
  });
});
