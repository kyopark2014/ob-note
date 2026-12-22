/** Persist in-progress meeting PCM so a disconnect/refresh can still convert it. */

const DB_NAME = "ob-note-meeting-audio";
const STORE = "segments";
const DB_VERSION = 1;

export type SavedMeetingAudio = {
  userId: string;
  segment: Uint8Array;
  all: Uint8Array;
  sessionOffset: number;
  pendingBatchOffset: number;
  needsBatch: boolean;
  updatedAt: number;
};

type StoredMeetingAudio = {
  userId: string;
  segment: ArrayBuffer;
  all: ArrayBuffer;
  sessionOffset: number;
  pendingBatchOffset: number;
  needsBatch: boolean;
  updatedAt: number;
};

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "userId" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("indexedDB open failed"));
  });
}

function toStoredBytes(bytes: Uint8Array): ArrayBuffer {
  return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
}

export async function saveMeetingAudio(record: SavedMeetingAudio): Promise<void> {
  if (!record.userId) return;
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error || new Error("indexedDB write failed"));
      tx.objectStore(STORE).put({
        userId: record.userId,
        segment: toStoredBytes(record.segment),
        all: toStoredBytes(record.all),
        sessionOffset: record.sessionOffset,
        pendingBatchOffset: record.pendingBatchOffset,
        needsBatch: record.needsBatch,
        updatedAt: record.updatedAt,
      } satisfies StoredMeetingAudio);
    });
  } finally {
    db.close();
  }
}

export async function loadMeetingAudio(userId: string): Promise<SavedMeetingAudio | null> {
  if (!userId) return null;
  const db = await openDb();
  try {
    const stored = await new Promise<StoredMeetingAudio | undefined>((resolve, reject) => {
      const tx = db.transaction(STORE, "readonly");
      const req = tx.objectStore(STORE).get(userId);
      req.onsuccess = () => resolve(req.result as StoredMeetingAudio | undefined);
      req.onerror = () => reject(req.error || new Error("indexedDB read failed"));
    });
    if (!stored) return null;
    return {
      userId: stored.userId,
      segment: new Uint8Array(stored.segment || new ArrayBuffer(0)),
      all: new Uint8Array(stored.all || new ArrayBuffer(0)),
      sessionOffset: Number(stored.sessionOffset) || 0,
      pendingBatchOffset: Number(stored.pendingBatchOffset) || 0,
      needsBatch: stored.needsBatch === true,
      updatedAt: Number(stored.updatedAt) || 0,
    };
  } finally {
    db.close();
  }
}

export async function clearMeetingAudio(userId: string): Promise<void> {
  if (!userId) return;
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error || new Error("indexedDB delete failed"));
      tx.objectStore(STORE).delete(userId);
    });
  } finally {
    db.close();
  }
}
