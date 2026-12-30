"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, wsUrl, ApiError } from "@/lib/api";
import { useDaemonEpoch } from "@/lib/daemonEpoch";
import { withFreshGet } from "@/lib/getCoalesce";
import { useSpeechRecognition } from "@/lib/useSpeechRecognition";

/** Resample Float32 mic audio → 16 kHz mono PCM16 (little-endian) for Vosk. A
 *  naive nearest-sample decimation is plenty for speech (Vosk is robust to it);
 *  when the AudioContext already runs at 16 kHz it's a straight conversion. */
function floatTo16kPCM(input: Float32Array, inRate: number): ArrayBuffer {
  let data = input;
  if (inRate !== 16000 && inRate > 0) {
    const ratio = inRate / 16000;
    const outLen = Math.floor(input.length / ratio);
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) out[i] = input[Math.floor(i * ratio)] || 0;
    data = out;
  }
  const pcm = new Int16Array(data.length);
  for (let i = 0; i < data.length; i++) {
    const s = Math.max(-1, Math.min(1, data[i]));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return pcm.buffer;
}

/* -------------------------------------------------------------------------- */
/*  Unified dictation — Web Speech where it works, daemon transcription where  */
/*  it doesn't (the packaged Electron app has no built-in speech service).     */
/* -------------------------------------------------------------------------- */

/**
 * Engine choice, decided once per mount:
 *  - `webspeech`: a real Chrome/Edge — free, streaming, interim results.
 *  - `server`:    Electron (window.ironjarvis present) or any browser without
 *                 the Web Speech API — records mic audio, voice-activity-detects
 *                 utterance ends, and POSTs each clip to /voice/transcribe.
 */
export type DictationEngine = "webspeech" | "server";

interface VoiceStatus {
  available: boolean;
  backend: string | null;
  /** "stream" = bundled offline Vosk over the /voice/stream WebSocket (live
   *  partials); "clip" = record + POST /voice/transcribe. */
  mode?: string;
  hint: string;
}

function isElectron(): boolean {
  return (
    typeof window !== "undefined" &&
    !!(window as unknown as { ironjarvis?: unknown }).ironjarvis
  );
}

function hasWebSpeech(): boolean {
  if (typeof window === "undefined") return false;
  const w = window as unknown as {
    SpeechRecognition?: unknown;
    webkitSpeechRecognition?: unknown;
  };
  return !!(w.SpeechRecognition ?? w.webkitSpeechRecognition);
}

/** Pick the recorder mime the runtime actually supports (Chromium: webm/opus). */
function pickMime(): string {
  if (typeof window === "undefined" || typeof MediaRecorder === "undefined") return "";
  for (const m of ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"]) {
    try {
      if (MediaRecorder.isTypeSupported(m)) return m;
    } catch {
      /* ignore */
    }
  }
  return "";
}

async function blobToB64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(r.error);
    r.onload = () => {
      const url = String(r.result || "");
      resolve(url.slice(url.indexOf(",") + 1)); // strip the data: prefix
    };
    r.readAsDataURL(blob);
  });
}

export interface UseDictation {
  /** Whether dictation can work here at all (engine present + backend ready). */
  supported: boolean;
  /** When !supported: the honest reason / what to connect. */
  reason: string | null;
  engine: DictationEngine | null;
  listening: boolean;
  /** Server engine only: a clip is being transcribed right now. */
  processing: boolean;
  /** Accumulated FINAL transcript across the current listening session. */
  transcript: string;
  /** In-flight words (webspeech only — the server engine has no interim). */
  interim: string;
  error: string | null;
  start: () => void;
  stop: () => void;
  reset: () => void;
}

/** Voice-activity detection tuning for the server engine. */
const VAD = {
  /** RMS (0..1) above which a frame counts as speech. */
  speechRms: 0.02,
  /** ms of continuous silence that finalizes an utterance. */
  silenceMs: 1400,
  /** never let a single clip run longer than this (ms). */
  maxUtteranceMs: 30_000,
  /** ignore clips smaller than this (breath, click) — bytes. */
  minClipBytes: 2_000,
  /** how often we sample the analyser (ms). */
  tickMs: 100,
} as const;

