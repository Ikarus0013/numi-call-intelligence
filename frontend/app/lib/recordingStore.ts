"use client";

// NUM-1591: crash-safe local persistence for the browser tab recorder.
//
// Before this, `useTabRecorder` buffered MediaRecorder chunks only in an
// in-memory array and POSTed the assembled blob exactly once, at Stop. Any
// interruption before that single upload landed (upload error, tab close,
// navigation, crash, or dismissing the silent-capture park dialog) silently
// destroyed the audio. This module gives every recording a durable home:
// each `ondataavailable` chunk is written to IndexedDB as it arrives, keyed by
// a client-generated recording id, and the local copy is only purged once the
// server confirms receipt (202 + meeting_id).
//
// Two object stores:
//   - `recordings`: one metadata row per recording (keyPath `id`).
//   - `chunks`:     the raw webm chunks (keyPath `[recordingId, seq]`), read
//                   back in `seq` order to reassemble a byte-identical blob.
//
// Everything degrades gracefully: if IndexedDB is unavailable (SSR, private
// mode, older browser) the helpers become best-effort no-ops so the recorder
// falls back to today's in-memory-only behaviour rather than breaking.

const DB_NAME = "numi-recordings";
const DB_VERSION = 1;
const RECORDINGS = "recordings";
const CHUNKS = "chunks";

export type RecordingStatus =
  | "recording" // capture in progress (or interrupted mid-capture)
  | "stopped" // capture finished, not yet confirmed by the server
  | "uploading" // an upload attempt is in flight
  | "uploaded"; // confirmed server receipt — safe to purge

export interface RecordingMeta {
  id: string;
  title: string;
  mime: string;
  createdAt: number; // epoch ms
  updatedAt: number; // epoch ms
  durationSec: number;
  size: number; // bytes accumulated across chunks
  chunkCount: number;
  status: RecordingStatus;
  /** NUM-1157: parked because the captured surface was silent. */
  silent: boolean;
  /** NUM-1451: operator attestation carried onto the eventual upload. */
  attestedAt: string | null;
  consentCopyVersion: string | null;
}

interface ChunkRow {
  recordingId: string;
  seq: number;
  blob: Blob;
}

function getIdb(): IDBFactory | null {
  try {
    if (typeof globalThis !== "undefined" && globalThis.indexedDB) {
      return globalThis.indexedDB;
    }
  } catch {
    // Accessing indexedDB can throw in sandboxed iframes; treat as unavailable.
  }
  return null;
}

export function isPersistenceAvailable(): boolean {
  return getIdb() !== null;
}

let dbPromise: Promise<IDBDatabase> | null = null;

/**
 * NUM-1592: create whatever part of the schema is missing. Written to be
 * idempotent and partial-safe rather than assuming a clean version-0 database,
 * because a connection can legitimately land on an existing `numi-recordings`
 * whose stores were never created (an upgrade that aborted or was interrupted
 * mid-flight leaves exactly that: a database at version N with no stores).
 * Must be called from inside a `versionchange` transaction.
 */
function applySchema(db: IDBDatabase, tx: IDBTransaction | null): void {
  if (!db.objectStoreNames.contains(RECORDINGS)) {
    db.createObjectStore(RECORDINGS, { keyPath: "id" });
  }
  if (!db.objectStoreNames.contains(CHUNKS)) {
    const chunks = db.createObjectStore(CHUNKS, {
      keyPath: ["recordingId", "seq"],
    });
    chunks.createIndex("by_recording", "recordingId", { unique: false });
  } else if (tx) {
    // Store exists but the index may not (same partial-upgrade class).
    const chunks = tx.objectStore(CHUNKS);
    if (!chunks.indexNames.contains("by_recording")) {
      chunks.createIndex("by_recording", "recordingId", { unique: false });
    }
  }
}

function schemaIsComplete(db: IDBDatabase): boolean {
  if (
    !db.objectStoreNames.contains(RECORDINGS) ||
    !db.objectStoreNames.contains(CHUNKS)
  ) {
    return false;
  }
  // The stores can exist while `by_recording` does not, and `assembleBlob` /
  // `deleteRecording` both go through that index. Reading `indexNames` needs a
  // live transaction, so take a throwaway readonly one.
  try {
    const tx = db.transaction(CHUNKS, "readonly");
    const has = tx.objectStore(CHUNKS).indexNames.contains("by_recording");
    tx.abort();
    return has;
  } catch {
    return false;
  }
}

/**
 * How long to wait on a `blocked` open before giving up. An upgrade is blocked
 * while another tab holds an older connection; that tab gets `versionchange`
 * (below) and closes, so this normally clears in milliseconds. Bounded so a
 * wedged tab can never leave callers awaiting a promise that never settles —
 * the old code had no `onblocked` handler at all, so a block hung forever and
 * the recovery prompt silently never rendered.
 */
