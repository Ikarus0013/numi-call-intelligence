import { beforeEach, describe, expect, it, vi } from "vitest";
import { IDBFactory } from "fake-indexeddb";
import * as store from "./recordingStore";
import { uploadRecording, uploadRecordingWithRetry } from "./recordingUpload";

beforeEach(() => {
  (globalThis as { indexedDB: IDBFactory }).indexedDB = new IDBFactory();
  store.__resetForTests();
});

async function seedStoppedRecording(id: string) {
  await store.createRecording({
    id,
    title: "Interview",
    mime: "audio/webm",
    durationSec: 12,
    status: "recording",
    silent: false,
    attestedAt: "2026-09-07T09:29:00.000Z",
    consentCopyVersion: "v1",
  });
  await store.appendChunk(id, 0, new Blob([new Uint8Array([1, 2, 3])], { type: "audio/webm" }));
  await store.appendChunk(id, 1, new Blob([new Uint8Array([4, 5, 6])], { type: "audio/webm" }));
  await store.setStatus(id, "stopped");
}

function jsonResponse(body: unknown, status: number): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("uploadRecording (NUM-1591 resumable upload)", () => {
  it("retains the blob on a 500, and purges local storage only after a confirmed 202", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);

    // First attempt: server 500. The blob must NOT be dropped.
    const failFetcher = vi.fn(async () => jsonResponse({ detail: "boom" }, 500));
    const r1 = await uploadRecording(id, { token: "t", fetcher: failFetcher as never });
    expect(r1.ok).toBe(false);
    expect(r1.status).toBe(500);
    expect(await store.getRecording(id)).not.toBeNull();
    expect(await store.assembleBlob(id)).not.toBeNull();
    // Flipped back to a retryable state, not left stuck "uploading".
    expect((await store.getRecording(id))?.status).toBe("stopped");

    // Retry: server confirms with 202 + meeting_id. NOW the local copy is purged.
    const okFetcher = vi.fn(
      async (_path: string, _opts: { body?: BodyInit | null }) =>
        jsonResponse({ meeting_id: "meeting-123" }, 202),
    );
    const r2 = await uploadRecording(id, { token: "t", fetcher: okFetcher as never });
    expect(r2.ok).toBe(true);
    expect(r2.meetingId).toBe("meeting-123");
    expect(await store.getRecording(id)).toBeNull();
    expect(await store.assembleBlob(id)).toBeNull();

    // Both attempts actually hit the endpoint, carrying the client recording id.
    expect(failFetcher).toHaveBeenCalledTimes(1);
    expect(okFetcher).toHaveBeenCalledTimes(1);
    const form = okFetcher.mock.calls[0][1].body as FormData;
    expect(form.get("client_recording_id")).toBe(id);
    expect(form.get("attested_at")).toBe("2026-09-07T09:29:00.000Z");
  });

  it("keeps the blob on a network error", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const throwFetcher = vi.fn(async () => {
      throw new Error("offline");
    });
    const r = await uploadRecording(id, { token: "t", fetcher: throwFetcher as never });
    expect(r.ok).toBe(false);
    expect(await store.getRecording(id)).not.toBeNull();
  });

  it("does NOT purge on a 2xx that carries no meeting id", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const noIdFetcher = vi.fn(async () => jsonResponse({}, 202));
    const r = await uploadRecording(id, { token: "t", fetcher: noIdFetcher as never });
    expect(r.ok).toBe(false);
    expect(await store.getRecording(id)).not.toBeNull();
  });

  it("classifies a permanent 4xx as non-retryable and a 5xx as retryable", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const r422 = await uploadRecording(id, {
      token: "t",
      fetcher: (async () => jsonResponse({ detail: "bad" }, 422)) as never,
    });
    expect(r422.retryable).toBe(false);
    const r503 = await uploadRecording(id, {
      token: "t",
      fetcher: (async () => jsonResponse({ detail: "busy" }, 503)) as never,
    });
    expect(r503.retryable).toBe(true);
  });
});

describe("uploadRecordingWithRetry (NUM-1592 bounded backoff)", () => {
  it("retries a transient 500 and succeeds on a later attempt, purging only after 2xx", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);

    let calls = 0;
    const fetcher = vi.fn(async () => {
      calls += 1;
      return calls < 3
        ? jsonResponse({ detail: "boom" }, 500)
        : jsonResponse({ meeting_id: "m-1" }, 202);
    });
    const delays: number[] = [];
    const r = await uploadRecordingWithRetry(id, {
      token: "t",
      fetcher: fetcher as never,
      baseDelayMs: 10,
      sleep: async (ms) => {
        delays.push(ms);
      },
    });

    expect(r.ok).toBe(true);
    expect(r.meetingId).toBe("m-1");
    expect(fetcher).toHaveBeenCalledTimes(3);
    // Exponential backoff between the two failed attempts: 10ms then 20ms.
    expect(delays).toEqual([10, 20]);
    // Confirmed receipt: the local copy is gone.
    expect(await store.getRecording(id)).toBeNull();
  });

  it("stops immediately on a permanent 4xx without consuming further attempts", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const fetcher = vi.fn(async () => jsonResponse({ detail: "too big" }, 413));
    const sleep = vi.fn(async () => {});
    const r = await uploadRecordingWithRetry(id, {
      token: "t",
      fetcher: fetcher as never,
      maxAttempts: 4,
      sleep,
    });
    expect(r.ok).toBe(false);
    expect(r.status).toBe(413);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(sleep).not.toHaveBeenCalled();
    // Non-confirmed: the blob survives for a manual decision.
    expect(await store.getRecording(id)).not.toBeNull();
  });

  it("gives up after maxAttempts on a persistent transient failure, keeping the blob", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const fetcher = vi.fn(async () => jsonResponse({ detail: "still down" }, 500));
    const progress: number[] = [];
    const r = await uploadRecordingWithRetry(id, {
      token: "t",
      fetcher: fetcher as never,
      maxAttempts: 3,
      sleep: async () => {},
      onProgress: (p) => progress.push(p.attempt),
    });
    expect(r.ok).toBe(false);
    expect(fetcher).toHaveBeenCalledTimes(3);
    expect(progress).toEqual([1, 2, 3]);
    expect(await store.getRecording(id)).not.toBeNull();
  });

  it("aborts pending retries when the signal fires", async () => {
    const id = store.newRecordingId();
    await seedStoppedRecording(id);
    const controller = new AbortController();
    const fetcher = vi.fn(async () => jsonResponse({ detail: "down" }, 500));
    const r = await uploadRecordingWithRetry(id, {
      token: "t",
      fetcher: fetcher as never,
      maxAttempts: 5,
      // Abort during the first backoff wait.
      sleep: async () => {
        controller.abort();
      },
      signal: controller.signal,
    });
    expect(r.ok).toBe(false);
    // One real attempt, then the abort short-circuits before a second.
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
