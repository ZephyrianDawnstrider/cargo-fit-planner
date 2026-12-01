(() => {
  "use strict";
  const svgNS = "http://www.w3.org/2000/svg";
  const svgEl = (name, attrs) => {
    const el = document.createElementNS(svgNS, name);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
    return el;
  };
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const palette = ["#71e1d1", "#8ebeff", "#ffd389", "#dab4ff", "#ace2a0"];
  for (const root of document.querySelectorAll("[data-loading-player]")) {
    const data = JSON.parse(root.querySelector('script[type="application/json"]').textContent);
    const svg = root.querySelector("svg"), status = root.querySelector("[data-progress]");
    const play = root.querySelector("[data-play]"), pause = root.querySelector("[data-pause]");
    const next = root.querySelector("[data-next]"), reset = root.querySelector("[data-reset]");
    const margin = data.width * 0.16, stroke = data.width * 0.012, font = data.width * 0.1;
    const lastX = data.length + Math.max(...data.steps.map(step => step.dx));
    svg.setAttribute("viewBox", [-margin, -margin, lastX + 2*margin, data.width + 2*margin].join(" "));
    const floor = svgEl("rect", {width: lastX, height: data.width, fill: "var(--stage)"});
    const box = svgEl("rect", {width: data.length, height: data.width, fill: "var(--floor)"});
    svg.append(floor, box);
    const line = (x1, y1, x2, y2, color, dashed = false) => svgEl("line", {
      x1, y1, x2, y2, stroke: color, "stroke-width": stroke,
      "stroke-dasharray": dashed ? stroke * 3 : "none"
    });
    svg.append(line(0, 0, data.length, 0, "var(--frame)"), line(0, data.width, data.length, data.width, "var(--frame)"),
      line(0, 0, 0, data.width, "var(--frame)"), line(data.length, 0, data.length, data.door_lo, "var(--frame)"),
      line(data.length, data.door_hi, data.length, data.width, "var(--frame)"),
      line(data.length, data.door_lo, data.length, data.door_hi, "var(--door)", true));
    const units = svgEl("g", {});
    svg.append(units);
    let done = 0, active = null, raf = null, mode = "idle", lastTime = null;
    const update = () => {
      const empty = !done && !active;
      const complete = done === data.steps.length;
      const running = mode === "play" || mode === "step";
      // Native disabling drops keyboard focus while a step is running.
      // Keep focus, announce unavailable actions, and ignore those clicks.
      play.setAttribute("aria-disabled", String(running || complete));
      next.setAttribute("aria-disabled", String(running || complete));
      pause.setAttribute("aria-disabled", String(!running));
      reset.setAttribute("aria-disabled", String(empty));
    };
    const label = message => { status.textContent = message; };
    const item = step => step.name ? `${step.name} (${step.item_id})` : step.item_id;
    const move = (x, y) => active.el.setAttribute("transform", `translate(${x} ${y})`);
    const finish = () => {
      move(...active.step.waypoints.at(-1));
      const step = active.step;
      active = null;
      lastTime = null;
      done++;
      label(`Step ${done} of ${data.steps.length}: ${item(step)} placed.`);
    };
    const start = () => {
      const step = data.steps[done], el = svgEl("g", {});
      const rect = svgEl("rect", {width: step.dx, height: step.dy, fill: palette[done % palette.length],
        stroke: "#0e1823", "stroke-width": stroke * 0.65});
      const number = svgEl("text", {x: step.dx/2, y: step.dy/2, "text-anchor": "middle",
        "dominant-baseline": "central", "font-weight": 700, "font-size": Math.min(font, step.dx * 0.44, step.dy * 0.55),
        fill: "#10232c"});
      number.textContent = step.number;
      el.append(rect, number);
      units.append(el);
      const lengths = step.waypoints.slice(1).map((b, i) => {
        const a = step.waypoints[i];
        return Math.hypot(b[0]-a[0], b[1]-a[1]);
      });
      active = {el, step, lengths, distance: 0, total: lengths.reduce((a,b) => a+b, 0)};
      move(...step.waypoints[0]);
    };
    const tick = time => {
      raf = null;
      if (mode === "idle" || mode === "paused") return;
      if (done === data.steps.length) { mode = "idle"; update(); return; }
      if (!active) {
        start();
        const moving = `Moving step ${done + 1} of ${data.steps.length}: ${item(active.step)}.`;
        if (status.textContent !== moving) label(moving);
      }
      const dt = lastTime === null ? 0 : Math.min(45, time - lastTime);
      lastTime = time;
      const {total, lengths, step} = active;
      const duration = Math.min(1550, Math.max(500, total * 0.18));
      active.distance += total * dt/duration;
      if (reduce.matches || active.distance >= total) {
        finish();
        if (mode === "step" || reduce.matches || done === data.steps.length) mode = "idle";
      } else {
        let distance = active.distance;
        for (const [i, length] of lengths.entries()) {
          if (distance <= length) {
            const [a, b] = step.waypoints.slice(i, i+2), fraction = length ? distance/length : 1;
            move(a[0] + fraction*(b[0]-a[0]), a[1] + fraction*(b[1]-a[1]));
            break;
          }
          distance -= length;
        }
      }
      update();
      if (mode !== "idle") raf = requestAnimationFrame(tick);
    };
    const go = value => {
      mode = value;
      lastTime = null;
      label(`Moving step ${done + 1} of ${data.steps.length}: ${item(data.steps[done])}.`);
      update();
      if (raf === null) raf = requestAnimationFrame(tick);
    };
    play.addEventListener("click", () => {
      if (play.getAttribute("aria-disabled") === "true") return;
      if (!reduce.matches) { go("play"); return; }
      if (active) finish();
      while (done < data.steps.length) { start(); finish(); }
      mode = "idle";
      update();
    });
    next.addEventListener("click", () => {
      if (next.getAttribute("aria-disabled") !== "true") go("step");
    });
    pause.addEventListener("click", () => {
      if (pause.getAttribute("aria-disabled") === "true") return;
      if (raf !== null) cancelAnimationFrame(raf);
      raf = null; mode = "paused"; label(`Paused after ${done} of ${data.steps.length} steps${active ? ` · ${item(active.step)} in motion` : ""}.`); update();
    });
    reset.addEventListener("click", () => {
      if (reset.getAttribute("aria-disabled") === "true") return;
      if (raf !== null) cancelAnimationFrame(raf);
      raf = null; mode = "idle"; done = 0; active = null; units.replaceChildren();
      label(`Ready · 0 of ${data.steps.length} steps.`); update();
    });
    play.textContent = reduce.matches ? "Show all steps" : "Play / resume";
    root.querySelector("[data-controls]").hidden = false;
    label(`Ready · 0 of ${data.steps.length} steps.`);
    update();
  }
})();
