import { useCallback, useEffect, useRef, useState } from "react";
import { concatPcm, encodeWav, floatTo16BitPcm, recordedSeconds } from "./audio";
import {
  clearMeetingAudio,
  loadMeetingAudio,
  saveMeetingAudio,
} from "./audioStore";
import {
  BATCH_POLL_INTERVAL_MS,
  BATCH_POLL_MAX_ATTEMPTS,
  BATCH_POLL_MAX_MS,
  BATCH_STORAGE_KEY_LEGACY,
  DEFAULT_MEETING_TITLE,
  MEETING_LOG_CONFIG,
  SPEAKERS,
  STORAGE_KEY_LEGACY,
  meetingAppliedJobsStorageKey,
  meetingBatchStorageKey,
  meetingClearedAtStorageKey,
  meetingEntriesStorageKey,
  meetingPendingJobStorageKey,
  meetingSessionStorageKey,
  type SpeakerId,
} from "./config";
import { decodeEventStream, encodeAudioEvent } from "./eventstream";
import { entriesToCopyText, meetingFileBaseName } from "./format";
import type {
  BatchEntry,
  InterimState,
  MeetingEntry,
  MeetingSessionState,
  MeetingView,
  PendingBatchJob,
  RecoverableBatchJob,
  RecoverJobDetail,
} from "./types";

type SpeakerGroup = { speaker: string; text: string; start: number };

function loadJson<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    const parsed = raw ? JSON.parse(raw) : fallback;
    return Array.isArray(parsed) || typeof parsed === "object" ? (parsed as T) : fallback;
  } catch {
    return fallback;
  }
}

function isNetworkFailure(err: unknown): boolean {
  if (typeof navigator !== "undefined" && navigator.onLine === false) return true;
  const raw = String(err instanceof Error ? err.message : err || "");
  return (
    raw === "Failed to fetch" ||
    /network|offline|Load failed|Failed to fetch|NetworkError/i.test(raw)
  );
}