const BLOCKED_TIMEOUT_MS = 4000;

function rawOpen(
  idb: IDBFactory,
  version: number | undefined,
): Promise<IDBDatabase> {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const req =
      version === undefined ? idb.open(DB_NAME) : idb.open(DB_NAME, version);
    let blockedTimer: ReturnType<typeof setTimeout> | null = null;
    const clearBlocked = () => {
      if (blockedTimer) {
        clearTimeout(blockedTimer);
        blockedTimer = null;
      }
    };
    req.onupgradeneeded = () => applySchema(req.result, req.transaction);
    req.onblocked = () => {
      clearBlocked();
      blockedTimer = setTimeout(() => {
        reject(
          new Error(
            "IndexedDB upgrade blocked by another tab. Close other Numi tabs and reload.",
          ),
        );
      }, BLOCKED_TIMEOUT_MS);
    };
    req.onsuccess = () => {
      clearBlocked();
      const db = req.result;
      // Never block another tab's upgrade: drop this connection on request and
      // forget the cache so the next call reopens.
      db.onversionchange = () => {
        db.close();
        dbPromise = null;
      };
      db.onclose = () => {
        dbPromise = null;
      };
      resolve(db);
    };
    req.onerror = () => {
      clearBlocked();
      reject(req.error ?? new Error("open failed"));
    };
  });
}

/**
 * Open the store, repairing the schema if the existing database is missing it.
 *
 * NUM-1592 (Ron's failed QA, 2026-09-07): the previous implementation opened at
 * a hardcoded `DB_VERSION = 1` and created stores only in `onupgradeneeded`. If
 * the origin already had a `numi-recordings` at version 1 *without* the stores,
 * no upgrade fired, every `db.transaction([...])` threw `NotFoundError`, and the
 * feature was permanently dead for that profile: chunk persistence failed on the
 * first timeslice ("Couldn't save the latest part of this recording…") and
 * `listUnfinished()` rejected, so the recovery prompt never appeared. Both of
 * those are exactly the symptoms reported. We now open version-less, check the
 * schema, and bump-to-repair (then recreate as a last resort) instead of
 * assuming version 1 implies the right shape.
 */
async function openDbUnchecked(): Promise<IDBDatabase> {
  const idb = getIdb();
  if (!idb) throw new Error("IndexedDB unavailable");

  // Version-less: opens the existing database at its current version, or
  // creates it at version 1 (firing `onupgradeneeded`, so a fresh profile still
  // gets the full schema on the first call).
  let db = await rawOpen(idb, undefined);
  if (schemaIsComplete(db)) return db;

  // Existing database, missing stores. Force a versionchange to add them.
  const next = db.version + 1;
  db.close();
  db = await rawOpen(idb, next);
  if (schemaIsComplete(db)) return db;

  // Still wrong: the database is unusable. It holds no recoverable recordings
  // (without the stores nothing was ever written), so dropping it is safe.
  db.close();
  await new Promise<void>((resolve) => {
    const del = idb.deleteDatabase(DB_NAME);
    del.onsuccess = () => resolve();
    del.onerror = () => resolve();
    del.onblocked = () => resolve();
  });
  db = await rawOpen(idb, DB_VERSION);
  if (!schemaIsComplete(db)) {
    db.close();
    throw new Error("IndexedDB schema could not be created");
  }
  return db;
}

function openDb(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise;
  const p = openDbUnchecked();
  dbPromise = p;
  // If the open ultimately fails, don't cache the rejected promise forever.
  p.catch(() => {
    if (dbPromise === p) dbPromise = null;
  });
  return p;
}

function txDone(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error("tx failed"));
    tx.onabort = () => reject(tx.error ?? new Error("tx aborted"));
  });
}

function reqDone<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("request failed"));
  });
}

/** A URL-safe, collision-resistant client id for one recording. */
export function newRecordingId(): string {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) {
      return crypto.randomUUID();
    }
  } catch {
    // fall through to the manual generator
  }
  // Best-effort fallback: index-free entropy is not required, uniqueness is.
  return `rec-${Date.now().toString(36)}-${Math.abs(
    Math.floor((1 + (typeof performance !== "undefined" ? performance.now() : 0)) * 1e6),
  ).toString(36)}`;
}

export async function createRecording(
  meta: Omit<RecordingMeta, "createdAt" | "updatedAt" | "size" | "chunkCount"> &
    Partial<Pick<RecordingMeta, "createdAt" | "updatedAt" | "size" | "chunkCount">>,
  now: number = Date.now(),
): Promise<void> {
  const db = await openDb();
  const row: RecordingMeta = {
    size: 0,
    chunkCount: 0,
    createdAt: now,
    updatedAt: now,
    ...meta,
  };
  const tx = db.transaction(RECORDINGS, "readwrite");
  tx.objectStore(RECORDINGS).put(row);
  await txDone(tx);
}

