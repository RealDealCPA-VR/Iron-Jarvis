/*
 * The hidden "Hey Jarvis" listening page (next leaps 37-c, R5.30, D-37.3).
 *
 * desktop/main.js builds ONE hidden window on wake.html while the `wake_word`
 * setting is on (off until the user turns it on). This page holds only the
 * MICROPHONE: main holds Iron Jarvis's `/voice/wake` socket, and tells this
 * page to listen (`wake:run {run: true}`) only once that socket is ready and
 * nothing pauses it (Emergency stop, the PC locked, on battery below 20%).
 * While told to listen:
 *  1. it opens the microphone and hands main 16 kHz mono PCM16, a quarter of
 *     a second at a time (`wake:frame`); main passes it on, and the offline
 *     model there knows two phrases only ("hey jarvis" and "not the phrase");
 *  2. it tells main whether its microphone is really open (`wake:state {mic,
 *     why}`): the tray shows the microphone exactly while it is, and the
 *     battery as it changes (`wake:battery`).
 * Told to pause, the microphone closes at once. This page reaches nothing
 * over the network (its CSP allows nothing) and never sees the token.
 *
 * Shaped so the node pins load it as a module (tests/test_leap37c_wake_word.py
 * runs `createListener` against stand-ins); in the window it boots itself.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module && module.exports) module.exports = api;
  else if (root && root.wake) api.boot(root);
})(typeof window !== "undefined" ? window : this, function () {
  const SAMPLE_RATE = 16000;
  const FRAME = 4096;
  //: After a microphone that could not open, wait this long before trying again.
  const RETRY_AFTER_MS = 60000;
  //: Why the microphone is closed, in the words main accepts (main.js WAKE_PAGE_WHY).
  const WHY = Object.freeze({ noMic: "no-mic" });

  /** Float32 microphone audio to 16 kHz mono PCM16 (little-endian), as the
   *  chat's offline dictation sends it (dashboard/lib/useDictation). */
  function floatTo16kPCM(input, inRate) {
    let data = input;
    if (inRate !== SAMPLE_RATE && inRate > 0) {
      const ratio = inRate / SAMPLE_RATE;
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

  /** The listener, against what it needs: `bridge` (the preload's `wake`),
   *  `getUserMedia(constraints)`, `AudioContext`, and optionally
   *  `getBattery()` and `now()`. */
  function createListener(env) {
    const now = typeof env.now === "function" ? env.now : () => Date.now();
    const st = { want: false, stream: null, ctx: null, src: null, proc: null, mic: false, said: null, gen: 0, retryAt: 0 };
    const closed = new WeakSet();

    function report(mic, why) {
      const key = `${mic}|${why || ""}`;
      if (st.said === key) return;
      st.said = key;
      try {
        const r = env.bridge.state({ mic, why: why || "" });
        if (r && typeof r.catch === "function") r.catch(() => {});
      } catch {
        /* main gone */
      }
    }

    function closeMic() {
      const { stream, ctx, src, proc } = st;
      st.stream = null;
      st.ctx = null;
      st.src = null;
      st.proc = null;
      st.mic = false;
      if (proc) {
        try {
          proc.onaudioprocess = null;
          proc.disconnect();
        } catch {
          /* already gone */
        }
      }
      if (src) {
        try {
          src.disconnect();
        } catch {
          /* already gone */
        }
      }
      if (stream && !closed.has(stream)) {
        closed.add(stream);
        try {
          stream.getTracks().forEach((t) => t.stop());
        } catch {
          /* already stopped */
        }
      }
      if (ctx && !closed.has(ctx)) {
        closed.add(ctx);
        try {
          const c = ctx.close();
          if (c && typeof c.catch === "function") c.catch(() => {});
        } catch {
          /* already closed */
        }
      }
    }

    /** Close the microphone; say so (with why). */
    function stop(why, retry) {
      st.want = false;
      st.gen += 1;
      if (retry) st.retryAt = now() + RETRY_AFTER_MS;
      closeMic();
      report(false, why);
    }

    async function start() {
      if (st.want) return; // already listening, or on its way
      if (now() < st.retryAt) return;
      st.want = true;
      const gen = ++st.gen;
      let stream;
      try {
        stream = await env.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
      } catch {
        if (gen === st.gen) stop(WHY.noMic, true);
        return;
      }
      if (gen !== st.gen || !st.want) {
        try {
          stream.getTracks().forEach((t) => t.stop());
        } catch {
          /* already stopped */
        }
        return;
      }
      let ctx = null;
      let src = null;
      let proc = null;
      const cleanupLocal = () => {
        if (proc && st.proc !== proc) {
          try {
            proc.onaudioprocess = null;
            proc.disconnect();
          } catch {
            /* already gone */
          }
        }
        if (src && st.src !== src) {
          try {
            src.disconnect();
          } catch {
            /* already gone */
          }
        }
        if (stream && st.stream !== stream && !closed.has(stream)) {
          closed.add(stream);
          try {
            stream.getTracks().forEach((t) => t.stop());
          } catch {
            /* already stopped */
          }
        }
        if (ctx && st.ctx !== ctx && !closed.has(ctx)) {
          closed.add(ctx);
          try {
            const c = ctx.close();
            if (c && typeof c.catch === "function") c.catch(() => {});
          } catch {
            /* already closed */
          }
        }
      };
      try {
        st.stream = stream;
        try {
          ctx = new env.AudioContext({ sampleRate: SAMPLE_RATE });
        } catch {
          ctx = new env.AudioContext();
        }
        st.ctx = ctx;
        try {
          if (typeof ctx.resume === "function") await ctx.resume();
        } catch {
          /* it runs or it does not: the frames say */
        }
        if (gen !== st.gen || !st.want) {
          cleanupLocal();
          if (gen === st.gen || st.stream === stream || st.ctx === ctx) {
            closeMic();
          }
          return;
        }
        src = ctx.createMediaStreamSource(stream);
        st.src = src;
        proc = ctx.createScriptProcessor(FRAME, 1, 1);
        st.proc = proc;
        proc.onaudioprocess = (e) => {
          if (gen !== st.gen) return;
          const pcm = floatTo16kPCM(e.inputBuffer.getChannelData(0), ctx.sampleRate);
          if (!pcm.byteLength) return;
          try {
            env.bridge.frame(pcm);
          } catch {
            /* main gone */
          }
        };
        src.connect(proc);
        // A script processor runs only when connected; its output stays silent.
        proc.connect(ctx.destination);
        st.mic = true;
        report(true, "");
      } catch {
        cleanupLocal();
        if (gen === st.gen) {
          stop(WHY.noMic, true);
        } else if (st.stream === stream || st.ctx === ctx) {
          closeMic();
        }
      }
    }

    /** main's word: listen now (its socket to Iron Jarvis is ready), or pause
     *  (the microphone closes at once). */
    function onRun(r) {
      if (r && r.run === true) {
        start();
        return;
      }
      if (st.want || st.mic) stop("");
    }

    async function watchBattery() {
      if (typeof env.getBattery !== "function") return false;
      try {
        const b = await env.getBattery();
        const send = () => {
          try {
            const r = env.bridge.battery({ charging: b.charging !== false, level: Number(b.level) });
            if (r && typeof r.catch === "function") r.catch(() => {});
          } catch {
            /* main gone */
          }
        };
        send();
        b.addEventListener("chargingchange", send);
        b.addEventListener("levelchange", send);
        return true;
      } catch {
        return false; /* no battery to read: never paused for one */
      }
    }

    return { onRun, start, stop, watchBattery, state: st };
  }

  function boot(win) {
    const listener = createListener({
      bridge: win.wake,
      getUserMedia: (c) => win.navigator.mediaDevices.getUserMedia(c),
      AudioContext: win.AudioContext || win.webkitAudioContext,
      getBattery: win.navigator.getBattery ? () => win.navigator.getBattery() : null,
    });
    win.wake.onRun((r) => listener.onRun(r));
    listener.watchBattery();
    win.addEventListener("beforeunload", () => listener.stop(""));
    return listener;
  }

  return { SAMPLE_RATE, RETRY_AFTER_MS, WHY, floatTo16kPCM, createListener, boot };
});
