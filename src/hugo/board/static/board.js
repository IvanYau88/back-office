// The Hub's only script, served from this PC. It reads nothing from the network and sends
// nothing anywhere: it applies the appearance kept in this browser, remembers the Money tab's
// account in this browser, and draws Hugo.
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
  // code read from state.db. The sphere turns only while something is running.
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
    const draw = () => {
      const ac = css("--accent"), ey = css("--eyes"), mk = css("--mark");
      cx.clearRect(0, 0, W, H);
      const n = Math.min(running + waiting, 24), marks = [];
      for (let i = 0; i < n; i++) {
        const a = ang * 0.6 + (i * 2 * Math.PI) / n;
        marks.push({
          x: W / 2 + Math.cos(a) * 400,
          y: H / 2 + 40 + Math.sin(a) * 110,
          front: Math.sin(a) > 0,
          run: i < running,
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
      for (const dx of [-22, 22]) {
        cx.beginPath();
        cx.roundRect(W / 2 + dx - 6, H / 2 - 14, 12, 28, 6);
        cx.fill();
      }
      marks.filter((m) => m.front).forEach(mark);
    };
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    const tick = () => {
      ang += 0.004;
      draw();
      frame = requestAnimationFrame(tick);
    };
    const start = () => {
      cancelAnimationFrame(frame);
      frame = 0;
      if (running > 0 && !reduced.matches) frame = requestAnimationFrame(tick);
      else draw();
    };
    canvas.dataset.turning = String(running > 0 && !reduced.matches);
    reduced.addEventListener("change", () => {
      canvas.dataset.turning = String(running > 0 && !reduced.matches);
      start();
    });
    listeners.push(draw);
    matchMedia("(prefers-color-scheme: light)").addEventListener("change", draw);
    start();
  };

  document.addEventListener("DOMContentLoaded", () => {
    setTheme(stored(), false);
    document.querySelectorAll("button[data-theme]").forEach((option) => {
      option.addEventListener("click", () => setTheme(option.dataset.theme, true));
    });
    document.querySelectorAll('select[data-pick="money"]').forEach(wirePicker);
    const canvas = document.getElementById("hugo");
    if (canvas) drawHugo(canvas);
  });
})();
