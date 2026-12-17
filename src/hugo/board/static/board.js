// The Hub's only script, served from this PC. It talks only to this board: it applies the
// appearance kept in this browser, remembers the Money tab's account in this browser, draws
// Hugo, and runs a call on Ask Hugo, which sends each recorded question to this board alone.
"use strict";

(() => {
  const KEY = "hub-theme";
  const THEMES = ["dark", "light", "system"];
  const root = document.documentElement;

  const stored = () => {
    try {
      const value = localStorage.getItem(KEY);
      return THEMES.includes(value) ? value : "dark";
    } catch {
      return "dark";
    }
  };
  // Runs in <head>, before the page paints, so a light page never flashes dark.
  root.dataset.theme = stored();

  const listeners = [];
  const setTheme = (theme, save) => {
    root.dataset.theme = theme;
    if (save) {
      try {
        localStorage.setItem(KEY, theme);
      } catch {
        // A browser that keeps nothing still switches for this page.
      }
    }
    document.querySelectorAll("[data-theme]").forEach((option) => {
      if (option === root) return;
      const on = option.dataset.theme === theme;
      option.classList.toggle("on", on);
      option.setAttribute("aria-pressed", String(on));
    });
    listeners.forEach((fn) => fn());
  };

  // The Money tab's account picker. The choice lives in the URL (`?account=`), which the
  // server reads, and in this browser, so /money opens on the account picked last.
  const PICK = "hub-money-account";
  const remembered = () => {
    try {
      return localStorage.getItem(PICK);
    } catch {
      return null;
    }
  };
  const remember = (value) => {
    try {
      localStorage.setItem(PICK, value);
    } catch {
      // A browser that keeps nothing still shows the account in the URL.
    }
  };
  // Runs in <head>, before the page paints, so the remembered account shows without a flash.
  if (location.pathname === "/money" && !new URLSearchParams(location.search).has("account")) {
    const last = remembered();
    if (last && last !== "all" && /^[0-9]+$/.test(last)) {
      location.replace(`/money?account=${last}`);
    }
  }
  const wirePicker = (select) => {
    remember(select.value);
    select.addEventListener("change", () => {
      remember(select.value);
      select.form.requestSubmit();
    });
  };

  // Hugo: a wire sphere with two eyes. Filled marks on the orbit are events the worker is
  // running, rings are things waiting on the owner; both counts come from the page, which
  // code read from state.db. The sphere turns only while something is running, or while a
  // call is on: `data-call` (set by `followCall`) slows it to listen, speeds it up to think,
  // and moves its eyes as it hears and speaks.
  const drawHugo = (canvas) => {
    const cx = canvas.getContext("2d");
    if (!cx) return;
    const W = canvas.width, H = canvas.height, S = 150;
    const running = Math.max(0, parseInt(canvas.dataset.running, 10) || 0);
    const waiting = Math.max(0, parseInt(canvas.dataset.waiting, 10) || 0);
    const v = [], e = [], la = 6, lo = 12;
    for (let i = 1; i < la; i++) {
      const t = (Math.PI * i) / la;
      for (let j = 0; j < lo; j++) {
        const p = (2 * Math.PI * j) / lo;
        v.push([Math.sin(t) * Math.cos(p), Math.cos(t), Math.sin(t) * Math.sin(p)]);
      }
    }
    for (let i = 0; i < la - 1; i++) {
      for (let j = 0; j < lo; j++) {
        const a = i * lo + j;
        e.push([a, i * lo + ((j + 1) % lo)]);
        if (i < la - 2) e.push([a, a + lo]);
      }
    }
    const proj = ([x, y, z], a) => {
      const c = Math.cos(a), s = Math.sin(a), t = 0.35;
      const X = x * c + z * s;
      let Z = -x * s + z * c;
      const Y = y * Math.cos(t) - Z * Math.sin(t);
      Z = y * Math.sin(t) + Z * Math.cos(t);
      const k = 3.2 / (3.2 + Z);
      return [W / 2 + X * S * k, H / 2 + Y * S * k, Z];
    };
    const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();
    const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(",");
    let ang = 0.6;
    const SPIN = { listening: 0.002, hearing: 0.002, thinking: 0.008, speaking: 0.002 };
    const spin = () => SPIN[canvas.dataset.call] ?? (running > 0 ? 0.004 : 0);
    // Eye height: wider while hearing, narrowed in thought, and moving while speaking.
    const eyes = () => {
      const call = canvas.dataset.call;
      if (call === "hearing") return 34;
      if (call === "thinking") return 18;
      if (call === "speaking") return 16 + 12 * Math.abs(Math.sin(performance.now() / 140));
      return 28;
    };
    const draw = () => {
      const ac = css("--accent"), ey = css("--eyes"), mk = css("--mark");
      cx.clearRect(0, 0, W, H);
      const busy = canvas.dataset.call === "thinking" ? Math.max(running, 1) : running;
      const n = Math.min(busy + waiting, 24), marks = [];
      for (let i = 0; i < n; i++) {
        const a = ang * 0.6 + (i * 2 * Math.PI) / n;
        marks.push({
          x: W / 2 + Math.cos(a) * 400,
          y: H / 2 + 40 + Math.sin(a) * 110,
          front: Math.sin(a) > 0,
          run: i < busy,
        });
      }
      const mark = (m) => {
        cx.beginPath();
        cx.arc(m.x, m.y, 7, 0, 7);
        cx.lineWidth = 2;
        if (m.run) {
          cx.fillStyle = ac;
          cx.fill();
        } else {
          cx.strokeStyle = mk;
          cx.stroke();
        }
      };
      marks.filter((m) => !m.front).forEach(mark);
      const P = v.map((p) => proj(p, ang));
      for (const [i, j] of e) {
        const z = (P[i][2] + P[j][2]) / 2;
        cx.strokeStyle = `rgba(${rgb(ac)},${(0.55 - z * 0.3).toFixed(2)})`;
        cx.lineWidth = 2;
        cx.beginPath();
        cx.moveTo(P[i][0], P[i][1]);
        cx.lineTo(P[j][0], P[j][1]);
        cx.stroke();
      }
      cx.fillStyle = ac;
      for (const p of P) {
        cx.beginPath();
        cx.arc(p[0], p[1], 2.5, 0, 7);
        cx.fill();
      }
      cx.fillStyle = ey;
      const h = eyes();
      for (const dx of [-22, 22]) {
        cx.beginPath();
        cx.roundRect(W / 2 + dx - 6, H / 2 - h / 2, 12, h, 6);
        cx.fill();
      }
      marks.filter((m) => m.front).forEach(mark);
    };
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    const tick = () => {
      if (!canvas.isConnected) return; // a call swapped this conversation out
      ang += spin();
      draw();
      frame = requestAnimationFrame(tick);
    };
    const start = () => {
      cancelAnimationFrame(frame);
      frame = 0;
      const turning = spin() > 0 && !reduced.matches;
      canvas.dataset.turning = String(turning);
      if (turning) frame = requestAnimationFrame(tick);
      else draw();
    };
    canvas.hugoRestart = start;
    reduced.addEventListener("change", start);
    listeners.push(draw);
    matchMedia("(prefers-color-scheme: light)").addEventListener("change", draw);
    start();
  };

  // A call with Hugo on Ask Hugo. One question at a time: the microphone is recorded until a
  // pause, and the recording goes to this board, which turns it into an ordinary question.
  // Hugo's reply plays from this board, then the call listens again; it never listens while
  // Hugo speaks. Holding the phone button instead records one question until it is let go.
  // Nothing is kept in this browser, and a call can only ask.
  const WORDS = {
    listening: ["Listening", "Ask a question, then pause"],
    hearing: ["Hearing you", "Pause when you are done"],
    thinking: ["Thinking", "Working on your question"],
    speaking: ["Speaking", "I listen again when I'm done"],
    ended: ["Call ended", ""],
  };
  // What the sphere's caption says while a call is on; the page's own words come back after.
  const STAGE = {
    listening: "listening",
    hearing: "hearing you",
    thinking: "thinking about your question",
    speaking: "speaking",
  };
  const followCall = (state) => {
    const canvas = document.getElementById("hugo");
    const caption = document.getElementById("hugo-state");
    if (!canvas || !caption) return;
    caption.dataset.words ??= caption.textContent;
    const words = STAGE[state] ?? caption.dataset.words;
    caption.textContent = words;
    canvas.setAttribute("aria-label", `Hugo, ${words}`);
    if (STAGE[state]) canvas.dataset.call = state;
    else delete canvas.dataset.call;
    canvas.hugoRestart?.();
  };
  const TYPES = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus", "audio/webm"];
  const TICK = 50, SILENCE = 900, MIN_SPEECH = 250, MAX_TURN = 20000, MAX_QUIET = 10000;
  const HOLD = 350, POLL = 700, GIVE_UP = 180000;
  const pause = (ms) => new Promise((done) => setTimeout(done, ms));

  const wireCall = (button) => {
    const composer = button.closest(".composer");
    const bar = document.getElementById("callbar");
    const word = document.getElementById("call-word");
    const hint = document.getElementById("call-hint");
    const level = document.getElementById("call-level");
    const hangup = document.getElementById("hangup");
    const hangupWord = hangup.querySelector("span");
    const input = composer.querySelector('input[name="text"]');
    const csrf = composer.querySelector('input[name="csrf"]').value;
    const player = new Audio();
    let mode = null; // "call", "hold", or null
    let turn = 0; // bumped on every start and hang-up, so a stale step stops itself
    let stream = null, audio = null, meter = null, recorder = null, chunks = [];
    let timer = 0, holdTimer = 0, skipClick = false, released = false;
    let started = 0, firstLoud = 0, lastLoud = 0, loudMs = 0, floor = 0.01;

    const show = (state, text) => {
      bar.dataset.state = state;
      word.textContent = WORDS[state][0];
      hint.textContent = text ?? WORDS[state][1];
      if (state !== "listening" && state !== "hearing") level.className = "level";
      followCall(state);
    };
    const openBar = () => {
      bar.hidden = false;
      composer.classList.add("in-call");
      hangupWord.textContent = "Hang up";
    };
    const closeBar = () => {
      bar.hidden = true;
      bar.dataset.state = "idle";
      followCall(null);
      composer.classList.remove("in-call");
      button.classList.remove("held");
      input.placeholder = "Ask Hugo";
    };

    const release = () => {
      clearInterval(timer);
      timer = 0;
      if (recorder && recorder.state !== "inactive") {
        recorder.onstop = null;
        recorder.stop();
      }
      recorder = null;
      chunks = [];
      if (stream) stream.getTracks().forEach((track) => track.stop());
      stream = null;
      if (audio) audio.close().catch(() => {});
      audio = meter = null;
    };
    const end = (why) => {
      turn += 1;
      mode = null;
      release();
      player.pause();
      player.removeAttribute("src");
      if (why) {
        openBar();
        show("ended", why);
        hangupWord.textContent = "Close";
      } else {
        closeBar();
      }
    };

    const openMic = async () => {
      if (!navigator.mediaDevices || !window.MediaRecorder) {
        throw new Error("This browser cannot record here: open The Hub on this PC, or over HTTPS.");
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
      } catch {
        throw new Error("Allow the microphone for The Hub to call Hugo.");
      }
      audio = new AudioContext();
      audio.resume().catch(() => {});
      meter = audio.createAnalyser();
      meter.fftSize = 1024;
      audio.createMediaStreamSource(stream).connect(meter);
    };
    const record = () => {
      const type = TYPES.find((t) => MediaRecorder.isTypeSupported(t));
      recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      chunks = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size) chunks.push(e.data);
      };
      recorder.start();
      started = performance.now();
      firstLoud = lastLoud = loudMs = 0;
    };
    const stopRecording = () =>
      new Promise((done) => {
        const r = recorder;
        r.onstop = () => done(new Blob(chunks, { type: r.mimeType || "audio/webm" }));
        r.stop();
      });

    // How loud the microphone is, against a floor that follows the room's own noise.
    const loudness = () => {
      const samples = new Float32Array(meter.fftSize);
      meter.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const x of samples) sum += x * x;
      return Math.sqrt(sum / samples.length);
    };
    const tick = () => {
      if (!meter || !recorder) return;
      const now = performance.now();
      const rms = loudness();
      const gate = Math.max(0.012, floor * 3);
      const loud = rms > gate;
      if (!loud) floor = floor * 0.95 + rms * 0.05;
      level.className = `level lv${Math.min(5, Math.floor((rms / gate) * 2))}`;
      if (mode !== "call") {
        if (now - started > MAX_TURN) letGo();
        return;
      }
      if (loud) {
        if (!firstLoud) firstLoud = now;
        lastLoud = now;
        loudMs += TICK;
        if (loudMs >= MIN_SPEECH && bar.dataset.state === "listening") show("hearing");
      }
      if (firstLoud && now - lastLoud > SILENCE) {
        if (loudMs >= MIN_SPEECH) {
          send();
          return;
        }
        firstLoud = loudMs = 0; // a click or a cough, not a question
        show("listening");
      }
      if (firstLoud && now - started > MAX_TURN) send();
      else if (!firstLoud && now - started > MAX_QUIET) {
        recorder.onstop = null; // nothing was said: drop the quiet and start over
        recorder.stop();
        record();
      }
    };
    const listen = () => {
      show("listening");
      record();
      timer = setInterval(tick, TICK);
    };

    const play = (url, mine) =>
      new Promise((done) => {
        const finish = () => {
          player.onended = player.onerror = player.onplaying = null;
          done();
        };
        player.onplaying = () => {
          if (mine === turn) show("speaking");
        };
        player.onended = player.onerror = finish;
        player.src = url;
        player.play().catch(finish);
      });
    // The conversation as the board draws it at /ask?id=N, put in place of this one.
    const swap = async (id, mine) => {
      const page = await fetch(`/ask?id=${id}`, { credentials: "same-origin" });
      if (!page.ok || mine !== turn) return;
      const fresh = new DOMParser().parseFromString(await page.text(), "text/html");
      const convo = document.querySelector(".convo");
      const parts = [...(fresh.querySelector(".convo")?.children ?? [])].filter(
        (part) => !part.classList.contains("composer"),
      );
      [...convo.children].forEach((part) => {
        if (!part.classList.contains("composer")) part.remove();
      });
      parts.forEach((part) => convo.insertBefore(document.adoptNode(part), composer));
      // The conversation this page asks in, as the board drew it now.
      const form = composer.querySelector("form.input");
      const freshForm = fresh.querySelector("form.input");
      if (form && freshForm) {
        form.dataset.conversation = freshForm.dataset.conversation;
        form.querySelector('input[name="conversation"]')?.remove();
        const kept = freshForm.querySelector('input[name="conversation"]');
        if (kept) form.prepend(document.adoptNode(kept));
      }
      history.replaceState(null, "", `/ask?id=${id}`);
      const canvas = document.getElementById("hugo");
      if (canvas) drawHugo(canvas);
      followCall(bar.dataset.state);
      toNewest(convo);
    };
    const answered = async (id, mine) => {
      const until = performance.now() + GIVE_UP;
      while (mine === turn && performance.now() < until) {
        const r = await fetch(`/ask/voice/status?id=${id}`, { credentials: "same-origin" });
        if (r.ok && (await r.json()).status !== "pending") return;
        await pause(POLL);
      }
    };
    // The microphone is open again only to listen: see send.
    const next = async (mine) => {
      if (mine !== turn) return;
      if (mode !== "call") {
        end();
        return;
      }
      try {
        await openMic();
      } catch (err) {
        if (mine === turn) end(err.message);
        return;
      }
      if (mine !== turn) {
        release();
        return;
      }
      listen();
    };
    const send = async () => {
      const mine = turn;
      clearInterval(timer);
      timer = 0;
      openBar();
      show("thinking", "Turning that into words");
      const clip = await stopRecording();
      recorder = null;
      // The microphone is let go before Hugo speaks: while a page records, a phone plays
      // everything through its call audio (echo cancelling, narrow band, quieter), which
      // muffles the reply. A call opens it again to listen (next).
      release();
      try {
        // The question joins the conversation on screen.
        const here = composer.querySelector("form.input")?.dataset.conversation ?? "";
        const into = here ? `?c=${encodeURIComponent(here)}` : "";
        const r = await fetch(`/ask/voice${into}`, {
          method: "POST",
          body: clip,
          credentials: "same-origin",
          headers: { "Content-Type": clip.type, "X-Hugo-CSRF": csrf },
        });
        const said = await r.json();
        if (mine !== turn) return;
        if (!r.ok) {
          end(said.error || "The board could not take that recording.");
          return;
        }
        if (said.say) {
          show("thinking", said.error);
          await play(`/ask/voice/reply?say=${said.say}`, mine);
        } else {
          show("thinking");
          await swap(said.id, mine);
          await answered(said.id, mine);
          if (mine !== turn) return;
          await swap(said.id, mine);
          await play(`/ask/voice/reply?id=${said.id}`, mine);
        }
      } catch {
        if (mine === turn) end("The board did not answer. Check that it is running.");
        return;
      }
      next(mine);
    };

    const begin = async (how) => {
      end();
      mode = how;
      const mine = turn;
      if (how === "hold") {
        button.classList.add("held");
        input.placeholder = "Listening: let go to ask";
      }
      try {
        await openMic();
      } catch (err) {
        if (mine === turn) end(err.message);
        return;
      }
      if (mine !== turn) {
        release();
        return;
      }
      if (how === "call") {
        openBar();
        listen();
      } else {
        record();
        timer = setInterval(tick, TICK);
        if (released) send();
      }
    };

    // Played inside the press itself, so a phone lets the replies play later in the call.
    const prime = () => {
      player.src = "/ask/voice/hush";
      player.play().catch(() => {});
    };
    button.addEventListener("pointerdown", () => {
      if (mode) return;
      prime();
      released = false;
      holdTimer = setTimeout(() => {
        holdTimer = 0;
        skipClick = true;
        begin("hold");
      }, HOLD);
    });
    const letGo = () => {
      if (holdTimer) {
        clearTimeout(holdTimer);
        holdTimer = 0;
        return;
      }
      if (mode !== "hold" || released) return;
      released = true;
      button.classList.remove("held");
      input.placeholder = "Ask Hugo";
      if (recorder) send();
    };
    button.addEventListener("pointerup", letGo);
    button.addEventListener("pointercancel", letGo);
    button.addEventListener("contextmenu", (e) => e.preventDefault());
    button.addEventListener("click", () => {
      if (skipClick) {
        skipClick = false;
        return;
      }
      if (mode) return;
      if (player.paused) prime(); // a keyboard press has no pointerdown
      begin("call");
    });
    hangup.addEventListener("click", () => end());
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !bar.hidden) end();
    });
  };

  // The newest question at the top of the view, so its answer reads from its start, with
  // the earlier turns above it. The page scrolls, only ever up and down.
  const toNewest = (convo) => {
    const asks = convo?.querySelectorAll(".msgs .ask") ?? [];
    if (asks.length < 2) return;
    const asked = asks[asks.length - 1];
    const margin = parseFloat(getComputedStyle(asked).scrollMarginTop) || 0;
    window.scrollTo({ top: window.scrollY + asked.getBoundingClientRect().top - margin });
  };

  document.addEventListener("DOMContentLoaded", () => {
    setTheme(stored(), false);
    document.querySelectorAll("button[data-theme]").forEach((option) => {
      option.addEventListener("click", () => setTheme(option.dataset.theme, true));
    });
    document.querySelectorAll('select[data-pick="money"]').forEach(wirePicker);
    // On the narrowest phones the top bar scrolls sideways: start with this page's link in
    // view. Only the bar itself scrolls, never the page, so the sidebar is never shifted.
    const bar = document.querySelector('nav[aria-label="The Hub"]');
    const here = bar?.querySelector("a.on");
    if (bar && here && bar.scrollWidth > bar.clientWidth) {
      const right = here.getBoundingClientRect().right - bar.getBoundingClientRect().left;
      if (right > bar.clientWidth) bar.scrollLeft += right - bar.clientWidth;
    }
    const canvas = document.getElementById("hugo");
    if (canvas) drawHugo(canvas);
    const call = document.getElementById("call");
    if (call) wireCall(call);
    toNewest(document.querySelector(".convo"));
  });
})();