/**
 * Durably persist one chunk AND advance the recording's running aggregate
 * (size, chunkCount, updatedAt) in a single atomic transaction, so a crash can
 * never leave a chunk on disk that the metadata row doesn't know about.
 */
export async function appendChunk(
  recordingId: string,
  seq: number,
  blob: Blob,
  now: number = Date.now(),
): Promise<void> {
  const db = await openDb();
  const tx = db.transaction([CHUNKS, RECORDINGS], "readwrite");
  const chunkRow: ChunkRow = { recordingId, seq, blob };
  tx.objectStore(CHUNKS).put(chunkRow);
  const recStore = tx.objectStore(RECORDINGS);
  const existing = (await reqDone(recStore.get(recordingId))) as
    | RecordingMeta
    | undefined;
  if (existing) {
    existing.size += blob.size;
    existing.chunkCount += 1;
    existing.updatedAt = now;
    recStore.put(existing);
  } else {
    // NUM-1592: no metadata row — `createRecording` lost a race or failed. Write
    // a minimal one rather than leaving orphan chunks that `listUnfinished()`
    // can never surface (chunks nobody can find are the same as lost audio).
    const rescued: RecordingMeta = {
      id: recordingId,
      title: "",
      mime: blob.type || "audio/webm",
      createdAt: now,
      updatedAt: now,
      durationSec: 0,
      size: blob.size,
      chunkCount: 1,
      status: "recording",
      silent: false,
      attestedAt: null,
      consentCopyVersion: null,
    };
    recStore.put(rescued);
  }
  await txDone(tx);
}

export async function patchRecording(
  id: string,
  patch: Partial<Omit<RecordingMeta, "id">>,
  now: number = Date.now(),
): Promise<void> {
  const db = await openDb();
  const tx = db.transaction(RECORDINGS, "readwrite");
  const store = tx.objectStore(RECORDINGS);
  const existing = (await reqDone(store.get(id))) as RecordingMeta | undefined;
  if (existing) {
    store.put({ ...existing, ...patch, updatedAt: now });
  }
  await txDone(tx);
}

export async function setStatus(
  id: string,
  status: RecordingStatus,
): Promise<void> {
  await patchRecording(id, { status });
}

export async function getRecording(id: string): Promise<RecordingMeta | null> {
  const db = await openDb();
  const tx = db.transaction(RECORDINGS, "readonly");
  const row = (await reqDone(tx.objectStore(RECORDINGS).get(id))) as
    | RecordingMeta
    | undefined;
  return row ?? null;
}

/**
 * Every recording that has not been confirmed as received by the server, newest
 * first. This is the set the recovery prompt offers back to the user; it
 * includes interrupted ("recording"), finished-but-unsent ("stopped"), and
 * mid-flight ("uploading") rows — anything that is not yet "uploaded".
 */
export async function listUnfinished(): Promise<RecordingMeta[]> {
  if (!isPersistenceAvailable()) return [];
  const db = await openDb();
  const tx = db.transaction(RECORDINGS, "readonly");
  const rows = (await reqDone(
    tx.objectStore(RECORDINGS).getAll(),
  )) as RecordingMeta[];
  return rows
    .filter((r) => r.status !== "uploaded")
    .sort((a, b) => b.createdAt - a.createdAt);
}

/** Reassemble the persisted chunks (in seq order) into a single blob. */
export async function assembleBlob(id: string): Promise<Blob | null> {
  const db = await openDb();
  const tx = db.transaction([CHUNKS, RECORDINGS], "readonly");
  const meta = (await reqDone(tx.objectStore(RECORDINGS).get(id))) as
    | RecordingMeta
    | undefined;
  const index = tx.objectStore(CHUNKS).index("by_recording");
  const rows = (await reqDone(index.getAll(id))) as ChunkRow[];
  if (rows.length === 0) return null;
  rows.sort((a, b) => a.seq - b.seq);
  const type = meta?.mime || "audio/webm";
  return new Blob(
    rows.map((r) => r.blob),
    { type },
  );
}

/** Purge a recording and all of its chunks. Irreversible. */
export async function deleteRecording(id: string): Promise<void> {
  const db = await openDb();
  const tx = db.transaction([CHUNKS, RECORDINGS], "readwrite");
  tx.objectStore(RECORDINGS).delete(id);
  const index = tx.objectStore(CHUNKS).index("by_recording");
  const keysReq = index.getAllKeys(id);
  const keys = (await reqDone(keysReq)) as IDBValidKey[];
  const chunkStore = tx.objectStore(CHUNKS);
  for (const key of keys) chunkStore.delete(key);
  await txDone(tx);
}

/** Test-only: forget the cached connection so a fresh factory is reopened. */
export function __resetForTests(): void {
  dbPromise = null;
}