function waitMs(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function waitForNetwork(): Promise<void> {
  if (typeof navigator === "undefined" || navigator.onLine) {
    await waitMs(1500);
    return;
  }
  await new Promise<void>((resolve) => {
    const done = () => {
      window.removeEventListener("online", done);
      window.clearTimeout(timer);
      resolve();
    };
    const timer = window.setTimeout(done, 5000);
    window.addEventListener("online", done);
  });
}

function joinTokens(tokens: Array<{ type?: string; content?: string }>): string {
  let text = "";
  for (const token of tokens) {
    const content = String(token.content || "");
    if (!content) continue;
    if (token.type === "punctuation") text += content;
    else text += (text && !/\s$/.test(text) ? " " : "") + content;
  }
  return text.replace(/\s+/g, " ").trim();
}

export function useMeetingLog(userId: string | null) {
  const [entries, setEntries] = useState<MeetingEntry[]>([]);
  const [batchEntries, setBatchEntries] = useState<BatchEntry[]>([]);
  const [view, setView] = useState<MeetingView>("live");
  const [status, setStatus] = useState("마이크를 눌러 기록을 시작하세요.");
  const [listening, setListening] = useState(false);
  const [paused, setPaused] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [hasRecordedAudio, setHasRecordedAudio] = useState(false);
  const [hasDownloadableAudio, setHasDownloadableAudio] = useState(false);
  const [resumeChoiceOpen, setResumeChoiceOpen] = useState(false);
  const [convertRequested, setConvertRequested] = useState(false);
  const [autoSpeaker, setAutoSpeaker] = useState(true);
  const [pinnedSpeaker, setPinnedSpeaker] = useState<SpeakerId>("A");
  const [interim, setInterim] = useState<InterimState>(null);
  const [canSaveVault, setCanSaveVault] = useState(false);
  const [savingVault, setSavingVault] = useState(false);
  const [recordedAt, setRecordedAt] = useState<Date>(() => new Date());
  const [title, setTitle] = useState(DEFAULT_MEETING_TITLE);
  /** Only persist after this user's storage has been loaded (avoids cross-user overwrite). */
  const [hydratedUserId, setHydratedUserId] = useState<string | null>(null);
  const [pendingJob, setPendingJob] = useState<PendingBatchJob | null>(null);
  const [appliedJobNames, setAppliedJobNames] = useState<string[]>([]);
  const [recoverJobs, setRecoverJobs] = useState<RecoverableBatchJob[]>([]);
  const [recoverOpen, setRecoverOpen] = useState(false);
  const [recoverBusy, setRecoverBusy] = useState(false);
  const [recoverDetails, setRecoverDetails] = useState<Record<string, RecoverJobDetail>>({});
  const [selectedRecoverJobs, setSelectedRecoverJobs] = useState<string[]>([]);
  const [sentRecoverJobs, setSentRecoverJobs] = useState<string[]>([]);
  const recoverDetailCacheRef = useRef(new Map<string, Promise<RecoverJobDetail>>());

  const wantListenRef = useRef(false);
  const listeningRef = useRef(false);
  const pausedRef = useRef(false);
  const convertRequestedRef = useRef(false);
  const convertRequestedAtRef = useRef(0);
  const hasPreviousRecordingRef = useRef(false);
  const titleRef = useRef(title);
  const autoSpeakerRef = useRef(autoSpeaker);
  const pinnedSpeakerRef = useRef(pinnedSpeaker);
  const viewRef = useRef(view);
  const entriesRef = useRef(entries);
  const batchEntriesRef = useRef(batchEntries);
  const recordedAtRef = useRef(recordedAt);
  const pcmChunksRef = useRef<Uint8Array[]>([]);
  /** Accumulates audio across the whole meeting (all segments) so it can be downloaded after recording stops. */
  const allPcmChunksRef = useRef<Uint8Array[]>([]);
  /** Seconds from meeting start to the current recording segment (wall-clock). */
  const sessionOffsetRef = useRef(0);
  /** Offset captured when the current segment's batch job is queued. */
  const pendingBatchOffsetRef = useRef(0);
  const seenFinalIdsRef = useRef(new Set<string>());
  const interimGroupsRef = useRef<SpeakerGroup[]>([]);
  const socketRef = useRef<WebSocket | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const processorRef = useRef<ScriptProcessorNode | null>(null);
  const batchBusyRef = useRef(false);
  const pendingJobRef = useRef<PendingBatchJob | null>(null);
  const appliedJobNamesRef = useRef<string[]>([]);
  const syncBusyRef = useRef(false);
  const clearedAtRef = useRef(0);
  const syncServerJobsRef = useRef<() => Promise<void>>(async () => {});
  const reconnectStreamRef = useRef<() => Promise<void>>(async () => {});
  const persistMeetingAudioRef = useRef<(needsBatch: boolean) => Promise<void>>(
    async () => {},
  );
  const reconnectBusyRef = useRef(false);
  const reconnectTimerRef = useRef<number | null>(null);
  const persistTimerRef = useRef<number | null>(null);
  const persistNeedsBatchRef = useRef(false);
  const intentionalSocketCloseRef = useRef(false);
  const hydratedUserIdRef = useRef<string | null>(null);
  const wakeLockRef = useRef<WakeLockSentinel | null>(null);

  autoSpeakerRef.current = autoSpeaker;
  pinnedSpeakerRef.current = pinnedSpeaker;
  viewRef.current = view;
  entriesRef.current = entries;
  batchEntriesRef.current = batchEntries;
  recordedAtRef.current = recordedAt;
  listeningRef.current = listening;
  pausedRef.current = paused;
  convertRequestedRef.current = convertRequested;
  batchBusyRef.current = batchBusy;
  pendingJobRef.current = pendingJob;
  appliedJobNamesRef.current = appliedJobNames;
  titleRef.current = title;
  hasPreviousRecordingRef.current =
    paused ||
    hasRecordedAudio ||
    hasDownloadableAudio ||
    entries.length > 0 ||
    batchEntries.length > 0;

  // Load / clear meeting state when the signed-in user changes.
  useEffect(() => {
    // Drop pre-scoping global keys so a shared browser profile cannot resurface another user's log.
    try {
      localStorage.removeItem(STORAGE_KEY_LEGACY);
      localStorage.removeItem(BATCH_STORAGE_KEY_LEGACY);
    } catch {
      /* ignore */
    }

    wantListenRef.current = false;
    reconnectBusyRef.current = false;
    if (reconnectTimerRef.current != null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (persistTimerRef.current != null) {
      window.clearTimeout(persistTimerRef.current);
      persistTimerRef.current = null;
    }
    setListening(false);
    setPaused(false);
    setResumeChoiceOpen(false);
    setConvertRequested(false);
    convertRequestedAtRef.current = 0;
    interimGroupsRef.current = [];
    setInterim(null);
    // Tear down any in-flight capture without auto-batch for the previous user.
    try {
      wakeLockRef.current?.release();
    } catch {
      /* ignore */
    }
    wakeLockRef.current = null;
    try {
      processorRef.current?.disconnect();
    } catch {
      /* ignore */
    }
    processorRef.current = null;
    try {
      mediaStreamRef.current?.getTracks().forEach((t) => t.stop());
    } catch {
      /* ignore */
    }
    mediaStreamRef.current = null;
    try {
      void audioCtxRef.current?.close();
    } catch {
      /* ignore */
    }
    audioCtxRef.current = null;
    try {
      socketRef.current?.close();
    } catch {
      /* ignore */
    }
    socketRef.current = null;

    hydratedUserIdRef.current = null;
    setHydratedUserId(null);
    recoverDetailCacheRef.current = new Map();
    setRecoverDetails({});
    setSelectedRecoverJobs([]);
    setSentRecoverJobs([]);

    if (!userId) {
      setEntries([]);
      setBatchEntries([]);
      setView("live");
      setStatus("마이크를 눌러 기록을 시작하세요.");
      setBatchBusy(false);
      setHasRecordedAudio(false);
      setPaused(false);
      setResumeChoiceOpen(false);
      setConvertRequested(false);
      setAutoSpeaker(true);
      setPinnedSpeaker("A");
      setCanSaveVault(false);
      setSavingVault(false);
      setPendingJob(null);
      setAppliedJobNames([]);
      clearedAtRef.current = 0;
      setRecoverJobs([]);
      setRecoverOpen(false);
      setRecoverBusy(false);
      const now = new Date();
      setRecordedAt(now);
      recordedAtRef.current = now;
      setTitle(DEFAULT_MEETING_TITLE);
      seenFinalIdsRef.current.clear();
      pcmChunksRef.current = [];
      allPcmChunksRef.current = [];
      setHasDownloadableAudio(false);
      sessionOffsetRef.current = 0;
      pendingBatchOffsetRef.current = 0;
      return;
    }

    const nextEntries = loadJson<MeetingEntry[]>(meetingEntriesStorageKey(userId), []);
    const nextBatch = loadJson<BatchEntry[]>(meetingBatchStorageKey(userId), []);
    const nextPending = loadJson<PendingBatchJob | null>(
      meetingPendingJobStorageKey(userId),
      null,
    );
    const nextApplied = loadJson<string[]>(meetingAppliedJobsStorageKey(userId), []);
    const nextSession = loadJson<MeetingSessionState | null>(
      meetingSessionStorageKey(userId),
      null,
    );
    let nextClearedAt = 0;
    try {
      nextClearedAt = Number(localStorage.getItem(meetingClearedAtStorageKey(userId)) || 0);
    } catch {
      nextClearedAt = 0;
    }
    clearedAtRef.current = Number.isFinite(nextClearedAt) ? nextClearedAt : 0;
    setEntries(Array.isArray(nextEntries) ? nextEntries : []);
    setBatchEntries(Array.isArray(nextBatch) ? nextBatch : []);
    setPendingJob(
      nextPending && typeof nextPending.jobName === "string" ? nextPending : null,
    );
    setAppliedJobNames(
      Array.isArray(nextApplied)
        ? nextApplied.filter((name) => typeof name === "string" && name)
        : [],
    );
    const restoredConvert =
      nextSession?.convertRequested === true || Boolean(nextPending?.jobName);
    const restoredPaused = nextSession?.paused === true && !restoredConvert;
    setConvertRequested(restoredConvert);
    convertRequestedRef.current = restoredConvert;
    convertRequestedAtRef.current = Number(nextSession?.convertRequestedAt) || 0;
    setPaused(restoredPaused);
    pausedRef.current = restoredPaused;
    setResumeChoiceOpen(false);
    setView(Array.isArray(nextBatch) && nextBatch.length > 0 ? "batch" : "live");
    setStatus(
      nextPending?.jobName || restoredConvert
        ? "이전에 진행 중이던 변환 결과를 서버에서 가져오는 중…"
        : restoredPaused
          ? "녹음이 일시 정지되어 있습니다. 이어서 녹음하거나 변환하기를 누르세요."
          : "마이크를 눌러 기록을 시작하세요.",
    );
    setBatchBusy(false);
    setHasRecordedAudio(false);
    setAutoSpeaker(true);
    setPinnedSpeaker("A");
    setCanSaveVault(
      (Array.isArray(nextBatch) && nextBatch.length > 0) ||
        (Array.isArray(nextEntries) && nextEntries.length > 0),
    );
    setSavingVault(false);
    setRecoverJobs([]);
    setRecoverOpen(false);
    setRecoverBusy(false);
    const restoredAtMs = Number(nextSession?.recordedAt);
    const restoredAt = Number.isFinite(restoredAtMs) && restoredAtMs > 0
      ? new Date(restoredAtMs)
      : new Date();
    setRecordedAt(restoredAt);
    recordedAtRef.current = restoredAt;
    setTitle(
      typeof nextSession?.title === "string" && nextSession.title.trim()
        ? nextSession.title
        : DEFAULT_MEETING_TITLE,
    );
    seenFinalIdsRef.current.clear();
    pcmChunksRef.current = [];
    allPcmChunksRef.current = [];
    setHasDownloadableAudio(false);
    sessionOffsetRef.current = Number(nextSession?.sessionOffset) || 0;
    pendingBatchOffsetRef.current = Number(nextSession?.pendingBatchOffset) || 0;
    let cancelled = false;
    void loadMeetingAudio(userId)
      .then((saved) => {
        if (cancelled || !saved) return;
        if (saved.segment.byteLength) {
          pcmChunksRef.current = [saved.segment];
          setHasRecordedAudio(recordedSeconds(pcmChunksRef.current) >= 1);
        }
        if (saved.all.byteLength) {
          allPcmChunksRef.current = [saved.all];
          setHasDownloadableAudio(recordedSeconds(allPcmChunksRef.current) >= 1);
        }
        sessionOffsetRef.current = saved.sessionOffset;
        pendingBatchOffsetRef.current = saved.pendingBatchOffset;
        if (saved.needsBatch) {
          convertRequestedRef.current = true;
          setConvertRequested(true);
          setPaused(false);
        } else if (recordedSeconds(pcmChunksRef.current) >= 1) {
          setPaused(true);
          pausedRef.current = true;
        }
        if (recordedSeconds(pcmChunksRef.current) >= 1) {
          setStatus(
            saved.needsBatch || convertRequestedRef.current
              ? "저장된 녹음을 확인했습니다. 서버 변환 결과를 가져오는 중…"
              : "녹음이 일시 정지되어 있습니다. 이어서 녹음하거나 변환하기를 누르세요.",
          );
        }
      })
      .catch((err) => {
        console.error(err);
      })
      .finally(() => {
        if (!cancelled) {
          hydratedUserIdRef.current = userId;
          setHydratedUserId(userId);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [userId]);

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    localStorage.setItem(meetingEntriesStorageKey(userId), JSON.stringify(entries));
  }, [entries, userId, hydratedUserId]);

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    localStorage.setItem(meetingBatchStorageKey(userId), JSON.stringify(batchEntries));
  }, [batchEntries, userId, hydratedUserId]);

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    const key = meetingPendingJobStorageKey(userId);
    if (pendingJob?.jobName) {
      localStorage.setItem(key, JSON.stringify(pendingJob));
    } else {
      localStorage.removeItem(key);
    }
  }, [pendingJob, userId, hydratedUserId]);

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    localStorage.setItem(
      meetingAppliedJobsStorageKey(userId),
      JSON.stringify(appliedJobNames.slice(-40)),
    );
  }, [appliedJobNames, userId, hydratedUserId]);

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    const session: MeetingSessionState = {
      recordedAt: recordedAt.getTime(),
      title,
      paused,
      convertRequested,
      convertRequestedAt: convertRequestedAtRef.current || undefined,
      sessionOffset: sessionOffsetRef.current,
      pendingBatchOffset: pendingBatchOffsetRef.current,
    };
    localStorage.setItem(meetingSessionStorageKey(userId), JSON.stringify(session));
  }, [
    userId,
    hydratedUserId,
    recordedAt,
    title,
    paused,
    convertRequested,
    listening,
    hasRecordedAudio,
  ]);

  const persistPendingJob = useCallback((job: PendingBatchJob | null) => {
    setPendingJob(job);
  }, []);

  const persistMeetingAudio = useCallback(
    async (needsBatch: boolean) => {
      if (!userId) return;
      persistNeedsBatchRef.current = needsBatch;
      const segment = concatPcm(pcmChunksRef.current);
      const all = concatPcm(allPcmChunksRef.current);
      if (!segment.byteLength && !all.byteLength) {
        try {
          await clearMeetingAudio(userId);
        } catch (err) {
          console.error(err);
        }
        return;
      }
      try {
        await saveMeetingAudio({
          userId,
          segment,
          all,
          sessionOffset: sessionOffsetRef.current,
          pendingBatchOffset: pendingBatchOffsetRef.current,
          needsBatch,
          updatedAt: Date.now(),
        });
      } catch (err) {
        console.error(err);
      }
    },
    [userId],
  );

  persistMeetingAudioRef.current = persistMeetingAudio;

  const clearPersistTimer = useCallback(() => {
    if (persistTimerRef.current == null) return;
    window.clearTimeout(persistTimerRef.current);
    persistTimerRef.current = null;
  }, []);

  const schedulePersistMeetingAudio = useCallback(
    (needsBatch: boolean) => {
      persistNeedsBatchRef.current = needsBatch;
      // Throttle, do not debounce: audio callbacks fire continuously while recording.
      if (persistTimerRef.current != null) return;
      persistTimerRef.current = window.setTimeout(() => {
        persistTimerRef.current = null;
        void persistMeetingAudioRef.current(persistNeedsBatchRef.current);
      }, 1500);
    },
    [],
  );

  const rememberAppliedJob = useCallback((jobName?: string) => {
    const name = String(jobName || "").trim();
    if (!name) return;
    setAppliedJobNames((prev) => (prev.includes(name) ? prev : [...prev, name]));
  }, []);

  const applyCompletedBatch = useCallback(
    (
      result: { entries?: BatchEntry[] },
      segmentOffset: number,
      opts?: { replace?: boolean; jobName?: string },
    ) => {
      const replace = opts?.replace === true;
      const jobName = String(opts?.jobName || "").trim();
      if (jobName && appliedJobNamesRef.current.includes(jobName) && !replace) {
        persistPendingJob(null);
        setView("batch");
        setCanSaveVault(true);
        setStatus("이미 반영된 변환 결과입니다.");
        return 0;
      }
      const segmentEntries = (Array.isArray(result.entries) ? result.entries : []).map(
        (entry) => ({
          ...entry,
          start:
            entry.start != null && Number.isFinite(entry.start)
              ? segmentOffset + Number(entry.start)
              : segmentOffset,
        }),
      );
      setBatchEntries((prev) =>
        replace ? segmentEntries : [...prev, ...segmentEntries],
      );
      setView("batch");
      setCanSaveVault(true);
      persistPendingJob(null);
      rememberAppliedJob(jobName);
      convertRequestedRef.current = false;
      convertRequestedAtRef.current = 0;
      setConvertRequested(false);
      setPaused(false);
      pausedRef.current = false;
      const added = segmentEntries.filter((entry) => String(entry.text || "").trim())
        .length;
      setStatus(
        added
          ? `배치 변환이 끝났습니다. ${added}개 구간을 추가했습니다. 보내기로 노트에 저장하세요.`
          : "배치 변환이 끝났습니다. 추가된 텍스트가 없습니다.",
      );
      return added;
    },
    [persistPendingJob, rememberAppliedJob],
  );

  const pollBatchJobUntilDone = useCallback(
    async (jobName: string, segmentOffset: number) => {
      const { apiBatchJobUrl } = MEETING_LOG_CONFIG;
      const jobUrl = `${apiBatchJobUrl.replace(/\/$/, "")}/${encodeURIComponent(jobName)}`;
      let result: {
        jobName?: string;
        status?: string;
        detail?: string;
        error?: string;
        entries?: BatchEntry[];
        segmentOffset?: number;
      } = { jobName, status: "IN_PROGRESS" };

      for (let i = 0; i < BATCH_POLL_MAX_ATTEMPTS; ) {
        const elapsedMin = ((i * BATCH_POLL_INTERVAL_MS) / 60000).toFixed(1);
        setStatus(
          `회의 내용 정리 중… (${i + 1}/${BATCH_POLL_MAX_ATTEMPTS}, ${elapsedMin}분)`,
        );
        let poll: Response;
        try {
          poll = await fetch(jobUrl, { cache: "no-store", credentials: "same-origin" });
        } catch (err) {
          if (isNetworkFailure(err)) {
            setStatus("네트워크가 끊겼습니다. 다시 연결되면 변환 상태를 확인합니다.");
            await waitForNetwork();
            continue;
          }
          throw err;
        }
        result = (await poll.json().catch(() => ({}))) as typeof result;
        if (!poll.ok && !result.status) {
          if (poll.status >= 500 || poll.status === 408 || poll.status === 429) {
            setStatus("서버 연결이 불안정합니다. 변환 상태를 다시 확인합니다…");
            await waitMs(BATCH_POLL_INTERVAL_MS);
            continue;
          }
          throw new Error(
            result.detail || result.error || `작업 조회 실패 (HTTP ${poll.status})`,
          );
        }
        const offset =
          result.segmentOffset != null && Number.isFinite(result.segmentOffset)
            ? Number(result.segmentOffset)
            : segmentOffset;
        if (result.status === "COMPLETED") {
          applyCompletedBatch(result, offset, { jobName });
          pcmChunksRef.current = [];
          setHasRecordedAudio(false);
          void persistMeetingAudioRef.current(false);
          return result;
        }
        if (result.status === "FAILED") {
          persistPendingJob(null);
          convertRequestedRef.current = false;
          setConvertRequested(false);
          setPaused(recordedSeconds(pcmChunksRef.current) >= 1);
          throw new Error(result.error || "배치 변환이 실패했습니다.");
        }
        i += 1;
        await waitMs(BATCH_POLL_INTERVAL_MS);
      }

      persistPendingJob({
        jobName,
        segmentOffset,
        startedAt: Date.now() - BATCH_POLL_MAX_MS,
      });
      throw new Error(
        "배치 변환이 15분 안에 끝나지 않았습니다. 네트워크가 돌아오면 자동으로 다시 확인합니다.",
      );
    },
    [applyCompletedBatch, persistPendingJob],
  );

  const mapSpeakerLabel = useCallback((raw: unknown): string => {
    if (!autoSpeakerRef.current) return pinnedSpeakerRef.current;
    if (raw == null || raw === "") return pinnedSpeakerRef.current;
    const digits = String(raw).replace(/^spk_/i, "");
    const n = Number.parseInt(digits, 10);
    if (Number.isNaN(n) || n < 0) return pinnedSpeakerRef.current;
    const letter = SPEAKERS[Math.min(n, SPEAKERS.length - 1)]!;
    pinnedSpeakerRef.current = letter;
    setPinnedSpeaker(letter);
    return letter;
  }, []);

  const splitBySpeaker = useCallback(
    (alternative: {
      Items?: Array<{
        Speaker?: string | number;
        StartTime?: number | string;
        Type?: string;
        Content?: string;
      }>;
      Transcript?: string;
    }): SpeakerGroup[] => {
      const items = alternative?.Items || [];
      const fallback = String(alternative?.Transcript || "").trim();
      if (!items.length) {
        return fallback
          ? [{ speaker: pinnedSpeakerRef.current, text: fallback, start: 0 }]
          : [];
      }

      const groups: Array<{
        speaker: string;
        tokens: Array<{ type?: string; content?: string }>;
        start: number;
      }> = [];
      let current: (typeof groups)[number] | null = null;
      for (const item of items) {
        const letter: string =
          item.Speaker != null && item.Speaker !== ""
            ? mapSpeakerLabel(item.Speaker)
            : current?.speaker || pinnedSpeakerRef.current;
        const start = Number(item.StartTime);
        if (!current || letter !== current.speaker) {
          current = {
            speaker: letter,
            tokens: [],
            start: Number.isFinite(start) ? start : 0,
          };
          groups.push(current);
        }
        current.tokens.push({ type: item.Type, content: item.Content });
      }

      return groups
        .map((group) => ({
          speaker: group.speaker,
          text: joinTokens(group.tokens) || fallback,
          start: group.start,
        }))
        .filter((group) => group.text);
    },
    [mapSpeakerLabel],
  );

  const addEntry = useCallback((text: string, speaker: string, start?: number) => {
    const cleaned = String(text || "").trim();
    if (!cleaned) return;
    const now = Date.now();
    // Prefer Transcribe offset within this segment, shifted to meeting timeline.
    const meetingStart =
      start != null && Number.isFinite(start)
        ? sessionOffsetRef.current + Math.max(0, start)
        : (now - recordedAtRef.current.getTime()) / 1000;
    setEntries((prev) => {
      const last = prev[prev.length - 1];
      if (
        last &&
        last.text === cleaned &&
        last.speaker === speaker &&
        now - last.at < 1500
      ) {
        return prev;
      }
      return [
        ...prev,
        {
          id: `${now}-${Math.random().toString(16).slice(2)}`,
          speaker,
          text: cleaned,
          at: now,
          start: meetingStart,
        },
      ];
    });
    interimGroupsRef.current = [];
    setInterim(null);
    setStatus(`화자 ${speaker} 발화를 기록했습니다.`);
  }, []);

  /** Keep the in-progress utterance so pausing or a dropped stream does not lose it. */
  const commitInterim = useCallback(() => {
    const groups = interimGroupsRef.current;
    interimGroupsRef.current = [];
    groups.forEach((group) => addEntry(group.text, group.speaker, group.start));
    setInterim(null);
    return groups.length > 0;
  }, [addEntry]);

  const handleTranscriptPayload = useCallback(
    (payload: Record<string, unknown> | null) => {
      const transcript = payload?.Transcript as
        | {
            Results?: Array<{
              Alternatives?: Array<{
                Items?: Array<{
                  Speaker?: string | number;
                  StartTime?: number | string;
                  Type?: string;
                  Content?: string;
                }>;
                Transcript?: string;
              }>;
              IsPartial?: boolean;
              ResultId?: string;
              StartTime?: number;
              EndTime?: number;
            }>;
          }
        | undefined;
      const results = transcript?.Results || [];
      for (const result of results) {
        const alternative = result.Alternatives?.[0];
        if (!alternative) continue;
        const groups = splitBySpeaker(alternative);
        if (!groups.length) continue;
        if (result.IsPartial) {
          interimGroupsRef.current = groups;
          if (viewRef.current !== "live") continue;
          const preview =
            groups.length === 1
              ? groups[0]!.text
              : groups.map((g) => `[${g.speaker}] ${g.text}`).join(" ");
          setInterim({ speaker: groups[0]!.speaker, text: preview });
          continue;
        }
        const resultId = String(
          result.ResultId || `${result.StartTime}-${result.EndTime}`,
        );
        if (seenFinalIdsRef.current.has(resultId)) continue;
        seenFinalIdsRef.current.add(resultId);
        groups.forEach((group) => addEntry(group.text, group.speaker, group.start));
      }
    },
    [addEntry, splitBySpeaker],
  );

  const stopAudioCapture = useCallback(() => {
    if (processorRef.current) {
      processorRef.current.onaudioprocess = null;
      try {
        processorRef.current.disconnect();
      } catch {
        /* ignore */
      }
      processorRef.current = null;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((track) => track.stop());
      mediaStreamRef.current = null;
    }
  }, []);

  const closeSocket = useCallback(() => {
    const socket = socketRef.current;
    socketRef.current = null;
    if (!socket) return;
    intentionalSocketCloseRef.current = true;
    try {
      if (socket.readyState === WebSocket.OPEN) {
        socket.send(encodeAudioEvent(new Uint8Array(0)));
      }
    } catch {
      /* ignore */
    }
    try {
      socket.close();
    } catch {
      /* ignore */
    }
  }, []);

  const clearReconnectTimer = useCallback(() => {
    if (reconnectTimerRef.current == null) return;
    window.clearTimeout(reconnectTimerRef.current);
    reconnectTimerRef.current = null;
  }, []);

  const sendPcm = useCallback((pcm: Uint8Array) => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    if (!pcm.length) return;
    socket.send(encodeAudioEvent(pcm));
  }, []);

  const startAudioCapture = useCallback(async (opts?: { resetSegment?: boolean }) => {
    const resetSegment = opts?.resetSegment !== false;
    if (processorRef.current && mediaStreamRef.current && audioCtxRef.current) {
      return;
    }
    // Continue recording keeps the paused PCM; a new segment starts only when asked.
    if (resetSegment) {
      pcmChunksRef.current = [];
      setHasRecordedAudio(false);
    }
    const mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      },
    });
    mediaStreamRef.current = mediaStream;
    const audioCtx = new AudioContext();
    audioCtxRef.current = audioCtx;
    if (audioCtx.state === "suspended") await audioCtx.resume();
    const source = audioCtx.createMediaStreamSource(mediaStream);
    const processor = audioCtx.createScriptProcessor(4096, 1, 1);
    processorRef.current = processor;
    const mute = audioCtx.createGain();
    mute.gain.value = 0;
    processor.onaudioprocess = (event) => {
      if (!wantListenRef.current) return;
      const input = event.inputBuffer.getChannelData(0);
      const pcm = floatTo16BitPcm(input, audioCtx.sampleRate);
      pcmChunksRef.current.push(pcm);
      allPcmChunksRef.current.push(pcm);
      sendPcm(pcm);
      schedulePersistMeetingAudio(false);
    };
    source.connect(processor);
    processor.connect(mute);
    mute.connect(audioCtx.destination);
  }, [schedulePersistMeetingAudio, sendPcm]);

  const runBatchTranscribe = useCallback(async () => {
    if (batchBusyRef.current || wantListenRef.current) return;
    if (recordedSeconds(pcmChunksRef.current) < 1) {
      setStatus("전체 변환할 녹음이 충분하지 않습니다.");
      return;
    }

    const { apiUploadUrl, apiBatchUrl } = MEETING_LOG_CONFIG;
    if (!userId) {
      setStatus("로그인 후 전체 변환할 수 있습니다.");
      return;
    }
    convertRequestedRef.current = true;
    if (!convertRequestedAtRef.current) convertRequestedAtRef.current = Date.now();
    setConvertRequested(true);
    setPaused(false);
    pausedRef.current = false;
    setResumeChoiceOpen(false);
    setBatchBusy(true);
    setCanSaveVault(false);
    void persistMeetingAudioRef.current(true);
    const seconds = recordedSeconds(pcmChunksRef.current);
    const segmentOffset = pendingBatchOffsetRef.current;
    const chunks = pcmChunksRef.current.slice();
    setStatus(`이번 녹음(${seconds.toFixed(0)}초)을 올리는 중…`);

    try {
      const wav = encodeWav(chunks);
      const uploadUrl = `${apiUploadUrl}?size=${wav.size}`;
      let signedRes: Response;
      try {
        signedRes = await fetch(uploadUrl, { cache: "no-store", credentials: "same-origin" });
      } catch (err) {
        if (isNetworkFailure(err)) {
          throw Object.assign(new Error("NETWORK"), { cause: err });
        }
        throw err;
      }
      const signed = (await signedRes.json().catch(() => ({}))) as {
        uploadUrl?: string;
        key?: string;
        detail?: string;
        error?: string;
      };
      if (!signedRes.ok || !signed.uploadUrl || !signed.key) {
        throw new Error(signed.detail || signed.error || "upload-url 응답이 비어 있습니다.");
      }
      let put: Response;
      try {
        put = await fetch(signed.uploadUrl, {
          method: "PUT",
          headers: { "Content-Type": "audio/wav" },
          body: wav,
        });
      } catch (err) {
        if (isNetworkFailure(err)) {
          throw Object.assign(new Error("NETWORK"), { cause: err });
        }
        throw err;
      }
      if (!put.ok) {
        throw new Error(`S3 업로드 실패 (HTTP ${put.status})`);
      }

      setStatus("배치 Transcribe 작업을 시작하는 중…");
      let startedRes: Response;
      try {
        startedRes = await fetch(apiBatchUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: signed.key, segmentOffset }),
        });
      } catch (err) {
        if (isNetworkFailure(err)) {
          throw Object.assign(new Error("NETWORK"), { cause: err });
        }
        throw err;
      }
      const started = (await startedRes.json().catch(() => ({}))) as {
        jobName?: string;
        detail?: string;
        error?: string;
        status?: string;
        segmentOffset?: number;
      };
      if (!startedRes.ok || !started.jobName) {
        throw new Error(started.detail || started.error || "작업을 시작하지 못했습니다.");
      }

      persistPendingJob({
        jobName: started.jobName,
        segmentOffset:
          started.segmentOffset != null && Number.isFinite(started.segmentOffset)
            ? Number(started.segmentOffset)
            : segmentOffset,
        startedAt: Date.now(),
        key: signed.key,
      });
      await pollBatchJobUntilDone(
        started.jobName,
        started.segmentOffset != null && Number.isFinite(started.segmentOffset)
          ? Number(started.segmentOffset)
          : segmentOffset,
      );
    } catch (err) {
      console.error(err);
      const raw = String(err instanceof Error ? err.message : err || "");
      if (raw === "NETWORK" || isNetworkFailure(err)) {
        setHasRecordedAudio(recordedSeconds(pcmChunksRef.current) >= 1);
        setStatus(
          pendingJobRef.current?.jobName
            ? "네트워크가 끊겼습니다. 다시 연결되면 변환 상태를 확인합니다."
            : "네트워크가 끊겼습니다. 다시 연결되면 녹음 변환을 다시 시작합니다.",
        );
      } else {
        convertRequestedRef.current = Boolean(pendingJobRef.current?.jobName);
        setConvertRequested(Boolean(pendingJobRef.current?.jobName));
        setPaused(recordedSeconds(pcmChunksRef.current) >= 1 && !pendingJobRef.current?.jobName);
        setStatus(raw || "배치 변환 중 오류가 났습니다.");
      }
    } finally {
      setBatchBusy(false);
    }
  }, [persistPendingJob, pollBatchJobUntilDone, userId]);

  const resumePendingJob = useCallback(async () => {
    const job = pendingJobRef.current;
    if (!job?.jobName || batchBusyRef.current || recoverBusy) return;
    setBatchBusy(true);
    try {
      await pollBatchJobUntilDone(job.jobName, job.segmentOffset || 0);
    } catch (err) {
      console.error(err);
      const raw = String(err instanceof Error ? err.message : err || "");
      if (isNetworkFailure(err)) {
        setStatus("네트워크가 끊겼습니다. 다시 연결되면 변환 상태를 확인합니다.");
      } else {
        setStatus(raw || "대기 중이던 변환을 불러오지 못했습니다.");
      }
    } finally {
      setBatchBusy(false);
    }
  }, [pollBatchJobUntilDone, recoverBusy]);

  const syncServerJobs = useCallback(async () => {
    if (!userId || syncBusyRef.current || listeningRef.current || wantListenRef.current) {
      return;
    }
    if (batchBusyRef.current) return;
    syncBusyRef.current = true;
    try {
      const url = `${MEETING_LOG_CONFIG.apiBatchJobsUrl}?limit=20`;
      let res: Response;
      try {
        res = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      } catch (err) {
        if (isNetworkFailure(err)) {
          setStatus("네트워크가 끊겼습니다. 다시 연결되면 변환 상태를 확인합니다.");
          return;
        }
        throw err;
      }
      const data = (await res.json().catch(() => ({}))) as {
        jobs?: RecoverableBatchJob[];
        detail?: string;
        error?: string;
      };
      if (!res.ok) {
        throw new Error(data.detail || data.error || `목록 조회 실패 (HTTP ${res.status})`);
      }
      const jobs = (Array.isArray(data.jobs) ? data.jobs : []).filter((job) => {
        if (!clearedAtRef.current) return true;
        const created = job.createdAt ? Date.parse(job.createdAt) : NaN;
        return Number.isFinite(created) ? created >= clearedAtRef.current : false;
      });
      const active = jobs.find(
        (job) => job.status === "IN_PROGRESS" || job.status === "QUEUED",
      );
      if (active?.jobName) {
        persistPendingJob({
          jobName: active.jobName,
          segmentOffset:
            active.segmentOffset != null && Number.isFinite(active.segmentOffset)
              ? Number(active.segmentOffset)
              : pendingJobRef.current?.segmentOffset || 0,
          startedAt: pendingJobRef.current?.startedAt || Date.now(),
          key: active.audioKey || pendingJobRef.current?.key,
        });
        setBatchBusy(true);
        try {
          await pollBatchJobUntilDone(
            active.jobName,
            active.segmentOffset != null && Number.isFinite(active.segmentOffset)
              ? Number(active.segmentOffset)
              : pendingJobRef.current?.segmentOffset || 0,
          );
        } finally {
          setBatchBusy(false);
        }
        return;
      }

      const pendingName = pendingJobRef.current?.jobName;
      const requestedAt = convertRequestedAtRef.current;
      const completed =
        (pendingName
          ? jobs.find((job) => job.jobName === pendingName && job.status === "COMPLETED")
          : null) ||
        (convertRequestedRef.current
          ? jobs.find((job) => {
              if (job.status !== "COMPLETED") return false;
              if (appliedJobNamesRef.current.includes(job.jobName)) return false;
              if (pendingName && job.jobName !== pendingName) return false;
              if (!pendingName && requestedAt) {
                const created = job.createdAt ? Date.parse(job.createdAt) : NaN;
                if (Number.isFinite(created) && created + 5000 < requestedAt) return false;
              }
              return true;
            })
          : null);
      const targetName = completed?.jobName || pendingName;
      if (targetName && !appliedJobNamesRef.current.includes(targetName)) {
        const jobUrl = `${MEETING_LOG_CONFIG.apiBatchJobUrl.replace(/\/$/, "")}/${encodeURIComponent(targetName)}`;
        const jobRes = await fetch(jobUrl, { cache: "no-store", credentials: "same-origin" });
        const result = (await jobRes.json().catch(() => ({}))) as {
          status?: string;
          detail?: string;
          error?: string;
          entries?: BatchEntry[];
          segmentOffset?: number;
        };
        if (result.status === "COMPLETED") {
          const offset =
            result.segmentOffset != null && Number.isFinite(result.segmentOffset)
              ? Number(result.segmentOffset)
              : pendingJobRef.current?.segmentOffset || 0;
          applyCompletedBatch(result, offset, { jobName: targetName });
          pcmChunksRef.current = [];
          setHasRecordedAudio(false);
          void persistMeetingAudioRef.current(false);
          return;
        }
        if (result.status === "FAILED") {
          persistPendingJob(null);
          convertRequestedRef.current = false;
          setConvertRequested(false);
          setPaused(recordedSeconds(pcmChunksRef.current) >= 1);
          setStatus(result.error || "배치 변환이 실패했습니다.");
          return;
        }
        if (result.status === "IN_PROGRESS" || result.status === "QUEUED") {
          persistPendingJob({
            jobName: targetName,
            segmentOffset:
              result.segmentOffset != null && Number.isFinite(result.segmentOffset)
                ? Number(result.segmentOffset)
                : pendingJobRef.current?.segmentOffset || 0,
            startedAt: pendingJobRef.current?.startedAt || Date.now(),
          });
          setBatchBusy(true);
          try {
            await pollBatchJobUntilDone(
              targetName,
              pendingJobRef.current?.segmentOffset || 0,
            );
          } finally {
            setBatchBusy(false);
          }
          return;
        }
      }

      if (
        convertRequestedRef.current &&
        !pendingJobRef.current?.jobName &&
        recordedSeconds(pcmChunksRef.current) >= 1
      ) {
        await runBatchTranscribe();
      }
    } catch (err) {
      console.error(err);
      if (isNetworkFailure(err)) {
        setStatus("네트워크가 끊겼습니다. 다시 연결되면 변환 상태를 확인합니다.");
      }
    } finally {
      syncBusyRef.current = false;
    }
  }, [
    applyCompletedBatch,
    persistPendingJob,
    pollBatchJobUntilDone,
    runBatchTranscribe,
    userId,
  ]);

  const fetchRecoverJobDetail = useCallback((job: RecoverableBatchJob) => {
    const cache = recoverDetailCacheRef.current;
    const cached = cache.get(job.jobName);
    if (cached) return cached;
    const request = (async (): Promise<RecoverJobDetail> => {
      const fallbackAt = job.createdAt ? new Date(job.createdAt) : new Date();
      try {
        const jobUrl = `${MEETING_LOG_CONFIG.apiBatchJobUrl.replace(/\/$/, "")}/${encodeURIComponent(job.jobName)}`;
        const res = await fetch(jobUrl, { cache: "no-store", credentials: "same-origin" });
        const result = (await res.json().catch(() => ({}))) as {
          status?: string;
          detail?: string;
          error?: string;
          entries?: BatchEntry[];
          fullText?: string;
          createdAt?: string;
          segmentOffset?: number;
        };
        if (result.status !== "COMPLETED") {
          throw new Error(
            result.detail || result.error || `변환 결과 조회 실패 (HTTP ${res.status})`,
          );
        }
        const offset = Number(result.segmentOffset ?? job.segmentOffset ?? 0) || 0;
        let entries = (Array.isArray(result.entries) ? result.entries : [])
          .filter((entry) => String(entry.text || "").trim())
          .map((entry) => ({
            ...entry,
            start:
              entry.start != null && Number.isFinite(entry.start)
                ? offset + Number(entry.start)
                : offset,
          }));
        if (!entries.length && String(result.fullText || "").trim()) {
          entries = [{ speaker: "A", text: String(result.fullText).trim(), start: offset }];
        }
        const created = result.createdAt ? new Date(result.createdAt) : fallbackAt;
        return {
          jobName: job.jobName,
          recordedAt: Number.isNaN(created.getTime()) ? new Date() : created,
          entries,
        };
      } catch (err) {
        cache.delete(job.jobName);
        return {
          jobName: job.jobName,
          recordedAt: fallbackAt,
          entries: [],
          error: err instanceof Error ? err.message : String(err),
        };
      }
    })();
    cache.set(job.jobName, request);
    void request.then((detail) => {
      if (recoverDetailCacheRef.current !== cache) return;
      setRecoverDetails((prev) => ({ ...prev, [job.jobName]: detail }));
      if (!detail.entries.length) {
        setSelectedRecoverJobs((prev) => prev.filter((name) => name !== job.jobName));
      }
    });
    return request;
  }, []);

  const loadRecoverableJobs = useCallback(async () => {
    if (!userId) {
      setStatus("로그인 후 이전 변환을 불러올 수 있습니다.");
      return;
    }
    setRecoverBusy(true);
    try {
      const url = `${MEETING_LOG_CONFIG.apiBatchJobsUrl}?limit=20`;
      const res = await fetch(url, { cache: "no-store", credentials: "same-origin" });
      const data = (await res.json().catch(() => ({}))) as {
        jobs?: RecoverableBatchJob[];
        detail?: string;
        error?: string;
      };
      if (!res.ok) {
        throw new Error(data.detail || data.error || `목록 조회 실패 (HTTP ${res.status})`);
      }
      const jobs = Array.isArray(data.jobs) ? data.jobs : [];
      setRecoverJobs(jobs);
      setSelectedRecoverJobs([]);
      setRecoverOpen(true);
      setStatus(
        jobs.length
          ? `변환 결과 ${jobs.length}건을 가져왔습니다. 노트로 보낼 결과를 선택하세요.`
          : "불러올 이전 변환이 없습니다.",
      );
      const queue = jobs.filter((job) => job.status === "COMPLETED");
      const worker = async () => {
        for (let job = queue.shift(); job; job = queue.shift()) {
          await fetchRecoverJobDetail(job);
        }
      };
      void Promise.all([worker(), worker(), worker()]);
    } catch (err) {
      console.error(err);
      const raw = String(err instanceof Error ? err.message : err || "");
      setStatus(raw || "이전 변환 목록을 가져오지 못했습니다.");
    } finally {
      setRecoverBusy(false);
    }
  }, [fetchRecoverJobDetail, userId]);

  const toggleRecoverSelection = useCallback((jobName: string) => {
    setSelectedRecoverJobs((prev) =>
      prev.includes(jobName) ? prev.filter((name) => name !== jobName) : [...prev, jobName],
    );
  }, []);

  const markRecoverJobsSent = useCallback((jobNames: string[]) => {
    setSentRecoverJobs((prev) => [...new Set([...prev, ...jobNames])]);
    setSelectedRecoverJobs((prev) => prev.filter((name) => !jobNames.includes(name)));
  }, []);

  const importRecoverableJob = useCallback(
    async (jobName: string, opts?: { replace?: boolean }) => {
      if (!jobName || batchBusyRef.current || recoverBusy) return;
      setRecoverBusy(true);
      setBatchBusy(true);
      try {
        const jobUrl = `${MEETING_LOG_CONFIG.apiBatchJobUrl.replace(/\/$/, "")}/${encodeURIComponent(jobName)}`;
        const res = await fetch(jobUrl, { cache: "no-store", credentials: "same-origin" });
        const result = (await res.json().catch(() => ({}))) as {
          status?: string;
          detail?: string;
          error?: string;
          entries?: BatchEntry[];
          createdAt?: string;
          segmentOffset?: number;
        };
        if (!res.ok && !result.status) {
          throw new Error(
            result.detail || result.error || `작업 조회 실패 (HTTP ${res.status})`,
          );
        }
        if (result.status === "IN_PROGRESS" || result.status === "QUEUED") {
          persistPendingJob({
            jobName,
            segmentOffset:
              result.segmentOffset != null && Number.isFinite(result.segmentOffset)
                ? Number(result.segmentOffset)
                : 0,
            startedAt: Date.now(),
          });
          setStatus("아직 변환 중입니다. 이어서 확인합니다…");
          await pollBatchJobUntilDone(
            jobName,
            result.segmentOffset != null && Number.isFinite(result.segmentOffset)
              ? Number(result.segmentOffset)
              : 0,
          );
          return;
        }
        if (result.status === "FAILED") {
          throw new Error(result.error || "해당 변환 작업이 실패했습니다.");
        }
        if (result.status !== "COMPLETED") {
          throw new Error(`알 수 없는 작업 상태: ${result.status || "UNKNOWN"}`);
        }
        if (result.createdAt) {
          const created = new Date(result.createdAt);
          if (!Number.isNaN(created.getTime())) {
            setRecordedAt(created);
            recordedAtRef.current = created;
          }
        }
        applyCompletedBatch(
          result,
          result.segmentOffset != null && Number.isFinite(result.segmentOffset)
            ? Number(result.segmentOffset)
            : 0,
          {
            replace: opts?.replace === true,
            jobName,
          },
        );
        setRecoverOpen(false);
      } catch (err) {
        console.error(err);
        const raw = String(err instanceof Error ? err.message : err || "");
        setStatus(raw || "변환 결과를 가져오지 못했습니다.");
      } finally {
        setRecoverBusy(false);
        setBatchBusy(false);
      }
    },
    [applyCompletedBatch, persistPendingJob, pollBatchJobUntilDone, recoverBusy],
  );

  const releaseWakeLock = useCallback(async () => {
    const lock = wakeLockRef.current;
    wakeLockRef.current = null;
    if (!lock) return;
    try {
      await lock.release();
    } catch {
      /* ignore */
    }
  }, []);

  const requestWakeLock = useCallback(async () => {
    if (!wantListenRef.current) return;
    if (!("wakeLock" in navigator) || typeof navigator.wakeLock?.request !== "function") {
      return;
    }
    try {
      await releaseWakeLock();
      const lock = await navigator.wakeLock.request("screen");
      wakeLockRef.current = lock;
      lock.addEventListener("release", () => {
        if (wakeLockRef.current === lock) wakeLockRef.current = null;
      });
    } catch {
      // Unsupported, denied, or battery saver — recording still works.
    }
  }, [releaseWakeLock]);

  const stopListening = useCallback(
    (opts?: { silent?: boolean; autoBatch?: boolean }) => {
      const silent = opts?.silent ?? false;
      wantListenRef.current = false;
      reconnectBusyRef.current = false;
      clearReconnectTimer();
      clearPersistTimer();
      setListening(false);
      void releaseWakeLock();
      stopAudioCapture();
      closeSocket();
      const committed = commitInterim();
      const ready = recordedSeconds(pcmChunksRef.current) >= 1;
      const hasAny =
        ready ||
        committed ||
        recordedSeconds(allPcmChunksRef.current) >= 1 ||
        entriesRef.current.length > 0 ||
        batchEntriesRef.current.length > 0;
      setHasRecordedAudio(ready);
      if (recordedSeconds(allPcmChunksRef.current) >= 1) {
        setHasDownloadableAudio(true);
      }
      if (hasAny) {
        setPaused(true);
        pausedRef.current = true;
      }
      void persistMeetingAudioRef.current(false);
      if (!silent) {
        setStatus(
          hasAny
            ? "녹음이 일시 정지되었습니다. 이어서 녹음하거나 변환하기를 누르세요."
            : "마이크를 눌러 기록을 시작하세요.",
        );
      }
    },
    [
      clearPersistTimer,
      clearReconnectTimer,
      closeSocket,
      commitInterim,
      releaseWakeLock,
      stopAudioCapture,
    ],
  );

  const scheduleReconnect = useCallback(() => {
    if (!wantListenRef.current) return;
    clearReconnectTimer();
    reconnectTimerRef.current = window.setTimeout(() => {
      reconnectTimerRef.current = null;
      void reconnectStreamRef.current();
    }, 1500);
  }, [clearReconnectTimer]);

  const handleStreamDrop = useCallback(() => {
    if (!wantListenRef.current) return;
    commitInterim();
    setListening(true);
    setStatus(
      "네트워크가 끊겼습니다. 녹음은 계속되며, 다시 연결되면 실시간 기록을 재개합니다.",
    );
    void persistMeetingAudioRef.current(false);
    scheduleReconnect();
  }, [commitInterim, scheduleReconnect]);

  const openTranscribeSocket = useCallback(
    (url: string) => {
      closeSocket();
      intentionalSocketCloseRef.current = false;
      const socket = new WebSocket(url);
      socket.binaryType = "arraybuffer";
      socketRef.current = socket;
      socket.onopen = () => {
        if (!wantListenRef.current) {
          closeSocket();
          return;
        }
        setListening(true);
        setStatus("듣고 있습니다. 실시간 기록 중…");
      };
      socket.onmessage = (event) => {
        if (socketRef.current !== socket) return;
        try {
          const messages = decodeEventStream(event.data as ArrayBuffer);
          for (const message of messages) {
            const type = message.headers[":message-type"];
            const eventType =
              message.headers[":event-type"] || message.headers[":exception-type"];
            if (type === "exception") {
              const detail =
                (message.payload?.Message as string) ||
                (message.payload?.message as string) ||
                eventType ||
                "Transcribe 오류";
              setStatus(`음성 인식 오류: ${detail}`);
              stopListening({ silent: true, autoBatch: false });
              return;
            }
            if (eventType === "TranscriptEvent") {
              handleTranscriptPayload(message.payload);
            }
          }
        } catch (err) {
          console.error(err);
        }
      };
      socket.onerror = () => {
        if (!wantListenRef.current) return;
        setStatus("Transcribe 연결이 불안정합니다. 녹음은 계속 저장합니다.");
      };
      socket.onclose = () => {
        if (socketRef.current && socketRef.current !== socket) return;
        if (socketRef.current === socket) socketRef.current = null;
        const intentional = intentionalSocketCloseRef.current;
        intentionalSocketCloseRef.current = false;
        if (intentional || !wantListenRef.current) return;
        handleStreamDrop();
      };
    },
    [closeSocket, handleStreamDrop, handleTranscriptPayload, stopListening],
  );

  const reconnectStream = useCallback(async () => {
    if (!wantListenRef.current || reconnectBusyRef.current) return;
    if (socketRef.current && socketRef.current.readyState === WebSocket.OPEN) return;
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      scheduleReconnect();
      return;
    }
    reconnectBusyRef.current = true;
    try {
      const res = await fetch(MEETING_LOG_CONFIG.apiStreamUrl, {
        cache: "no-store",
        credentials: "same-origin",
      });
      const data = (await res.json().catch(() => ({}))) as {
        url?: string;
        detail?: string;
        error?: string;
      };
      if (!res.ok || !data.url) {
        throw new Error(data.detail || data.error || "stream-url 재연결 실패");
      }
      if (!wantListenRef.current) return;
      if (!processorRef.current) {
        await startAudioCapture({ resetSegment: false });
      }
      if (!wantListenRef.current) return;
      openTranscribeSocket(data.url);
      setStatus("네트워크가 다시 연결되었습니다. 실시간 기록을 재개합니다.");
    } catch (err) {
      console.error(err);
      if (wantListenRef.current) {
        setStatus(
          "네트워크가 끊겼습니다. 녹음은 계속되며, 다시 연결되면 실시간 기록을 재개합니다.",
        );
        scheduleReconnect();
      }
    } finally {
      reconnectBusyRef.current = false;
    }
  }, [openTranscribeSocket, scheduleReconnect, startAudioCapture]);

  reconnectStreamRef.current = reconnectStream;

  const startListening = useCallback(async (opts?: { continueExisting?: boolean }) => {
    if (!window.isSecureContext) {
      setStatus("마이크는 localhost 또는 HTTPS에서만 사용할 수 있습니다.");
      return;
    }
    if (!userId || hydratedUserIdRef.current !== userId) {
      setStatus("회의 기록을 불러오는 중…");
      return;
    }
    if (!MEETING_LOG_CONFIG.apiStreamUrl) {
      setStatus("Amazon Transcribe API 설정이 없습니다.");
      return;
    }
    if (batchBusyRef.current) {
      setStatus("변환이 끝난 뒤 다시 녹음할 수 있습니다.");
      return;
    }

    const continueExisting = opts?.continueExisting === true;
    wantListenRef.current = true;
    setListening(true);
    setPaused(false);
    pausedRef.current = false;
    setResumeChoiceOpen(false);
    setRecoverOpen(false);
    setView("live");
    setCanSaveVault(false);
    seenFinalIdsRef.current.clear();
    void requestWakeLock();

    const appendAudio =
      continueExisting && recordedSeconds(pcmChunksRef.current) >= 1;
    const continuing =
      continueExisting &&
      (appendAudio ||
        entriesRef.current.length > 0 ||
        batchEntriesRef.current.length > 0 ||
        recordedSeconds(allPcmChunksRef.current) >= 1);

    if (!continuing) {
      const now = new Date();
      setRecordedAt(now);
      recordedAtRef.current = now;
      sessionOffsetRef.current = 0;
      pendingBatchOffsetRef.current = 0;
    } else {
      sessionOffsetRef.current = Math.max(
        0,
        (Date.now() - recordedAtRef.current.getTime()) / 1000,
      );
      if (!appendAudio) {
        pendingBatchOffsetRef.current = sessionOffsetRef.current;
      }
    }

    setStatus(
      continuing
        ? "이어서 녹음합니다. 이전 대화와 녹음이 유지됩니다…"
        : "Transcribe 스트림을 준비하는 중…",
    );

    try {
      await startAudioCapture({ resetSegment: !appendAudio });
      if (!wantListenRef.current) {
        stopAudioCapture();
        return;
      }

      const res = await fetch(MEETING_LOG_CONFIG.apiStreamUrl, { cache: "no-store", credentials: "same-origin" });
      const data = (await res.json().catch(() => ({}))) as {
        url?: string;
        detail?: string;
        error?: string;
      };
      if (!res.ok) {
        throw new Error(data.detail || data.error || `stream-url 실패 (HTTP ${res.status})`);
      }
      if (!data.url) {
        throw new Error("stream-url 응답에 WebSocket 주소가 없습니다.");
      }
      if (!wantListenRef.current) return;
      openTranscribeSocket(data.url);
    } catch (err) {
      console.error(err);
      const message = err instanceof Error ? err.message : "음성 인식을 시작하지 못했습니다.";
      const name = err instanceof Error ? err.name : "";
      if (/NotAllowedError|PermissionDenied/i.test(String(name || message))) {
        stopListening({ silent: true, autoBatch: false });
        setStatus("마이크 권한이 필요합니다. 브라우저에서 허용해 주세요.");
        return;
      }
      if (isNetworkFailure(err) && wantListenRef.current && processorRef.current) {
        handleStreamDrop();
        return;
      }
      stopListening({ silent: true, autoBatch: false });
      setStatus(message);
    }
  }, [
    handleStreamDrop,
    openTranscribeSocket,
    requestWakeLock,
    startAudioCapture,
    stopAudioCapture,
    stopListening,
    userId,
  ]);

  const resetMeetingState = useCallback(() => {
    entriesRef.current = [];
    batchEntriesRef.current = [];
    pendingJobRef.current = null;
    appliedJobNamesRef.current = [];
    setEntries([]);
    setBatchEntries([]);
    persistPendingJob(null);
    setAppliedJobNames([]);
    clearedAtRef.current = Date.now();
    if (userId) {
      try {
        localStorage.setItem(meetingClearedAtStorageKey(userId), String(clearedAtRef.current));
      } catch {
        /* ignore */
      }
    }
    setRecoverJobs([]);
    setRecoverOpen(false);
    seenFinalIdsRef.current.clear();
    pcmChunksRef.current = [];
    allPcmChunksRef.current = [];
    sessionOffsetRef.current = 0;
    pendingBatchOffsetRef.current = 0;
    convertRequestedRef.current = false;
    convertRequestedAtRef.current = 0;
    setConvertRequested(false);
    setPaused(false);
    pausedRef.current = false;
    setResumeChoiceOpen(false);
    if (userId) void clearMeetingAudio(userId).catch((err) => console.error(err));
    setHasRecordedAudio(false);
    setHasDownloadableAudio(false);
    setCanSaveVault(false);
    interimGroupsRef.current = [];
    setInterim(null);
    setTitle(DEFAULT_MEETING_TITLE);
    const now = new Date();
    setRecordedAt(now);
    recordedAtRef.current = now;
  }, [persistPendingJob, userId]);

  const toggleListening = useCallback(() => {
    if (wantListenRef.current || listeningRef.current) {
      stopListening();
      return;
    }
    if (batchBusyRef.current) return;
    if (hasPreviousRecordingRef.current) {
      setResumeChoiceOpen(true);
      setStatus("이전 녹음이 있습니다. 이어서 녹음하거나 새로 녹음하세요.");
      return;
    }
    void startListening({ continueExisting: false });
  }, [startListening, stopListening]);

  const continueRecording = useCallback(() => {
    setResumeChoiceOpen(false);
    void startListening({ continueExisting: true });
  }, [startListening]);

  const startNewRecording = useCallback(() => {
    if (wantListenRef.current || listeningRef.current) {
      stopListening({ silent: true });
    }
    resetMeetingState();
    setStatus("기존 녹음을 지우고 새로 시작합니다.");
    void startListening({ continueExisting: false });
  }, [resetMeetingState, startListening, stopListening]);

  const dismissResumeChoice = useCallback(() => {
    setResumeChoiceOpen(false);
    if (pausedRef.current || recordedSeconds(pcmChunksRef.current) >= 1) {
      setStatus("녹음이 일시 정지되어 있습니다. 이어서 녹음하거나 변환하기를 누르세요.");
      return;
    }
    setStatus(
      hasPreviousRecordingRef.current
        ? "마이크를 누르면 이어서 녹음하거나 새로 녹음할 수 있습니다."
        : "마이크를 눌러 기록을 시작하세요.",
    );
  }, []);

  const cycleSpeaker = useCallback((id: string) => {
    setEntries((prev) =>
      prev.map((entry) => {
        if (entry.id !== id) return entry;
        const idx = SPEAKERS.indexOf(entry.speaker as SpeakerId);
        const next = SPEAKERS[(idx + 1) % SPEAKERS.length]!;
        return { ...entry, speaker: next };
      }),
    );
  }, []);

  const selectSpeakerMode = useCallback((value: string) => {
    if (value === "auto") {
      setAutoSpeaker(true);
      setStatus("Amazon Transcribe 화자 분리(spk_0…)를 A–F로 표시합니다.");
    } else {
      setAutoSpeaker(false);
      setPinnedSpeaker(value as SpeakerId);
      setStatus(`화자 ${value}로 기록합니다.`);
    }
  }, []);

  const clearLog = useCallback(() => {
    if (
      !entriesRef.current.length &&
      !batchEntries.length &&
      !pendingJob &&
      recordedSeconds(pcmChunksRef.current) < 1 &&
      recordedSeconds(allPcmChunksRef.current) < 1
    ) {
      setStatus("지울 기록이 없습니다.");
      return false;
    }
    resetMeetingState();
    setStatus("기록을 지웠습니다. 마이크를 눌러 다시 시작하세요.");
    return true;
  }, [batchEntries.length, pendingJob, resetMeetingState]);

  /** Download the full meeting recording (all segments) as a WAV file. */
  const downloadAudio = useCallback(() => {
    if (recordedSeconds(allPcmChunksRef.current) < 1) {
      setStatus("다운로드할 녹음 파일이 없습니다.");
      return;
    }
    try {
      const wav = encodeWav(allPcmChunksRef.current);
      const url = URL.createObjectURL(wav);
      const typed = title.trim();
      const baseName = meetingFileBaseName(
        typed && typed !== DEFAULT_MEETING_TITLE ? typed : DEFAULT_MEETING_TITLE,
        recordedAtRef.current,
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = `${baseName}.wav`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setStatus("녹음 파일을 다운로드했습니다.");
    } catch (err) {
      console.error(err);
      setStatus("녹음 파일 다운로드에 실패했습니다.");
    }
  }, [title]);

  const copyLog = useCallback(async () => {
    const text = entriesToCopyText(view, entries, batchEntries);
    if (!text) {
      setStatus("복사할 기록이 없습니다.");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      setStatus("회의 기록을 클립보드에 복사했습니다.");
    } catch {
      setStatus("복사에 실패했습니다. 브라우저 클립보드 권한을 확인해 주세요.");
    }
  }, [batchEntries, entries, view]);

  syncServerJobsRef.current = syncServerJobs;

  useEffect(() => {
    if (!userId || hydratedUserId !== userId) return;
    void syncServerJobsRef.current();
  }, [userId, hydratedUserId]);

  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState === "visible" && wantListenRef.current) {
        void requestWakeLock();
      }
      if (document.visibilityState === "visible") {
        void syncServerJobsRef.current();
      }
    };
    const onOnline = () => {
      if (wantListenRef.current) {
        void reconnectStreamRef.current();
        return;
      }
      void syncServerJobsRef.current();
    };
    const onOffline = () => {
      if (wantListenRef.current) {
        void persistMeetingAudioRef.current(false);
        closeSocket();
        commitInterim();
        setStatus(
          "네트워크가 끊겼습니다. 녹음은 계속되며, 다시 연결되면 실시간 기록을 재개합니다.",
        );
        scheduleReconnect();
        return;
      }
      if (
        batchBusyRef.current ||
        pendingJobRef.current?.jobName ||
        convertRequestedRef.current
      ) {
        setStatus("네트워크가 끊겼습니다. 다시 연결되면 변환 결과를 서버에서 가져옵니다.");
      } else if (recordedSeconds(pcmChunksRef.current) >= 1) {
        setStatus("네트워크가 끊겼습니다. 녹음은 일시 정지된 상태로 저장됩니다.");
        void persistMeetingAudioRef.current(false);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [closeSocket, commitInterim, requestWakeLock, scheduleReconnect]);

  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState === "visible" && wantListenRef.current) {
        void requestWakeLock();
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    const onPageHide = () => {
      void persistMeetingAudioRef.current(convertRequestedRef.current);
    };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", onPageHide);
      clearPersistTimer();
      void persistMeetingAudioRef.current(convertRequestedRef.current);
      wantListenRef.current = false;
      void releaseWakeLock();
      stopAudioCapture();
      closeSocket();
    };
  }, [clearPersistTimer, closeSocket, releaseWakeLock, requestWakeLock, stopAudioCapture]);

  const batchReady =
    hasRecordedAudio &&
    recordedSeconds(pcmChunksRef.current) >= 1 &&
    !listening &&
    !batchBusy;
  const hasPreviousRecording =
    paused ||
    hasRecordedAudio ||
    hasDownloadableAudio ||
    entries.length > 0 ||
    batchEntries.length > 0;

  return {
    entries,
    batchEntries,
    view,
    setView,
    status,
    listening,
    paused,
    batchBusy,
    hasRecordedAudio,
    hasDownloadableAudio,
    hasPreviousRecording,
    resumeChoiceOpen,
    convertRequested,
    autoSpeaker,
    pinnedSpeaker,
    interim,
    canSaveVault,
    setCanSaveVault,
    savingVault,
    setSavingVault,
    recordedAt,
    title,
    setTitle,
    batchReady,
    pendingJob,
    recoverJobs,
    recoverOpen,
    setRecoverOpen,
    recoverBusy,
    toggleListening,
    continueRecording,
    startNewRecording,
    dismissResumeChoice,
    stopListening,
    runBatchTranscribe,
    resumePendingJob,
    syncServerJobs,
    loadRecoverableJobs,
    importRecoverableJob,
    recoverDetails,
    selectedRecoverJobs,
    setSelectedRecoverJobs,
    toggleRecoverSelection,
    fetchRecoverJobDetail,
    sentRecoverJobs,
    markRecoverJobsSent,
    cycleSpeaker,
    selectSpeakerMode,
    clearLog,
    copyLog,
    downloadAudio,
    setStatus,
  };
}

export type MeetingLogController = ReturnType<typeof useMeetingLog>;
