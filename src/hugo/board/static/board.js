// The Hub's only script, served from this PC. It talks only to this board: it moves the rail's
// selection, opens the command bar, keeps the hidden-balances choice and the Money tab's
// account in this browser, draws Hugo, and runs a call on Ask Hugo, which sends each
// recorded question to this board alone.
"use strict";

(() => {
  const root = document.documentElement;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");

  // What this browser keeps, and nothing else: a choice of the owner's, never page data.
  const kept = (key) => {
    try {
      return localStorage.getItem(key);
    } catch {
      return null;
    }
  };
  const keep = (key, value) => {
    try {
      localStorage.setItem(key, value);
    } catch {
      // A browser that keeps nothing still switches for this page.
    }
  };

  // Runs in <head>, before the page paints: the page enters with one short fade and rise
  // (board.css), and hidden balances never flash.
  // A page that reloads itself while Hugo works stays still.
  const reloads = document.querySelector("meta[data-reloads]");
  if (!reduced.matches && !reloads) root.classList.add("enter");
  const HIDE = "hub-hide-balances";
  if (kept(HIDE) === "1") root.classList.add("hide-money");

  // The Money tab's account picker. The choice lives in the URL (`?account=`), which the
  // server reads, and in this browser, so /money opens on the account picked last.
  const PICK = "hub-money-account";
  const remembered = () => kept(PICK);
  const remember = (value) => keep(PICK, value);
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

  // Hugo: a glowing wire lantern with two eyes, as docs/design/ask-v2 draws it. Lines, dots,
  // eyes, and orbit marks go into an offscreen mask with additive blending; one blurred copy
  // of the mask under the sharp one makes the glow. Front lines are bright with a white core,
  // back ones fade. Filled marks on the orbit are events the worker is running, rings are
  // things waiting on the owner; both counts come from the page, which code read from
  // state.db. Ember while thinking (a call's `data-call`, or `data-mood` while the worker
  // answers), blue otherwise; the eyes narrow in thought, open wide to hear, move as Hugo
  // speaks, blink now and then, and follow a mouse a little. Drawing stops while the page is
  // hidden, and a reduced-motion setting gets one still frame.
  const LAT = 6, LON = 12;
  const LANTERN = (() => {
    const v = [], e = [];
    for (let i = 1; i < LAT; i++) {
      const t = (Math.PI * i) / LAT;
      for (let j = 0; j < LON; j++) {
        const p = (2 * Math.PI * j) / LON;
        v.push([Math.sin(t) * Math.cos(p), Math.cos(t), Math.sin(t) * Math.sin(p)]);
      }
    }
    for (let i = 0; i < LAT - 1; i++) {
      for (let j = 0; j < LON; j++) {
        const a = i * LON + j;
        e.push([a, i * LON + ((j + 1) % LON)]);
        if (i < LAT - 2) e.push([a, a + LON]);
      }
    }
    return { v, e };
  })();
  const BLUE = { ac: "124,196,239", core: "225,245,255" };
  const EMBER = { ac: "255,150,80", core: "255,230,200" };
  const RING = "rgba(160,170,185,.55)";
  const SPIN = { listening: 0.002, hearing: 0.002, thinking: 0.008, speaking: 0.002 };
  // How loud the call is now, 0 to 1: the microphone while Hugo listens, the reply while it
  // speaks. The call sets `canvas.hugoMeter`; Hugo's eyes and light follow it.
  const MARKS = 8; // orbit marks at most, as the mock-up draws them
  const finePointer = matchMedia("(pointer: fine)");

  const drawHugo = (canvas) => {
    if (canvas.hugoRestart) {
      canvas.hugoRestart();
      return;
    }
    const cx = canvas.getContext("2d");
    if (!cx) return;
    const mask = document.createElement("canvas");
    const soft = document.createElement("canvas");
    const m = mask.getContext("2d");
    const b = soft.getContext("2d");
    const blurs = "filter" in b; // without canvas filters the lines draw sharp, still lit
    // Every size below is the mock-up's, at its 1920-wide canvas; k scales it to this one.
    let W = 0, H = 0, k = 1;
    const fit = () => {
      const r = canvas.getBoundingClientRect();
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.round(r.width * dpr) || canvas.width;
      const h = Math.round(r.height * dpr) || canvas.height;
      if (w !== canvas.width || h !== canvas.height) {
        canvas.width = w;
        canvas.height = h;
      }
      if (mask.width !== w || mask.height !== h) {
        mask.width = soft.width = w;
        mask.height = soft.height = h;
      }
      W = w;
      H = h;
      k = W / 1920;
    };

    let ang = 0.6;
    let eyeH = 48, look = [0, 0], aim = [0, 0];
    let blinkAt = -1e9, twice = false, blinkTimer = 0, frame = 0, level = 0, holdUntil = 0;
    const call = () => canvas.dataset.call;
    const hot = () => call() === "thinking" || (!call() && canvas.dataset.mood === "thinking");
    const count = (name) => Math.max(0, parseInt(canvas.dataset[name], 10) || 0);
    const spin = () => SPIN[call()] ?? (hot() ? SPIN.thinking : count("running") > 0 ? 0.004 : 0);
    const metered = () => (canvas.hugoMeter ? canvas.hugoMeter() : null);
    const eyeAim = (now) => {
      const state = call();
      if (state === "hearing" || state === "listening") return 54 + 8 * level;
      if (state === "muted") return 24;
      if (hot()) return 22;
      if (state === "speaking") {
        // The reply's own loudness when this browser can read it, else a steady talk.
        return metered() === null ? 30 + 18 * Math.abs(Math.sin(now / 140)) : 26 + 30 * level;
      }
      return 48;
    };
    // A blink closes the eyes for 160 ms; a double one opens them once in between.
    const blink = (now) => {
      const t = now - blinkAt;
      const shut = (u) => (u >= 0 && u < 160 ? Math.sin((Math.PI * u) / 160) : 0);
      return 1 - 0.92 * Math.max(shut(t), twice ? shut(t - 240) : 0);
    };
    const blinking = (now) => now - blinkAt < (twice ? 400 : 160);

    const draw = (now) => {
      fit();
      const { ac, core } = hot() ? EMBER : BLUE;
      const S = 420 * k, q = S / 230;
      const c = Math.cos(ang), s = Math.sin(ang), tilt = 0.35;
      const P = LANTERN.v.map(([x, y, z]) => {
        const X = x * c + z * s;
        let Z = -x * s + z * c;
        const Y = y * Math.cos(tilt) - Z * Math.sin(tilt);
        Z = y * Math.sin(tilt) + Z * Math.cos(tilt);
        const f = 3.2 / (3.2 + Z);
        return [W / 2 + X * S * f, H / 2 + Y * S * f, Z];
      });
      m.globalCompositeOperation = "source-over";
      m.clearRect(0, 0, W, H);
      m.globalCompositeOperation = "lighter";
      m.lineCap = "round";
      for (const [i, j] of LANTERN.e) {
        const z = (P[i][2] + P[j][2]) / 2;
        const a = Math.max(0.08, 0.95 - z * 0.9);
        m.strokeStyle = `rgba(${ac},${a.toFixed(2)})`;
        m.lineWidth = 2.6 * k;
        m.beginPath();
        m.moveTo(P[i][0], P[i][1]);
        m.lineTo(P[j][0], P[j][1]);
        m.stroke();
        if (z < 0.1) {
          m.strokeStyle = `rgba(${core},${(a * 0.95).toFixed(2)})`;
          m.lineWidth = 1.4 * k;
          m.stroke();
        }
      }
      for (const p of P) {
        const a = Math.max(0.2, 0.9 - p[2] * 0.5).toFixed(2);
        m.fillStyle = `rgba(${ac},${a})`;
        m.beginPath();
        m.arc(p[0], p[1], 4.5 * k, 0, 7);
        m.fill();
        m.fillStyle = `rgba(${core},${a})`;
        m.beginPath();
        m.arc(p[0], p[1], 1.8 * k, 0, 7);
        m.fill();
      }
      const h = Math.max(2, eyeH * blink(now));
      for (const d of [-34, 34]) {
        const x = W / 2 + (d + look[0] * 7) * q, y = H / 2 + look[1] * 5 * q;
        const r = 46 * q * (1 + 0.45 * level);
        const halo = m.createRadialGradient(x, y, 0, x, y, r);
        halo.addColorStop(0, `rgba(${core},.95)`);
        halo.addColorStop(0.35, `rgba(${ac},.55)`);
        halo.addColorStop(1, "rgba(0,0,0,0)");
        m.fillStyle = halo;
        m.beginPath();
        m.arc(x, y, r, 0, 7);
        m.fill();
        m.fillStyle = "#f6fbff";
        m.beginPath();
        m.roundRect(x - 9 * q, y - (h * q) / 2, 18 * q, h * q, Math.min(9, h / 2) * q);
        m.fill();
      }
      const busy = hot() ? Math.max(count("running"), 1) : count("running");
      const n = Math.min(busy + count("waiting"), MARKS);
      for (let i = 0; i < n; i++) {
        const a = 0.4 + (ang - 0.6) * 0.6 + (i * 2 * Math.PI) / n;
        m.beginPath();
        m.arc(W / 2 + Math.cos(a) * W * 0.44, H / 2 + 40 * k + Math.sin(a) * H * 0.15, 9 * k, 0, 7);
        if (i < busy) {
          m.fillStyle = `rgba(${ac},1)`;
          m.fill();
        } else {
          m.lineWidth = 3 * k;
          m.strokeStyle = RING;
          m.stroke();
        }
      }
      cx.clearRect(0, 0, W, H);
      // The light inside the lantern, brighter while the call is loud.
      const inner = cx.createRadialGradient(W / 2, H / 2, 0, W / 2, H / 2, S * 1.05);
      inner.addColorStop(0, `rgba(${ac},${(0.1 + 0.16 * level).toFixed(3)})`);
      inner.addColorStop(1, "rgba(0,0,0,0)");
      cx.globalCompositeOperation = "source-over";
      cx.fillStyle = inner;
      cx.fillRect(0, 0, W, H);
      if (blurs) {
        b.clearRect(0, 0, W, H);
        b.filter = `blur(${(6 * k).toFixed(2)}px)`;
        b.drawImage(mask, 0, 0);
        b.filter = "none";
        cx.globalCompositeOperation = "lighter";
        cx.drawImage(soft, 0, 0);
        cx.drawImage(soft, 0, 0);
      }
      cx.globalCompositeOperation = "source-over";
      cx.drawImage(mask, 0, 0);
    };

    // Draws a frame at a time only while something moves, then rests.
    const still = () => reduced.matches || document.hidden;
    const tick = (now) => {
      frame = 0;
      if (!canvas.isConnected || still()) return;
      ang += spin();
      const heard = metered();
      level += ((heard ?? 0) - level) * 0.35;
      const target = eyeAim(now);
      eyeH += (target - eyeH) * 0.2;
      look = look.map((v, i) => v + (aim[i] - v) * 0.12);
      draw(now);
      const easing =
        Math.abs(target - eyeH) > 0.3 || look.some((v, i) => Math.abs(aim[i] - v) > 0.01);
      const held = now < holdUntil || level > 0.01 || heard !== null;
      if (spin() > 0 || call() === "speaking" || easing || blinking(now) || held) {
        frame = requestAnimationFrame(tick);
      }
    };
    const kick = () => {
      if (!frame && !still()) frame = requestAnimationFrame(tick);
    };
    const nextBlink = () => {
      clearTimeout(blinkTimer);
      if (still()) return;
      blinkTimer = setTimeout(() => {
        blinkAt = performance.now();
        twice = Math.random() < 0.1;
        kick();
        nextBlink();
      }, 6000 + Math.random() * 6000);
    };
    const start = () => {
      cancelAnimationFrame(frame);
      frame = 0;
      if (!canvas.isConnected) return; // a call swapped the whole thread, and this canvas, out
      canvas.dataset.turning = String(spin() > 0 && !reduced.matches);
      if (still()) {
        if (reduced.matches) ang = hot() ? 1.0 : 0.6; // the mock-up's still poses
        level = 0;
        eyeH = eyeAim(0);
        look = [0, 0];
        clearTimeout(blinkTimer);
        draw(0);
        return;
      }
      kick();
      nextBlink();
    };
    canvas.hugoRestart = start;
    // Hugo moving between its places: draw every frame of the move, sharp at every size.
    canvas.hugoHold = (ms) => {
      holdUntil = performance.now() + ms;
      if (still()) draw(0);
      else kick();
    };
    if (window.ResizeObserver) {
      new ResizeObserver(() => {
        if (canvas.isConnected) (still() ? draw : kick)(0);
      }).observe(canvas);
    }
    reduced.addEventListener("change", start);
    document.addEventListener("visibilitychange", start);
    window.addEventListener("resize", () => {
      if (canvas.isConnected) (still() ? draw : kick)(0);
    });
    window.addEventListener(
      "pointermove",
      (e) => {
        if (!finePointer.matches || e.pointerType !== "mouse" || still()) return;
        if (!canvas.isConnected) return;
        const r = canvas.getBoundingClientRect();
        if (!r.width) return;
        const clamp = (v) => Math.max(-1, Math.min(1, v));
        aim = [
          clamp((e.clientX - (r.left + r.width / 2)) / (window.innerWidth / 2)),
          clamp((e.clientY - (r.top + r.height / 2)) / (window.innerHeight / 2)),
        ];
        kick();
      },
      { passive: true },
    );
    start();
  };

  // Hugo stays large in the middle in every state; when the exchanges under it grow or a call
  // starts, it settles into its new size in one short step: the figure is measured before
  // and after the change, and slides and scales from one to the other. Reduced motion: it
  // just moves.
  const MORPH_MS = 340;
  const morph = (change) => {
    const fig = document.getElementById("hfig");
    if (!fig || reduced.matches) {
      change();
      return;
    }
    const was = fig.getBoundingClientRect();
    change();
    const now = fig.getBoundingClientRect();
    if (!was.width || !now.width) return;
    const dx = was.left + was.width / 2 - (now.left + now.width / 2);
    const dy = was.top + was.height / 2 - (now.top + now.height / 2);
    const k = was.width / now.width;
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(k - 1) < 0.01) return;
    fig.animate(
      [{ transform: `translate(${dx}px, ${dy}px) scale(${k})` }, { transform: "none" }],
      { duration: MORPH_MS, easing: "cubic-bezier(.22, 1, .36, 1)" },
    );
    document.getElementById("hugo")?.hugoHold?.(MORPH_MS + 40);
  };

  // Hugo's page fetches itself again for a question and puts the new last exchanges, card,
  // and counts in place, without reloading Hugo. A reply arrives only once its checks have
  // passed and it is stored: the page shows nothing else the model wrote. A reply that
  // arrives while the page looks on is revealed word by word.
  const REVEAL_MS = 1000;
  const reveal = (id) => {
    const said = document.querySelector(`#strip .ex[data-q="${id}"] .r.hu:not(.work) .rl`);
    if (!said || reduced.matches) return;
    const text = said.textContent;
    const words = [];
    said.replaceChildren(
      ...text.split(/(\s+)/).map((part) => {
        if (!part || /^\s+$/.test(part)) return document.createTextNode(part);
        const w = document.createElement("span");
        w.className = "w";
        w.textContent = part;
        words.push(w);
        return w;
      }),
    );
    const step = Math.min(90, REVEAL_MS / Math.max(1, words.length));
    words.forEach((w, i) => setTimeout(() => w.classList.add("on"), i * step));
    setTimeout(() => {
      if (said.isConnected) said.textContent = text; // settled: plain text again
    }, words.length * step + 400);
  };
  const openCard = () => {
    const card = document.getElementById("rcard");
    if (!card) return;
    card.hidden = false;
    document.getElementById("rcard-x")?.focus();
  };
  const closeCard = () => {
    const card = document.getElementById("rcard");
    if (!card || card.hidden) return false;
    const had = card.contains(document.activeElement);
    card.hidden = true;
    if (had) document.querySelector('.hv input[name="text"]')?.focus();
    return true;
  };
  const wireCard = () => {
    document.querySelectorAll('#rcard form[action="/ask"]').forEach(askInPlace);
    document.getElementById("rcard-x")?.addEventListener("click", closeCard);
    document.querySelectorAll(".show-card").forEach((b) => b.addEventListener("click", openCard));
  };
  const refreshHugo = async (id) => {
    const page = await fetch(`/ask?id=${id}`, { credentials: "same-origin" });
    if (!page.ok) return;
    showHugo(new DOMParser().parseFromString(await page.text(), "text/html"), id);
  };
  // Puts a fresh copy of Hugo's page in place: the exchanges, the card, the conversation's
  // links, and Hugo's counts; the greeting goes once something is asked.
  const showHugo = (fresh, id) => {
    const hv = document.getElementById("hv"), freshHv = fresh.getElementById("hv");
    if (!hv || !freshHv) return;
    const was = document.getElementById("strip")?.dataset.pending;
    morph(() => {
      for (const id of ["strip", "rcard-slot", "hv-tools"]) {
        const old = document.getElementById(id), now = fresh.getElementById(id);
        // The card shown before its reply stays as the owner left it: closed, or scrolled.
        const cards = [old, now].map((slot) => slot?.querySelector("#rcard"));
        const [had, has] = cards.map(
          (c) => c && c.dataset.q + c.dataset.state + c.querySelector(".screen")?.innerHTML,
        );
        if (had && had === has) continue;
        // A task's card for its next state keeps the picture and the pointer on screen.
        const [shot, next] = cards.map((c) => c?.querySelector("#live-shot"));
        if (shot?.querySelector("img") && cards[0].dataset.task === cards[1]?.dataset.task) {
          if (!next.querySelector(".ptr")) shot.querySelector(".ptr")?.remove();
          next.replaceWith(shot);
        }
        if (old && now) old.replaceWith(document.adoptNode(now));
      }
      if (!fresh.querySelector(".hello-ask")) document.querySelector(".hv .hello-ask")?.remove();
      hv.dataset.mode = freshHv.dataset.mode;
    });
    const canvas = document.getElementById("hugo"), drawn = fresh.getElementById("hugo");
    const caption = document.getElementById("hugo-state");
    const words = fresh.getElementById("hugo-state")?.textContent ?? "";
    if (canvas && drawn) {
      for (const name of ["running", "waiting", "mood"]) {
        if (name in drawn.dataset) canvas.dataset[name] = drawn.dataset[name];
        else delete canvas.dataset[name];
      }
      if (!canvas.dataset.call) canvas.setAttribute("aria-label", `Hugo, ${words}`);
      canvas.hugoRestart?.();
    }
    if (caption) {
      caption.dataset.words = words;
      if (!canvas?.dataset.call) caption.textContent = words;
    }
    followForm(fresh);
    history.replaceState(null, "", `/ask?id=${id}`);
    wireCard();
    if (was && !document.getElementById("strip")?.dataset.pending) reveal(was);
    watchTask();
  };
  // On Hugo's page a question is asked in place, so Hugo stays on screen rather than the page
  // reloading: the same form, posted by fetch, and the page the board answers with shown. A
  // refusal (an empty or overlong question) shows the board's own line on it.
  const askInPlace = (form) => {
    if (new URL(form.action).pathname !== "/ask") return;
    form.addEventListener("submit", async (e) => {
      if (e.defaultPrevented || !document.getElementById("hv")) return;
      e.preventDefault();
      const body = new URLSearchParams(new FormData(form, e.submitter));
      let r;
      try {
        r = await fetch("/ask", { method: "POST", body, credentials: "same-origin" });
      } catch {
        form.submit();
        return;
      }
      const fresh = new DOMParser().parseFromString(await r.text(), "text/html");
      const id = new URL(r.url).searchParams.get("id");
      if (!r.ok || !id || !fresh.getElementById("hv")) {
        const said = fresh.querySelector(".flash");
        document.querySelector("#main > .flash")?.remove();
        if (said) document.getElementById("main")?.prepend(document.adoptNode(said));
        else form.reset(); // a typed "stop": its task's card says the rest
        return;
      }
      document.querySelector("#main > .flash")?.remove();
      form.reset();
      showHugo(fresh, id);
      watchHugo();
    });
  };
  // The conversation this page asks in, as the board drew it now.
  const followForm = (fresh) => {
    const form = document.querySelector("form.input");
    const freshForm = fresh.querySelector("form.input");
    if (!form || !freshForm) return;
    form.dataset.conversation = freshForm.dataset.conversation;
    form.querySelector('input[name="conversation"]')?.remove();
    const kept = freshForm.querySelector('input[name="conversation"]');
    if (kept) form.prepend(document.adoptNode(kept));
  };
  const POLL = 200, GIVE_UP = 180000;
  const pause = (ms) => new Promise((done) => setTimeout(done, ms));
  // Whether the worker has finished a question: answered, refused, or failed. Only a status
  // word comes back, never text. `onFound` runs once if the figures are ready before the reply.
  // CareerOps may take an hour, so its answer (`slow`) is looked for less often, and longer.
  const finished = async (id, still, onFound, slow = false) => {
    const until = performance.now() + (slow ? 3900000 : GIVE_UP);
    while (still() && performance.now() < until) {
      try {
        const r = await fetch(`/ask/voice/status?id=${id}`, { credentials: "same-origin" });
        if (r.ok) {
          const now = await r.json();
          if (now.status !== "pending") return true;
          if (now.found && onFound && still()) {
            const show = onFound;
            onFound = null;
            await show();
          }
        }
      } catch {
        // the board restarting: look again
      }
      await pause(slow ? 3000 : POLL);
    }
    return false;
  };
  // A typed question the worker is answering: look until it is done, then show the reply.
  const watchHugo = async () => {
    const id = document.getElementById("strip")?.dataset.pending;
    if (!id) return;
    const mine = () => document.getElementById("strip")?.dataset.pending === id;
    const show = () => refreshHugo(id);
    const slow = "slow" in document.getElementById("strip").dataset;
    if ((await finished(id, mine, slow ? null : show, slow)) && mine()) await show();
  };

  // A task on the owner's PC: its card shows the newest picture of the window Hugo works in,
  // with Hugo's pointer moving to each control. The board only says which picture is newest and
  // where the pointer is; when the task ends or waits for a yes, the page fetches its new card.
  let watched = null;
  const watchTask = async () => {
    const card = document.getElementById("rcard");
    if (!card?.dataset.task || card.dataset.state === "ended" || watched === card) return;
    watched = card;
    const { task, state, q } = card.dataset;
    const mine = () => watched === card && card.isConnected;
    let frame = 0, clicks = -1;
    const act = async (e) => {
      e.preventDefault();
      card.querySelectorAll(".task-do button").forEach((b) => (b.disabled = true));
      try {
        const body = new URLSearchParams(new FormData(e.target));
        const what = e.target.action.endsWith("answer") ? "answer" : "stop";
        const r = await fetch(`/do/${what}`, {
          method: "POST", body, credentials: "same-origin",
        });
        if (!r.ok) throw new Error();
      } catch {
        card.querySelectorAll(".task-do button").forEach((b) => (b.disabled = false));
        document.getElementById("live-line").textContent = "That did not reach me. Try again.";
      }
    };
    card.querySelectorAll(".task-do form").forEach((f) => f.addEventListener("submit", act));
    while (mine()) {
      try {
        const r = await fetch(`/do/live?task=${task}`, { credentials: "same-origin" });
        if (r.status === 401) location.reload(); // signed out: to the sign-in page
        const now = r.ok ? await r.json() : null;
        if (now && mine()) {
          if (now.frame && now.frame !== frame) {
            frame = now.frame;
            await showShot(task, frame);
          }
          movePointer(now, clicks >= 0 && now.clicks > clicks);
          clicks = now.clicks ?? 0;
          if (now.state !== state) {
            const page = new URL(location.href).searchParams.get("id") ?? q;
            await refreshHugo(page);
            if (!mine()) return;
          } else document.getElementById("live-line").textContent = now.doing;
        }
      } catch {
        // the board restarting: look again
      }
      await pause(250);
    }
  };
  // The next picture is loaded before it takes the last one's place, so nothing flickers.
  const showShot = async (task, frame) => {
    const shot = document.getElementById("live-shot");
    if (!shot) return;
    const img = new Image();
    img.id = "live-img";
    img.alt = "The window I work in on your PC";
    img.src = `/do/picture?task=${task}&n=${frame}`;
    await img.decode();
    let link = shot.querySelector("a");
    if (!link) {
      link = document.createElement("a");
      Object.assign(link, { target: "_blank", rel: "noopener", title: "Open it in full size" });
      link.href = `/do/picture?task=${task}`;
      shot.prepend(link);
    }
    link.replaceChildren(img);
    document.querySelector(".live-none")?.remove();
  };
  const movePointer = (now, clicked) => {
    const ptr = document.getElementById("live-ptr");
    if (!ptr || now.x === undefined) return;
    ptr.style.left = `${now.x / 10}%`;
    ptr.style.top = `${now.y / 10}%`;
    ptr.classList.add("on");
    if (!clicked || reduced.matches) return;
    const ring = document.createElement("i");
    ring.className = "tap";
    ring.style.left = ptr.style.left;
    ring.style.top = ptr.style.top;
    ring.addEventListener("animationend", () => ring.remove());
    ptr.after(ring);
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
    muted: ["Muted", "Your microphone is off. Unmute to ask"],
    ended: ["Call ended", ""],
  };
  // What the sphere's caption says while a call is on; the page's own words come back after.
  const STAGE = {
    listening: "Listening",
    hearing: "Hearing you",
    thinking: "Thinking",
    speaking: "Speaking",
    muted: "Muted",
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
    // On Hugo's page a call keeps the layout; the older exchange and the card step aside.
    const hv = document.getElementById("hv");
    if (!hv) return;
    const on = Boolean(STAGE[state]);
    if (on !== "call" in hv.dataset) {
      morph(() => {
        if (on) hv.dataset.call = state;
        else delete hv.dataset.call;
      });
    } else if (on) hv.dataset.call = state;
  };
  const TYPES = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus", "audio/webm"];
  const TICK = 50, SILENCE = 900, MIN_SPEECH = 250, MAX_TURN = 20000, MAX_QUIET = 10000;
  const HOLD = 350;

  const wireCall = (button) => {
    const composer = button.closest(".composer");
    const talk = document.getElementById("talk"); // on Hugo's page: hold to talk
    const bar = document.getElementById("callbar");
    const word = document.getElementById("call-word");
    const hint = document.getElementById("call-hint");
    const level = document.getElementById("call-level");
    const hangup = document.getElementById("hangup");
    const hangupWord = hangup.querySelector("span");
    const mute = document.getElementById("call-mute");
    const input = composer.querySelector('input[name="text"]');
    const csrf = composer.querySelector('input[name="csrf"]').value;
    const player = new Audio();
    let mode = null; // "call", "hold", or null
    let turn = 0; // bumped on every start and hang-up, so a stale step stops itself
    let stream = null, audio = null, meter = null, recorder = null, chunks = [];
    let timer = 0, holdTimer = 0, skipClick = false, released = false;
    let started = 0, firstLoud = 0, lastLoud = 0, loudMs = 0, floor = 0.01;
    let muted = false, heard = 0;
    // Hugo follows the call's loudness: the microphone's while it listens, and the reply's
    // while it speaks, read from a copy of what the player plays (the reply itself still
    // plays from the player, untouched). A browser that cannot copy it gets a steady talk.
    let replyCtx = null, replyMeter = null;
    const hugo = () => document.getElementById("hugo");
    const meterOn = (read) => {
      const canvas = hugo();
      if (canvas) canvas.hugoMeter = read;
    };
    const rmsOf = (analyser) => {
      const samples = new Float32Array(analyser.fftSize);
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const x of samples) sum += x * x;
      return Math.sqrt(sum / samples.length);
    };
    const followReply = () => {
      if (!replyCtx || typeof player.captureStream !== "function") return;
      try {
        const copy = player.captureStream();
        if (!copy.getAudioTracks().length) return;
        replyCtx.resume().catch(() => {});
        replyMeter = replyCtx.createAnalyser();
        replyMeter.fftSize = 1024;
        replyCtx.createMediaStreamSource(copy).connect(replyMeter);
        meterOn(() => Math.min(1, rmsOf(replyMeter) * 6));
      } catch {
        replyMeter = null;
      }
    };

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
      talk?.classList.remove("held");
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
      heard = 0;
      meterOn(null);
    };
    const showMuted = (on) => {
      muted = on;
      mute.setAttribute("aria-pressed", String(on));
      mute.setAttribute("aria-label", on ? "Unmute" : "Mute");
      mute.title = on ? "Unmute" : "Mute";
    };
    const end = (why) => {
      turn += 1;
      mode = null;
      showMuted(false);
      meterOn(null);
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
      heard = Math.min(1, Math.max(0, (rms / gate - 0.6) / 2.4));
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
      heard = 0;
      meterOn(() => heard);
      timer = setInterval(tick, TICK);
    };

    const play = (url, mine) =>
      new Promise((done) => {
        const finish = () => {
          player.onended = player.onerror = player.onplaying = null;
          meterOn(null);
          done();
        };
        player.onplaying = () => {
          if (mine !== turn) return;
          show("speaking");
          followReply();
        };
        player.onended = player.onerror = finish;
        player.src = url;
        player.play().catch(finish);
      });
    // The conversation as the board draws it now: on Hugo's page the last exchanges, else
    // the whole thread at /ask?id=N&all=1, put in place of this one.
    const swap = async (id, mine) => {
      if (document.querySelector(".hv")) {
        if (mine === turn) await refreshHugo(id);
        followCall(bar.dataset.state);
        return;
      }
      const page = await fetch(`/ask?id=${id}&all=1`, { credentials: "same-origin" });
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
      followForm(fresh);
      history.replaceState(null, "", `/ask?id=${id}&all=1`);
      const canvas = document.getElementById("hugo");
      if (canvas) drawHugo(canvas);
      followCall(bar.dataset.state);
      toNewest(convo);
    };
    const answered = (id, mine) => finished(id, () => mine === turn);
    // The microphone is open again only to listen: see send.
    const next = async (mine) => {
      if (mine !== turn) return;
      if (mode !== "call") {
        end();
        return;
      }
      if (muted) {
        show("muted");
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

    const begin = async (how, from = button) => {
      end();
      mode = how;
      const mine = turn;
      if (how === "hold") {
        from.classList.add("held");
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
      if (!replyCtx && window.AudioContext && typeof player.captureStream === "function") {
        try {
          replyCtx = new AudioContext(); // only listens to a copy; plays nothing
        } catch {
          replyCtx = null;
        }
      }
      replyCtx?.resume().catch(() => {});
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
      talk?.classList.remove("held");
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
    // The microphone on Hugo's page records while it is held, and asks when let go; from
    // the keyboard, one press starts it and the next asks.
    let skipTalk = false;
    talk?.addEventListener("pointerdown", (e) => {
      if (mode) return;
      prime();
      released = false;
      skipTalk = true;
      talk.setPointerCapture?.(e.pointerId);
      begin("hold", talk);
    });
    talk?.addEventListener("pointerup", letGo);
    talk?.addEventListener("pointercancel", letGo);
    talk?.addEventListener("contextmenu", (e) => e.preventDefault());
    talk?.addEventListener("click", () => {
      if (skipTalk) {
        skipTalk = false;
        return;
      }
      if (mode === "hold") letGo();
      else if (!mode) {
        if (player.paused) prime();
        released = false;
        begin("hold", talk);
      }
    });
    hangup.addEventListener("click", () => end());
    // Mute lets go of the microphone and drops what was half said; nothing is sent. Unmute
    // opens it again and listens. While Hugo thinks or speaks, it holds until then.
    mute.addEventListener("click", () => {
      if (mode !== "call") return;
      showMuted(!muted);
      const state = bar.dataset.state;
      if (muted && (state === "listening" || state === "hearing")) {
        turn += 1;
        release();
        show("muted");
      } else if (!muted && state === "muted") {
        next(turn);
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.defaultPrevented && !bar.hidden) end();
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

  // The rail's selected surface slides from the item picked on the last page to this one.
  const RAIL = "hub-rail-at";
  const slideRail = () => {
    const nav = document.querySelector(".rail-nav");
    if (!nav) return;
    const here = nav.dataset.at;
    let was = null;
    try {
      was = sessionStorage.getItem(RAIL);
      sessionStorage.setItem(RAIL, here);
    } catch {
      // Without storage the surface simply starts where it is.
    }
    if (reduced.matches || was === null || was === here || was === "-1" || here === "-1") return;
    nav.classList.add("still");
    nav.dataset.at = was;
    void nav.offsetWidth; // lay out the old place before moving
    nav.classList.remove("still");
    requestAnimationFrame(() => {
      nav.dataset.at = here;
    });
  };

  // Ctrl+K (or Cmd+K) asks Hugo from any page: Ask Hugo's own box when the page has it, else
  // the command bar, which posts to /ask like it does. The floating button opens
  // it too; without this script it is a link to Ask Hugo.
  const wireAsk = () => {
    const dialog = document.getElementById("cmdk");
    const open = () => {
      const box = document.querySelector('.hv input[name="text"]');
      if (box) {
        box.focus();
        return;
      }
      if (!dialog || dialog.open) return;
      dialog.showModal();
      dialog.querySelector('input[name="text"]')?.focus();
    };
    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        open();
      }
    });
    document.getElementById("ask-open")?.addEventListener("click", (e) => {
      if (!dialog) return;
      e.preventDefault();
      open();
    });
    // A press on the dimmed page around the bar closes it.
    dialog?.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close();
    });
  };

  // The status panel closes on a press elsewhere, or Escape.
  const wireStatus = () => {
    const status = document.getElementById("hub-status");
    if (!status) return;
    document.addEventListener("pointerdown", (e) => {
      if (status.open && !status.contains(e.target)) status.open = false;
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && status.open) {
        status.open = false;
        status.querySelector("summary")?.focus();
      }
    });
  };

  // Home's hide-balances toggle, kept in this browser. It needs this script, so it stays
  // hidden without it.
  const wireHide = () => {
    const button = document.getElementById("hide-balances");
    if (!button) return;
    const show = () => {
      const hidden = root.classList.contains("hide-money");
      button.setAttribute("aria-pressed", String(hidden));
      button.setAttribute("aria-label", hidden ? "Show balances" : "Hide balances");
    };
    button.hidden = false;
    show();
    button.addEventListener("click", () => {
      root.classList.toggle("hide-money");
      keep(HIDE, root.classList.contains("hide-money") ? "1" : "0");
      show();
    });
  };

  // The Jobs page: a card is dragged to another column, which sends the same form its Move menu
  // does. The board's answer replaces the columns in place, so the page keeps its scroll.
  const wireJobs = () => {
    const board = document.getElementById("jobs");
    if (!board) return;
    let held = null;
    const ready = () => {
      board.querySelectorAll(".jcard").forEach((card) => (card.draggable = true));
    };
    const place = (e) => {
      const to = held && e.target.closest?.("[data-stage]");
      return to && to.dataset.stage !== held.closest("[data-stage]")?.dataset.stage ? to : null;
    };
    const over = (to) => {
      board.querySelectorAll(".over").forEach((el) => el !== to && el.classList.remove("over"));
      to?.classList.add("over");
    };
    const drop = () => {
      over(null);
      held?.classList.remove("held");
      held = null;
      board.classList.remove("dragging");
    };
    const send = async (form, body, focus) => {
      const open = board.querySelector(".jcol.end details")?.open;
      let fresh;
      try {
        const path = new URL(form.action).pathname.replace("/jobs/", "");
        const r = await fetch(`/jobs/${path}`, { method: "POST", body, credentials: "same-origin" });
        fresh = new DOMParser().parseFromString(await r.text(), "text/html");
        if (!r.ok || !fresh.getElementById("jobs")) throw new Error();
      } catch {
        location.reload(); // signed out, or the board is restarting: show what is true now
        return;
      }
      for (const at of ["#jobs", "#jobs-lead", "#jobs-said", ".rail-nav"]) {
        document.querySelector(at).replaceChildren(...fresh.querySelector(at).childNodes);
      }
      const end = board.querySelector(".jcol.end details");
      if (end && open) end.open = true;
      ready();
      if (!focus) return;
      const card = document.getElementById(focus)?.querySelector("summary");
      (card?.checkVisibility() ? card : document.querySelector("#jobs-said button"))?.focus();
    };
    document.getElementById("main").addEventListener("submit", (e) => {
      e.preventDefault();
      send(e.target, new URLSearchParams(new FormData(e.target, e.submitter)), e.target.dataset.card);
    });
    board.addEventListener("dragstart", (e) => {
      held = e.target.closest?.(".jcard") ?? null;
      if (!held) return;
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", "");
      // After the browser has taken its picture of the card.
      setTimeout(() => {
        held?.classList.add("held");
        if (held) board.classList.add("dragging");
      });
    });
    board.addEventListener("dragover", (e) => {
      const to = place(e);
      over(to);
      if (to) e.preventDefault();
    });
    board.addEventListener("drop", (e) => {
      const to = place(e), form = held?.querySelector("form");
      if (!to || !form) return;
      e.preventDefault();
      const body = new URLSearchParams(new FormData(form));
      body.set("stage", to.dataset.stage);
      drop();
      send(form, body, null);
    });
    board.addEventListener("dragend", drop);
    document.addEventListener("keydown", (e) => {
      const menu = e.key === "Escape" && document.activeElement?.closest(".jmove[open]");
      if (!menu) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
    ready();
  };

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll('select[data-pick="money"]').forEach(wirePicker);
    slideRail();
    wireAsk();
    wireStatus();
    wireHide();
    wireJobs();
    const canvas = document.getElementById("hugo");
    if (canvas) drawHugo(canvas);
    // Escape closes an answer's card first; only with no card open does it end a call.
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && closeCard()) e.preventDefault();
    });
    wireCard();
    document.querySelectorAll(".hv form.input, .hv form.suggest").forEach(askInPlace);
    const call = document.getElementById("call");
    if (call) wireCall(call);
    toNewest(document.querySelector(".convo"));
    watchHugo();
    watchTask();
  });
})();