/**
 * One dictation hook for every surface. Same contract as
 * `useSpeechRecognition` (accumulating `transcript`, live `interim`), but it
 * ALSO works inside the packaged desktop app by recording utterances
 * (MediaRecorder + a small RMS voice-activity detector) and transcribing them
 * through the daemon's /voice/transcribe. Availability is checked up front via
 * /voice/status so the mic can be offered — or greyed with a reason — honestly.
 */
/** The chat a dictation is for (v1.502.0): a clip sent to the daemon carries
 *  the chat's Local only switch and its id, so a Local only chat's words are
 *  never sent to a speech service off this network. Other pages pass nothing. */
export interface DictationChat {
  localOnly?: boolean;
  threadId?: string | null;
}

export function useDictation(lang = "en-US", chat?: DictationChat): UseDictation {
  const web = useSpeechRecognition(lang);
  const epoch = useDaemonEpoch();
  // Read at send time, so a switch flipped mid-dictation counts.
  const chatRef = useRef<DictationChat | undefined>(chat);
  chatRef.current = chat;

  const [engine, setEngine] = useState<DictationEngine | null>(null);
  const [serverReady, setServerReady] = useState<boolean | null>(null);
  const [reason, setReason] = useState<string | null>(null);
  const engineRef = useRef<DictationEngine | null>(null);
  engineRef.current = engine;
  const reasonRef = useRef<string | null>(null);
  reasonRef.current = reason;

  // --- server-engine state ------------------------------------------------
  const [listening, setListening] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [interim, setInterim] = useState(""); // live partial words (stream mode)
  const [error, setError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const probeSeqRef = useRef(0);
  const sessionGenRef = useRef(0);
  const resetGenRef = useRef(0);
  const clipInFlightRef = useRef(0);
  const clipNextSeqRef = useRef(0);
  const clipCommitSeqRef = useRef(0);
  const clipPendingRef = useRef<Map<number, string>>(new Map());
  const wantRef = useRef(false);
  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const vadTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // Streaming (Vosk) mode: the WS + the audio graph nodes to tear down.
  const modeRef = useRef<"clip" | "stream">("clip");
  const wsRef = useRef<WebSocket | null>(null);
  const streamConnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const streamConnectCancelRef = useRef<(() => void) | null>(null);
  const procRef = useRef<ScriptProcessorNode | null>(null);
  const srcRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const langRef = useRef(lang);
  langRef.current = lang;

  const probeServer = useCallback(async (): Promise<{
    ready: boolean;
    reason: string | null;
    stale: boolean;
  }> => {
    const seq = ++probeSeqRef.current;
    try {
      const s = await withFreshGet("/voice/status", () => get<VoiceStatus>("/voice/status"));
      if (!mountedRef.current || seq !== probeSeqRef.current) {
        return { ready: false, reason: null, stale: true };
      }
      const nextReason = s.available ? null : s.hint || "No speech-to-text backend connected.";
      reasonRef.current = nextReason;
      setServerReady(s.available);
      modeRef.current = s.mode === "stream" ? "stream" : "clip";
      setReason(nextReason);
      return { ready: s.available, reason: nextReason, stale: false };
    } catch {
      if (!mountedRef.current || seq !== probeSeqRef.current) {
        return { ready: false, reason: null, stale: true };
      }
      const nextReason = "Voice needs Iron Jarvis running, and it isn't responding.";
      reasonRef.current = nextReason;
      setServerReady(false);
      setReason(nextReason);
      return { ready: false, reason: nextReason, stale: false };
    }
  }, []);

  // Decide the engine once on mount; probe the daemon only when we need it.
  useEffect(() => {
    mountedRef.current = true;
    if (!isElectron() && hasWebSpeech()) {
      engineRef.current = "webspeech";
      setEngine("webspeech");
      return () => {
        mountedRef.current = false;
        probeSeqRef.current += 1;
      };
    }
    engineRef.current = "server";
    setEngine("server");
    void probeServer();
    return () => {
      mountedRef.current = false;
      probeSeqRef.current += 1;
    };
  }, [probeServer]);

  // C7-D2: re-probe /voice/status on daemon reconnect/startup/token update so
  // pre-warmed Electron windows never latch serverReady=false permanently.
  const seenEpochRef = useRef(epoch);
  useEffect(() => {
    if (epoch === seenEpochRef.current) return;
    seenEpochRef.current = epoch;
    if (engineRef.current === "server") {
      void probeServer();
    }
  }, [epoch, probeServer]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const onRecover = () => {
      if (engineRef.current === "server") {
        void probeServer();
      }
    };
    window.addEventListener("ij-service-ready", onRecover);
    window.addEventListener("ij-token-changed", onRecover);
    return () => {
      window.removeEventListener("ij-service-ready", onRecover);
      window.removeEventListener("ij-token-changed", onRecover);
    };
  }, [probeServer]);

  const teardown = useCallback(() => {
    wantRef.current = false;
    sessionGenRef.current += 1;
    clipInFlightRef.current = 0;
    clipNextSeqRef.current = 0;
    clipCommitSeqRef.current = 0;
    clipPendingRef.current.clear();
    if (streamConnectTimerRef.current) {
      clearTimeout(streamConnectTimerRef.current);
      streamConnectTimerRef.current = null;
    }
    const cancelConnect = streamConnectCancelRef.current;
    streamConnectCancelRef.current = null;
    cancelConnect?.();
    if (vadTimerRef.current) {
      clearInterval(vadTimerRef.current);
      vadTimerRef.current = null;
    }
    const rec = recorderRef.current;
    recorderRef.current = null;
    if (rec) {
      try {
        rec.onstop = null;
      } catch {
        /* ignore */
      }
      try {
        if (rec.state !== "inactive") rec.stop();
      } catch {
        /* ignore */
      }
    }
    // Streaming (Vosk) mode teardown: signal EOF, close the socket + audio graph.
    const ws = wsRef.current;
    wsRef.current = null;
    try {
      if (ws && ws.readyState === WebSocket.OPEN) ws.send('{"eof":true}');
    } catch {
      /* ignore */
    }
    try {
      ws?.close();
    } catch {
      /* ignore */
    }
    try {
      procRef.current?.disconnect();
    } catch {
      /* ignore */
    }
    procRef.current = null;
    try {
      srcRef.current?.disconnect();
    } catch {
      /* ignore */
    }
    srcRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    audioCtxRef.current?.close().catch(() => undefined);
    audioCtxRef.current = null;
    if (mountedRef.current) {
      setInterim("");
      setListening(false);
      setProcessing(false);
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      teardown();
    };
  }, [teardown]); // unmount cleanup

  /** Transcribe one finished clip through the daemon, appending in utterance order. */
  const transcribeClip = useCallback(async (blob: Blob, mime: string, gen: number) => {
    if (blob.size < VAD.minClipBytes) return;
    if (!mountedRef.current || gen !== sessionGenRef.current) return;
    const myResetGen = resetGenRef.current;
    const clipSeq = clipNextSeqRef.current++;
    clipInFlightRef.current += 1;
    setProcessing(true);
    try {
      const audio_b64 = await blobToB64(blob);
      if (!mountedRef.current || gen !== sessionGenRef.current || myResetGen !== resetGenRef.current) return;
      const res = await post<{ text: string }>("/voice/transcribe", {
        audio_b64,
        mime,
        language: (langRef.current || "").split("-")[0] || "",
        // v1.502.0: the chat's Local only posture (the daemon also reads a
        // saved chat's own switch by its id).
        local_only: chatRef.current?.localOnly === true,
        thread_id: chatRef.current?.threadId || "",
      });
      if (!mountedRef.current || gen !== sessionGenRef.current || myResetGen !== resetGenRef.current) return;
      const text = (res.text || "").trim();
      clipPendingRef.current.set(clipSeq, text);
      const ready: string[] = [];
      while (clipPendingRef.current.has(clipCommitSeqRef.current)) {
        const nextText = clipPendingRef.current.get(clipCommitSeqRef.current) ?? "";
        clipPendingRef.current.delete(clipCommitSeqRef.current);
        clipCommitSeqRef.current += 1;
        if (nextText) ready.push(nextText);
      }
      if (ready.length > 0) {
        const joined = ready.join(" ");
        setTranscript((prev) =>
          prev ? `${prev.replace(/\s+$/, "")} ${joined}` : joined,
        );
      }
    } catch (e) {
      if (!mountedRef.current || gen !== sessionGenRef.current || myResetGen !== resetGenRef.current) return;
      const msg = e instanceof ApiError ? e.message : "transcription failed";
      setError(msg);
      wantRef.current = false; // a broken backend won't heal mid-session
      teardown();
    } finally {
      if (gen === sessionGenRef.current && myResetGen === resetGenRef.current) {
        clipInFlightRef.current = Math.max(0, clipInFlightRef.current - 1);
        if (clipInFlightRef.current === 0 && mountedRef.current) {
          setProcessing(false);
        }
      }
    }
  }, [teardown]);

  /**
   * Record one utterance: MediaRecorder on the shared stream, finalized when
   * the RMS voice-activity detector sees `silenceMs` of quiet after speech
   * (or at `maxUtteranceMs`). Re-arms itself while the user still wants to listen.
   */
  const recordUtterance = useCallback((gen: number) => {
    const stream = streamRef.current;
    const ctx = audioCtxRef.current;
    if (!stream || !ctx || !wantRef.current || gen !== sessionGenRef.current) return;

    const mime = pickMime();
    let recorder: MediaRecorder;
    try {
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch {
      setError("Recording isn't supported here.");
      teardown();
      return;
    }
    recorderRef.current = recorder;
    const chunks: Blob[] = [];
    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size) chunks.push(ev.data);
    };
    recorder.onstop = () => {
      if (!mountedRef.current || gen !== sessionGenRef.current) return;
      const blob = new Blob(chunks, { type: recorder.mimeType || mime || "audio/webm" });
      void transcribeClip(blob, recorder.mimeType || mime || "audio/webm", gen);
      if (wantRef.current && gen === sessionGenRef.current) recordUtterance(gen); // next utterance
    };

    try {
      srcRef.current?.disconnect();
    } catch {
      /* ignore */
    }
    const source = ctx.createMediaStreamSource(stream);
    srcRef.current = source;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    source.connect(analyser);
    const buf = new Uint8Array(analyser.fftSize);

    const startedAt = Date.now();
    let lastSpeechAt = 0;
    let heardSpeech = false;

    if (vadTimerRef.current) clearInterval(vadTimerRef.current);
    vadTimerRef.current = setInterval(() => {
      if (!wantRef.current || gen !== sessionGenRef.current || recorder.state === "inactive") return;
      analyser.getByteTimeDomainData(buf);
      let sum = 0;
      for (let i = 0; i < buf.length; i++) {
        const d = (buf[i] - 128) / 128;
        sum += d * d;
      }
      const rms = Math.sqrt(sum / buf.length);
      const now = Date.now();
      if (rms >= VAD.speechRms) {
        heardSpeech = true;
        lastSpeechAt = now;
      }
      const quietLongEnough =
        heardSpeech && lastSpeechAt > 0 && now - lastSpeechAt >= VAD.silenceMs;
      const tooLong = now - startedAt >= VAD.maxUtteranceMs;
      if (quietLongEnough || (tooLong && heardSpeech)) {
        if (vadTimerRef.current) {
          clearInterval(vadTimerRef.current);
          vadTimerRef.current = null;
        }
        try {
          source.disconnect();
        } catch {
          /* ignore */
        }
        if (srcRef.current === source) srcRef.current = null;
        try {
          recorder.stop(); // onstop → transcribe + re-arm
        } catch {
          /* ignore */
        }
      } else if (tooLong) {
        // 30s of pure silence — drop the clip, restart the utterance window.
        if (vadTimerRef.current) {
          clearInterval(vadTimerRef.current);
          vadTimerRef.current = null;
        }
        try {
          source.disconnect();
        } catch {
          /* ignore */
        }
        if (srcRef.current === source) srcRef.current = null;
        recorder.onstop = () => {
          if (wantRef.current && gen === sessionGenRef.current) recordUtterance(gen);
        };
        try {
          recorder.stop();
        } catch {
          /* ignore */
        }
      }
    }, VAD.tickMs);

    try {
      recorder.start();
    } catch {
      setError("Couldn't start recording.");
      teardown();
    }
  }, [teardown, transcribeClip]);

  /**
   * STREAM mode (bundled offline Vosk): open /voice/stream, capture the mic as
   * 16 kHz mono PCM16 via a ScriptProcessor, and push frames over the socket.
   * Live `{partial}` fills `interim`; `{text, final}` at each pause commits into
   * `transcript` — the same real-time feel as the browser engine, fully offline.
   */
  const startStream = useCallback(async () => {
    if (wantRef.current) return;
    const gen = ++sessionGenRef.current;
    setError(null);
    wantRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      });
      if (!mountedRef.current || !wantRef.current || gen !== sessionGenRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      streamRef.current = stream;
      type AC = typeof AudioContext;
      const Ctor: AC | undefined =
        (window as unknown as { AudioContext?: AC; webkitAudioContext?: AC }).AudioContext ??
        (window as unknown as { webkitAudioContext?: AC }).webkitAudioContext;
      if (!Ctor) throw new Error("no AudioContext");
      // Ask for 16 kHz so the mic is resampled for us; fall back to the default
      // rate (floatTo16kPCM then downsamples).
      let ctx: AudioContext;
      try {
        ctx = new Ctor({ sampleRate: 16000 });
      } catch {
        ctx = new Ctor();
      }
      audioCtxRef.current = ctx;

      const ws = new WebSocket(wsUrl("/voice/stream"));
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;
      ws.onmessage = (ev) => {
        if (!mountedRef.current || gen !== sessionGenRef.current) return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(String(ev.data));
        } catch {
          return;
        }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return;
        const msg = parsed as { partial?: string; text?: string; error?: string };
        if (msg.error) {
          setError(typeof msg.error === "string" ? msg.error : String(msg.error));
          wantRef.current = false;
          teardown();
          return;
        }
        if (typeof msg.partial === "string") {
          setInterim(msg.partial);
          return;
        }
        if (msg.text) {
          const t = String(msg.text).trim();
          if (t) setTranscript((prev) => (prev ? `${prev.replace(/\s+$/, "")} ${t}` : t));
          setInterim("");
        }
      };
      ws.onerror = () => {
        if (!mountedRef.current || gen !== sessionGenRef.current) return;
        setError("Voice stream error. Is Iron Jarvis running?");
      };
      // v1.226.0: a SERVER-side close (bad frame, daemon restart) used to leave
      // the mic on and the button "listening" forever — nothing tore down.
      // Our own teardown nulls wsRef before closing, so that path is skipped.
      ws.onclose = () => {
        if (!mountedRef.current || gen !== sessionGenRef.current) return;
        if (wsRef.current !== ws) return;
        if (wantRef.current) {
          setError("Voice stream closed");
          teardown();
        }
      };

      // Wait for the socket to open (with a timeout) before wiring audio.
      await new Promise<void>((resolve, reject) => {
        let settled = false;
        const finish = (cb: () => void) => {
          if (settled) return;
          settled = true;
          if (streamConnectTimerRef.current) {
            clearTimeout(streamConnectTimerRef.current);
            streamConnectTimerRef.current = null;
          }
          streamConnectCancelRef.current = null;
          cb();
        };
        streamConnectCancelRef.current = () => finish(resolve);
        streamConnectTimerRef.current = setTimeout(
          () => finish(() => reject(new Error("voice stream timeout"))),
          5000,
        );
        ws.addEventListener("open", () => finish(resolve), { once: true });
        ws.addEventListener("error", () => finish(() => reject(new Error("voice stream failed"))), { once: true });
        ws.addEventListener("close", () => finish(() => reject(new Error("voice stream closed"))), { once: true });
      });
      if (!mountedRef.current || !wantRef.current || gen !== sessionGenRef.current) {
        try {
          ws.close();
        } catch {
          /* ignore */
        }
        return;
      }

      const src = ctx.createMediaStreamSource(stream);
      srcRef.current = src;
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      procRef.current = proc;
      proc.onaudioprocess = (e) => {
        if (!wantRef.current || gen !== sessionGenRef.current || ws.readyState !== WebSocket.OPEN) return;
        const pcm = floatTo16kPCM(e.inputBuffer.getChannelData(0), ctx.sampleRate);
        if (pcm.byteLength) {
          try {
            ws.send(pcm);
          } catch {
            /* socket closing */
          }
        }
      };
      src.connect(proc);
      // ScriptProcessor needs a destination to fire; its output buffer is left
      // silent (we never copy input→output), so nothing is heard — no echo.
      proc.connect(ctx.destination);
      setListening(true);
    } catch (e) {
      if (!mountedRef.current || gen !== sessionGenRef.current) return;
      wantRef.current = false;
      const name = (e as { name?: string })?.name;
      setError(
        name === "NotAllowedError"
          ? "Microphone permission denied. Allow mic access and try again."
          : name === "NotFoundError"
            ? "No microphone found. Check Windows Settings → Privacy → Microphone."
            : "Couldn't start offline voice.",
      );
      teardown();
    }
  }, [teardown]);

  const startServer = useCallback(async () => {
    if (wantRef.current) return;
    const gen = ++sessionGenRef.current;
    clipInFlightRef.current = 0;
    clipNextSeqRef.current = 0;
    clipCommitSeqRef.current = 0;
    clipPendingRef.current.clear();
    setError(null);
    wantRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!mountedRef.current || !wantRef.current || gen !== sessionGenRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      streamRef.current = stream;
      type AC = typeof AudioContext;
      const Ctor: AC | undefined =
        (window as unknown as { AudioContext?: AC; webkitAudioContext?: AC }).AudioContext ??
        (window as unknown as { webkitAudioContext?: AC }).webkitAudioContext;
      if (!Ctor) throw new Error("no AudioContext");
      audioCtxRef.current = new Ctor();
      setListening(true);
      recordUtterance(gen);
    } catch (e) {
      if (!mountedRef.current || gen !== sessionGenRef.current) return;
      wantRef.current = false;
      const name = (e as { name?: string })?.name;
      setError(
        name === "NotAllowedError"
          ? "Microphone permission denied. Allow mic access and try again."
          : name === "NotFoundError"
            ? "No microphone found. Check Windows Settings → Privacy → Microphone."
            : "Couldn't open the microphone.",
      );
      teardown();
    }
  }, [recordUtterance, teardown]);

  // --- unified surface ------------------------------------------------------

  const start = useCallback(() => {
    if (engine === "webspeech") {
      web.start();
      return;
    }
    if (engine === "server" && serverReady) {
      void (modeRef.current === "stream" ? startStream() : startServer());
      return;
    }
    if (engine === "server") {
      const gen = ++sessionGenRef.current;
      void probeServer().then((res) => {
        if (!mountedRef.current || gen !== sessionGenRef.current || res.stale) return;
        if (res.ready) {
          void (modeRef.current === "stream" ? startStream() : startServer());
        } else {
          setError(res.reason || "Voice backend not connected.");
        }
      });
    }
  }, [engine, probeServer, serverReady, startServer, startStream, web]);

  const stop = useCallback(() => {
    if (engine === "webspeech") web.stop();
    else teardown();
  }, [engine, teardown, web]);

  const reset = useCallback(() => {
    if (engine === "webspeech") web.reset();
    resetGenRef.current += 1;
    clipInFlightRef.current = 0;
    clipNextSeqRef.current = 0;
    clipCommitSeqRef.current = 0;
    clipPendingRef.current.clear();
    setTranscript("");
    setInterim("");
    setError(null);
    setProcessing(false);
  }, [engine, web]);

  if (engine === "webspeech") {
    return {
      supported: web.supported,
      reason: web.supported ? null : "Voice input needs Chrome/Edge.",
      engine,
      listening: web.listening,
      processing: false,
      transcript: web.transcript,
      interim: web.interim,
      error: web.error,
      start,
      stop,
      reset,
    };
  }
  return {
    supported: engine === "server" && serverReady === true,
    reason:
      engine === "server" && serverReady === false
        ? reason
        : engine === null || serverReady === null
          ? null // still deciding — callers treat as "not yet supported"
          : reason,
    engine,
    listening,
    processing,
    transcript,
    interim, // populated in stream (Vosk) mode; "" in clip mode
    error,
    start,
    stop,
    reset,
  };
}
