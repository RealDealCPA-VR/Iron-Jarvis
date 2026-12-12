/*
 * The hidden "Hey Jarvis" listening page (next leaps 37-c, R5.30, D-37.3).
 *
 * desktop/main.js builds ONE hidden window on wake.html while the `wake_word`
 * setting is on (off until the user turns it on) and tells this page whether
 * to listen (`wake:run {run, why}`): paused under Emergency stop, while the
 * PC is locked and on battery below 20%. While told to listen:
 *  1. it opens Iron Jarvis's `/voice/wake` socket FIRST (the address, with the
 *     token, comes from main), and opens the microphone only once Iron Jarvis
 *     answered `{ready: true}`: a socket that refuses (`{paused: "off" |
 *     "emergency_stop"}`) or has no speech model never gets a microphone;
 *  2. it streams 16 kHz mono PCM16, a quarter of a second at a time. The
 *     offline model there knows two phrases only ("hey jarvis" and "not the
 *     phrase"), and says `{wake: true}` when it hears it: this page then tells
 *     main (`wake:heard`), which opens Quick Ask listening;
 *  3. it tells main whether its microphone is really open (`wake:state {mic,
 *     why}`): the tray shows the microphone exactly while it is, and the
 *     battery as it changes (`wake:battery`).
 * Told to pause, or when the socket closes, the microphone closes at once.
 * Nothing here keeps, shows or sends anything else.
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
  //: After a microphone or model that could not open, wait this long before trying again.
  const RETRY_AFTER_MS = 60000;
  //: Why the microphone is closed, in the words main accepts (main.js WAKE_PAGE_WHY).
  const WHY = Object.freeze({ emergency: "emergency_stop", off: "off", noMic: "no-mic", noModel: "no-model", lost: "lost" });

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
   *  `WebSocket`, `getUserMedia(constraints)`, `AudioContext`, and
   *  optionally `getBattery()` and `now()`. */
  function createListener(env) {
    const now = typeof env.now === "function" ? env.now : () => Date.now();
    const st = { want: false, ws: null, stream: null, ctx: null, src: null, proc: null, mic: false, said: null, gen: 0, retryAt: 0 };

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
      if (stream) {
        try {
          stream.getTracks().forEach((t) => t.stop());
        } catch {
          /* already stopped */
        }
      }
      if (ctx) {
        try {
          const c = ctx.close();
          if (c && typeof c.catch === "function") c.catch(() => {});
        } catch {
          /* already closed */
        }
      }
    }

    /** Close the socket and the microphone; say so (with why). */
    function stop(why, retry) {
      st.want = false;
      st.gen += 1;
      if (retry) st.retryAt = now() + RETRY_AFTER_MS;
      const ws = st.ws;
      st.ws = null;
      if (ws) {
        try {
          ws.onclose = null;
          ws.onmessage = null;
          ws.close();
        } catch {
          /* already closed */
        }
      }
      closeMic();
      report(false, why);
    }

    async function openMic(gen, ws) {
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
      let ctx;
      try {
        ctx = new env.AudioContext({ sampleRate: SAMPLE_RATE });
      } catch {
        ctx = new env.AudioContext();
      }
      st.stream = stream;
      st.ctx = ctx;
      try {
        if (typeof ctx.resume === "function") await ctx.resume();
      } catch {
        /* it runs or it does not: the frames say */
      }
      if (gen !== st.gen) {
        closeMic();
        return;
      }
      const src = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(FRAME, 1, 1);
      proc.onaudioprocess = (e) => {
        if (gen !== st.gen || ws.readyState !== 1) return;
        const pcm = floatTo16kPCM(e.inputBuffer.getChannelData(0), ctx.sampleRate);
        if (!pcm.byteLength) return;
        try {
          ws.send(pcm);
        } catch {
          /* socket closing */
        }
      };
      src.connect(proc);
      // A script processor runs only when connected; its output stays silent.
      proc.connect(ctx.destination);
      st.src = src;
      st.proc = proc;
      st.mic = true;
      report(true, "");
    }

    async function start() {
      if (st.want) return; // already listening, or on its way
      if (now() < st.retryAt) return;
      st.want = true;
      const gen = ++st.gen;
      let url = null;
      try {
        url = await env.bridge.address();
      } catch {
        url = null;
      }
      if (gen !== st.gen) return;
      if (typeof url !== "string" || !url) {
        stop(WHY.off);
        return;
      }
      let ws;
      try {
        ws = new env.WebSocket(url);
      } catch {
        stop(WHY.lost, true);
        return;
      }
      ws.binaryType = "arraybuffer";
      st.ws = ws;
      ws.onmessage = (ev) => {
        if (gen !== st.gen) return;
        let m;
        try {
          m = JSON.parse(String(ev.data));
        } catch {
          return;
        }
        if (!m || typeof m !== "object") return;
        if (m.ready === true) {
          if (!st.mic) openMic(gen, ws);
          return;
        }
        if (m.wake === true) {
          if (!st.mic) return;
          try {
            const r = env.bridge.heard();
            if (r && typeof r.catch === "function") r.catch(() => {});
          } catch {
            /* main gone */
          }
          return;
        }
        if (typeof m.paused === "string") {
          stop(m.paused === "emergency_stop" ? WHY.emergency : WHY.off);
          return;
        }
        if (m.error) stop(WHY.noModel, true);
      };
      ws.onclose = () => {
        if (st.ws === ws) stop(WHY.lost);
      };
      ws.onerror = () => {};
    }

    /** main's word: listen now, or pause (the microphone closes at once). */
    function onRun(r) {
      if (r && r.run === true) {
        start();
        return;
      }
      if (st.want || st.mic || st.ws) stop("");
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
      WebSocket: win.WebSocket,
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
