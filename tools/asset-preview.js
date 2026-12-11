/*
 * Asset Preview: an artist tool for checking sprite strips before they go into assets/.
 *
 * Load a PNG (frames side by side), pick what it is, and see it animate at the scale
 * the viewer uses, walking across floor tiles next to a placeholder character for size.
 * The checks read the pixels of every frame and flag what would look wrong in the game:
 * a strip that is not a whole number of frames, feet that jump between frames, an anchor
 * that would make the character float, soft (antialiased) edges, empty or clipped frames.
 * The panel at the bottom writes the manifest entry for whatever you tuned here.
 *
 * Works offline from disk. The file you load never leaves the browser.
 */
(function () {
  "use strict";
  const M = window.ASSET_MANIFEST || {};
  const LAYOUT = window.FLOOR_LAYOUT || { world: { tile: 16 } };
  const P = window.LS && window.LS.placeholder;
  const T = LAYOUT.world.tile, u = T / 16;            // floor tile, and its ratio to 16 px
  const n = (v) => Math.round(v * u);
  const FIG = LAYOUT.figure || { width: 14, height: 24 };
  if (P) P.configure(LAYOUT, M);
  const $ = (id) => document.getElementById(id);
  const dpr = () => window.devicePixelRatio || 1;

  const KINDS = {
    character: () => ({
      frame: (M.character && M.character.frame) || [32, 40],
      anchor: (M.character && M.character.anchor) || [16, 39],
      names: Object.keys((M.character && M.character.states) || { idle: {} }),
      fps: (n) => ((M.character && M.character.states[n]) || {}).fps || 6,
      folder: "characters/<operators|visitors>/<variant>",
    }),
    indicator: () => ({
      frame: (M.indicators && M.indicators.frame) || [16, 16],
      anchor: [((M.indicators && M.indicators.frame) || [16])[0] / 2, ((M.indicators && M.indicators.frame) || [16, 16])[1]],
      names: (M.indicators && M.indicators.names) || ["hint_requested"],
      fps: () => (M.indicators && M.indicators.fps) || 6,
      folder: (M.indicators && M.indicators.folder) || "indicators",
    }),
    effect: () => ({
      frame: (M.effects && M.effects.frame) || [32, 32],
      anchor: [((M.effects && M.effects.frame) || [32])[0] / 2, ((M.effects && M.effects.frame) || [32, 32])[1] / 2],
      names: (M.effects && M.effects.names) || ["task_start"],
      fps: () => (M.effects && M.effects.fps) || 12,
      folder: (M.effects && M.effects.folder) || "effects",
    }),
  };

  const S = {
    kind: "character", img: null, fileName: "", tile: null,
    fw: 32, fh: 40, row: 0, frames: 1, fps: 8, ax: 16, ay: 39, scale: 2,
    flip: false, guide: true, ref: true, playing: true, frame: 0, analysis: null, startedAt: performance.now(),
  };

  // --------------------------------------------------------------- inputs
  function setKind(kind, keepState) {
    S.kind = kind;
    const K = KINDS[kind]();
    $("kindSeg").querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.kind === kind)));
    const sel = $("state");
    const prev = sel.value;
    sel.innerHTML = K.names.map((n) => `<option value="${n}">${n}</option>`).join("");
    if (keepState && K.names.includes(prev)) sel.value = prev;
    S.fw = K.frame[0]; S.fh = K.frame[1];
    S.ax = K.anchor[0]; S.ay = K.anchor[1];
    S.fps = K.fps(sel.value);
    syncInputs();
    analyse();
  }

  function syncInputs() {
    $("fw").value = S.fw; $("fh").value = S.fh; $("row").value = S.row;
    $("ax").value = S.ax; $("ay").value = S.ay;
    $("fps").value = S.fps; $("fpsOut").textContent = S.fps;
    $("scale").value = S.scale; $("scaleOut").textContent = S.scale;
    $("frames").value = S.frames;
    $("flip").checked = S.flip;
  }

  function readInputs() {
    S.fw = Math.max(1, +$("fw").value || 1);
    S.fh = Math.max(1, +$("fh").value || 1);
    S.row = Math.max(0, +$("row").value || 0);
    S.ax = +$("ax").value || 0;
    S.ay = +$("ay").value || 0;
    S.fps = +$("fps").value; $("fpsOut").textContent = S.fps;
    S.scale = +$("scale").value; $("scaleOut").textContent = S.scale;
    S.flip = $("flip").checked; S.guide = $("guide").checked; S.ref = $("ref").checked;
  }

  function loadFile(file, isTile) {
    if (!file) return;
    if (!/\.png$/i.test(file.name) && file.type !== "image/png") {
      report([["error", "Not a PNG", `${file.name} is not a PNG. Export from Procreate as PNG (Share → PNG) to keep transparency.`]]);
      return;
    }
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      if (isTile) { S.tile = img; return; }
      S.img = img; S.fileName = file.name;
      $("fileName").textContent = `${file.name} · ${img.naturalWidth} × ${img.naturalHeight} px`;
      // guess the kind and state from the file name, e.g. walk_left.png or hint_requested.png
      const base = file.name.replace(/\.png$/i, "").toLowerCase();
      for (const kind of ["character", "indicator", "effect"]) {
        if (KINDS[kind]().names.includes(base)) {
          setKind(kind);
          $("state").value = base;
          S.fps = KINDS[kind]().fps(base);
          syncInputs();
          break;
        }
      }
      S.frame = 0;
      analyse();
    };
    img.onerror = () => report([["error", "Unreadable", `${file.name} could not be opened as an image.`]]);
    img.src = url;
  }

  // --------------------------------------------------------------- analysis
  function analyse() {
    readInputs();
    const out = [];
    const img = S.img;
    if (!img) { renderFrames(); renderSnippet(); return; }
    const W = img.naturalWidth, H = img.naturalHeight, fw = S.fw, fh = S.fh;
    S.frames = Math.max(1, Math.floor(W / fw));
    $("frames").value = S.frames;
    if (W % fw) out.push(["error", "Width", `${W} px is not a whole number of ${fw} px frames (${(W / fw).toFixed(2)}). The viewer would use ${Math.floor(W / fw)} frame(s) and cut off ${W % fw} px. Resize the canvas to ${Math.round(W / fw) * fw} px.`]);
    if (H < fh * (S.row + 1)) out.push(["error", "Height", `${H} px is too short for row ${S.row} of ${fh} px frames.`]);
    else if (H % fh) out.push(["warn", "Height", `${H} px is not a whole number of ${fh} px rows.`]);
    const K = KINDS[S.kind]();
    if (fw !== K.frame[0] || fh !== K.frame[1])
      out.push(["warn", "Size", `The viewer expects ${K.frame[0]} × ${K.frame[1]} px frames for ${S.kind}s (assets/manifest.js). Either redraw at that size or change the frame size in the manifest for this set.`]);

    const c = document.createElement("canvas");
    c.width = W; c.height = H;
    const x = c.getContext("2d");
    x.drawImage(img, 0, 0);
    const frames = [];
    let soft = 0;
    for (let f = 0; f < S.frames; f++) {
      const d = x.getImageData(f * fw, S.row * fh, fw, Math.min(fh, Math.max(0, H - S.row * fh)) || 1).data;
      let minX = fw, maxX = -1, minY = fh, maxY = -1, n = 0;
      for (let yy = 0; yy < fh; yy++) for (let xx = 0; xx < fw; xx++) {
        const a = d[(yy * fw + xx) * 4 + 3];
        if (a === undefined || a === 0) continue;
        n++;
        if (a < 255) soft++;
        if (xx < minX) minX = xx; if (xx > maxX) maxX = xx;
        if (yy < minY) minY = yy; if (yy > maxY) maxY = yy;
      }
      frames.push(n ? { n, minX, maxX, minY, maxY, cx: (minX + maxX + 1) / 2, edge: minX === 0 || minY === 0 || maxX === fw - 1 } /* feet on the bottom row are normal */ : { n: 0 });
    }
    S.analysis = { frames, soft };
    const full = frames.map((fr, i) => [fr, i]).filter(([fr]) => fr.n);
    const empty = frames.map((fr, i) => (fr.n ? null : i + 1)).filter((v) => v !== null);
    if (empty.length) out.push(["warn", "Empty", `Frame${empty.length > 1 ? "s" : ""} ${empty.join(", ")} ${empty.length > 1 ? "are" : "is"} fully transparent.`]);
    if (full.length) {
      const feet = full.map(([fr]) => fr.maxY);
      const median = (arr) => arr.slice().sort((a, b) => a - b)[Math.floor(arr.length / 2)];
      const fMed = median(feet), fSpread = Math.max(...feet) - Math.min(...feet);
      if (S.kind === "character") {
        if (fSpread > 1)
          out.push(["warn", "Feet", `The lowest pixel moves between rows ${Math.min(...feet)} and ${Math.max(...feet)} across frames (${(() => { const d = full.filter(([fr]) => fr.maxY !== fMed).map(([, i]) => i + 1); return d.length > 1 ? `frames ${d.join(", ")} differ` : `frame ${d[0]} differs`; })()}). Fine for a hop or a celebration; for walking and idle the character will bob or jitter.`]);
        if (Math.abs(fMed - S.ay) > 1) {
          out.push(["warn", "Anchor y", `The feet are on row ${fMed} but the anchor is at y ${S.ay}: the character would ${fMed < S.ay ? "float" : "sink"} ${Math.abs(fMed - S.ay)} px. Suggested anchor y: ${fMed}.`, () => { S.ay = fMed; syncInputs(); analyse(); }]);
        }
        const cxs = full.map(([fr]) => fr.cx), cMed = median(cxs);
        const drift = Math.max(...cxs) - Math.min(...cxs);
        if (drift > 2 && !/walk_(left|right)/.test($("state").value))
          out.push(["warn", "Wobble", `The body's horizontal centre shifts by ${drift.toFixed(1)} px between frames. Intentional for gestures; otherwise align the frames on a shared centre line.`]);
        if (Math.abs(cMed - S.ax) > 1.5)
          out.push(["warn", "Anchor x", `The body is centred at x ${cMed} but the anchor is at x ${S.ax}. Suggested anchor x: ${Math.round(cMed)}.`, () => { S.ax = Math.round(cMed); syncInputs(); analyse(); }]);
        const hMed = median(full.map(([fr]) => fr.maxY - fr.minY + 1));
        const wMed = median(full.map(([fr]) => fr.maxX - fr.minX + 1));
        out.push(["ok", "Size", `The figure is about ${wMed} × ${hMed} px. layout.js expects people of ${FIG.width} × ${FIG.height} (figure); doorways are ${n(20)} px wide.${Math.abs(hMed - FIG.height) > 3 ? " If all your people are this size, set figure in viewer/config/layout.js to match, so badges and icons sit just above their heads." : ""}`]);
      }
      const edged = full.filter(([fr]) => fr.edge).map(([, i]) => i + 1);
      if (edged.length && S.kind !== "effect")
        out.push(["warn", "Edges", `Frame${edged.length > 1 ? "s" : ""} ${edged.join(", ")} touch${edged.length > 1 ? "" : "es"} the frame border; anything beyond it is cut off.`]);
    }
    if (soft) out.push(["warn", "Soft pixels", `${soft} semi-transparent pixel${soft > 1 ? "s" : ""}. Pixel art should be fully opaque or fully clear: in Procreate use a hard brush with antialiasing off and export the PNG at 100% (no resampling).`]);
    if (!out.some(([lvl]) => lvl !== "ok")) out.unshift(["ok", "Looks good", `${S.frames} frame${S.frames > 1 ? "s" : ""} of ${fw} × ${fh} px, aligned and crisp.`]);
    report(out);
    renderFrames();
    renderSnippet();
  }

  function report(items) {
    const ul = $("report");
    ul.innerHTML = "";
    for (const [lvl, title, text, fix] of items) {
      const li = document.createElement("li");
      li.className = lvl;
      li.dataset.check = title;
      li.innerHTML = `<b>${title}</b><span>${text}</span>`;
      if (fix) {
        const b = document.createElement("button");
        b.type = "button"; b.className = "btn small"; b.textContent = "Use suggestion";
        b.style.marginTop = "4px"; b.onclick = fix;
        li.querySelector("span").appendChild(document.createElement("br"));
        li.querySelector("span").appendChild(b);
      }
      ul.appendChild(li);
    }
  }

  // --------------------------------------------------------------- drawing
  function drawFrame(ctx, f, x, y, k, flip) {
    const img = S.img, fw = S.fw, fh = S.fh;
    const dx = Math.round(x - S.ax), dy = Math.round(y - S.ay);
    ctx.save();
    if (flip) { ctx.translate((dx + fw) * k, dy * k); ctx.scale(-1, 1); ctx.drawImage(img, f * fw, S.row * fh, fw, fh, 0, 0, fw * k, fh * k); }
    else ctx.drawImage(img, f * fw, S.row * fh, fw, fh, dx * k, dy * k, fw * k, fh * k);
    ctx.restore();
  }

  function guides(ctx, x, y, k) {
    const fw = S.fw, fh = S.fh, d = dpr();
    ctx.strokeStyle = "rgba(95,135,162,0.9)"; ctx.lineWidth = d;
    ctx.strokeRect(Math.round(x - S.ax) * k + 0.5, Math.round(y - S.ay) * k + 0.5, fw * k - 1, fh * k - 1);
    ctx.fillStyle = "#c0573e";
    ctx.fillRect(x * k - 4 * d, y * k, 9 * d, d);
    ctx.fillRect(x * k, y * k - 4 * d, d, 9 * d);
  }

  function tileFloor(ctx, w, h, k) {
    if (S.tile) {
      const tw = S.tile.naturalWidth, th = S.tile.naturalHeight;
      for (let y = 0; y < h; y += th) for (let x = 0; x < w; x += tw) ctx.drawImage(S.tile, x * k, y * k, tw * k, th * k);
      return;
    }
    for (let y = 0; y < h; y += T) for (let x = 0; x < w; x += T) {
      ctx.fillStyle = ((x + y) / T) % 2 ? "#e4d5c0" : "#e9dcc6";
      ctx.fillRect(x * k, y * k, T * k, T * k);
    }
  }

  function currentFrame(now) {
    if (!S.img) return 0;
    if (!S.playing) return S.frame;
    const loop = S.kind !== "effect";
    const n = Math.floor(((now - S.startedAt) / 1000) * S.fps);
    return loop ? n % S.frames : Math.min(n % (S.frames + Math.max(2, S.fps)), S.frames - 1);
  }

  function renderAnim(now) {
    const c = $("anim"), k = S.scale;
    const pad = 8, w = S.fw + pad * 2, h = S.fh + pad * 2;
    if (c.width !== w * k) { c.width = w * k; c.height = h * k; c.style.width = `${(w * k) / dpr()}px`; c.style.height = `${(h * k) / dpr()}px`; }
    const ctx = c.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    tileFloor(ctx, w, h, k);
    const x = pad + S.ax, y = pad + S.ay;
    if (S.img) {
      const f = currentFrame(now);
      if (!S.playing) S.frame = f;
      drawFrame(ctx, f, x, y, k, S.flip);
      $("frameInfo").textContent = `frame ${f + 1} / ${S.frames}`;
      if (S.guide) guides(ctx, x, y, k);
      highlightFrame(f);
    }
  }

  function renderWalk(now) {
    const c = $("walk"), k = S.scale;
    const state = $("state").value;
    const vertical = /walk_(up|down)/.test(state);
    const W = n(vertical ? 96 : 224), H = n(vertical ? 128 : 64);
    if (c.width !== W * k || c.height !== H * k) { c.width = W * k; c.height = H * k; c.style.width = `${(W * k) / dpr()}px`; c.style.height = `${(H * k) / dpr()}px`; }
    const ctx = c.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    tileFloor(ctx, W, H, k);
    // a wall strip so the scale of a doorway reads
    ctx.fillStyle = "#3a302a";
    if (!vertical) { ctx.fillRect(0, 0, W * k, n(6) * k); ctx.fillStyle = "#e9dcc6"; ctx.fillRect(n(100) * k, 0, n(20) * k, n(6) * k); }
    else { ctx.fillRect(0, 0, n(6) * k, H * k); }
    const moving = /^walk_/.test(state) && S.kind === "character";
    const speed = n(40);                                // px per second, for the preview only
    const t = (now - S.startedAt) / 1000;
    let x, y;
    if (!moving) { x = W / 2 + (S.ref ? n(14) : 0); y = H / 2 + n(14); }
    else if (vertical) {
      const span = H + S.fh, d = (t * speed) % span;
      x = W / 2 + (S.ref ? n(14) : 0); y = state === "walk_down" ? d : H + S.fh - d;
    } else {
      const span = W + S.fw, d = (t * speed) % span;
      const goingLeft = state === "walk_left" ? !S.flip : S.flip;
      x = goingLeft ? W + S.fw / 2 - d : d - S.fw / 2; y = H / 2 + n(16);
    }
    const items = [];
    if (S.ref && P && S.kind === "character") {
      const rx = moving ? n(16) : W / 2 - n(14), ry = moving && !vertical ? H / 2 - n(4) : H / 2 + n(14);
      items.push([ry, () => {
        ctx.save(); ctx.scale(k, k);
        P.character(ctx, rx, ry, "op", 0, "idle", "down", Math.floor(t * 3));
        ctx.restore();
      }]);
    }
    if (S.img) items.push([y, () => drawFrame(ctx, currentFrame(now), x, y, k, S.flip)]);
    else if (P) items.push([y, () => { ctx.save(); ctx.scale(k, k); P.character(ctx, x, y, "vis", 1, moving ? "walk" : "idle", "right", Math.floor(t * 8)); ctx.restore(); }]);
    items.sort((a, b) => a[0] - b[0]).forEach(([, fn]) => fn());
  }

  function renderFrames() {
    const box = $("framesBox");
    box.innerHTML = "";
    if (!S.img) { box.innerHTML = `<p class="empty-note">Load a PNG to see its frames.</p>`; return; }
    const k = 2 * dpr(), a = S.analysis || { frames: [] };
    for (let f = 0; f < S.frames; f++) {
      const fig = document.createElement("figure");
      const c = document.createElement("canvas");
      c.width = S.fw * k; c.height = S.fh * k;
      c.style.width = `${S.fw * 2}px`; c.style.height = `${S.fh * 2}px`;
      c.className = "px";
      const ctx = c.getContext("2d");
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(S.img, f * S.fw, S.row * S.fh, S.fw, S.fh, 0, 0, S.fw * k, S.fh * k);
      const fr = a.frames[f];
      if (fr && fr.n) {
        ctx.strokeStyle = "rgba(95,135,162,0.9)"; ctx.lineWidth = 1;
        ctx.strokeRect(fr.minX * k + 0.5, fr.minY * k + 0.5, (fr.maxX - fr.minX + 1) * k - 1, (fr.maxY - fr.minY + 1) * k - 1);
        ctx.fillStyle = "rgba(192,87,62,0.85)";
        ctx.fillRect(0, (fr.maxY + 1) * k - 1, c.width, 1);
      }
      ctx.fillStyle = "#c0573e";
      ctx.fillRect(S.ax * k - 3, (S.ay + 1) * k - 1, 7, 1); ctx.fillRect(S.ax * k, (S.ay + 1) * k - 4, 1, 7);
      fig.appendChild(c);
      const cap = document.createElement("figcaption");
      cap.textContent = fr && fr.n ? `${f + 1} · feet ${fr.maxY}` : `${f + 1} · empty`;
      fig.appendChild(cap);
      fig.onclick = () => { S.playing = false; S.frame = f; syncPlay(); };
      box.appendChild(fig);
    }
  }

  let lastHi = -1;
  function highlightFrame(f) {
    if (f === lastHi) return;
    lastHi = f;
    $("framesBox").querySelectorAll("figure").forEach((fig, i) => fig.classList.toggle("on", i === f));
  }

  function renderSnippet() {
    const state = $("state").value, K = KINDS[S.kind]();
    const defFps = K.fps(state);
    let text;
    if (S.kind === "character") {
      const anchorDefault = S.ax === K.anchor[0] && S.ay === K.anchor[1];
      const fpsDefault = S.fps === defFps;
      const sizeDefault = S.fw === K.frame[0] && S.fh === K.frame[1];
      text = `// Save as: assets/${K.folder}/${state}.png\n`;
      if (anchorDefault && fpsDefault && sizeDefault) text += `// Matches the defaults: no manifest edit needed.`;
      else {
        const parts = [];
        if (!anchorDefault) parts.push(`anchor: [${S.ax}, ${S.ay}]`);
        if (!sizeDefault) parts.push(`frame: [${S.fw}, ${S.fh}]`);
        if (!fpsDefault) parts.push(`states: { ${state}: { fps: ${S.fps} } }`);
        text += `// In assets/manifest.js, inside operators (or visitors):\noverrides: {\n  "<variant>": { ${parts.join(", ")} },\n},`;
      }
    } else {
      const group = S.kind === "indicator" ? "indicators" : "effects";
      text = `// Save as: assets/${K.folder}/${state}.png\n`;
      text += S.fps === defFps ? `// Frame rate matches ${group}.fps (${defFps}): no manifest edit needed.` : `// ${group}.fps is shared by all ${group}: set it to ${S.fps} in assets/manifest.js`;
    }
    $("snippet").textContent = text;
  }

  function syncPlay() {
    $("play").querySelector("use").setAttribute("href", S.playing ? "#i-pause" : "#i-play");
    $("play").querySelector(".sr").textContent = S.playing ? "Pause" : "Play";
  }

  function loop(now) {
    renderAnim(now);
    renderWalk(now);
    requestAnimationFrame(loop);
  }

  // --------------------------------------------------------------- wiring
  function wireDrop(el, input, isTile) {
    input.addEventListener("change", () => loadFile(input.files[0], isTile));
    el.addEventListener("dragover", (e) => { e.preventDefault(); el.classList.add("over"); });
    el.addEventListener("dragleave", () => el.classList.remove("over"));
    el.addEventListener("drop", (e) => { e.preventDefault(); el.classList.remove("over"); loadFile(e.dataTransfer.files[0], isTile); });
  }

  wireDrop($("drop"), $("file"), false);
  wireDrop($("dropTile"), $("tileFile"), true);
  $("kindSeg").querySelectorAll("button").forEach((b) => (b.onclick = () => setKind(b.dataset.kind)));
  $("state").addEventListener("change", () => { S.fps = KINDS[S.kind]().fps($("state").value); syncInputs(); analyse(); });
  for (const id of ["fw", "fh", "row", "ax", "ay", "fps", "scale", "flip", "guide", "ref"]) $(id).addEventListener("input", () => {
    analyse();
    if (id === "fps") S.startedAt = performance.now();
  });
  $("play").onclick = () => { S.playing = !S.playing; if (S.playing) S.startedAt = performance.now() - (S.frame / S.fps) * 1000; syncPlay(); };
  $("next").onclick = () => { S.playing = false; S.frame = (S.frame + 1) % S.frames; syncPlay(); };
  $("prev").onclick = () => { S.playing = false; S.frame = (S.frame - 1 + S.frames) % S.frames; syncPlay(); };
  $("copy").onclick = async () => {
    try { await navigator.clipboard.writeText($("snippet").textContent); $("copy").textContent = "Copied"; }
    catch { $("copy").textContent = "Select and copy"; }
    setTimeout(() => ($("copy").textContent = "Copy"), 1400);
  };

  $("tileNote").textContent = `Optional floor tile (${T} × ${T} or larger)`;
  $("floorNote").textContent = `${T} px tiles, ${FIG.width} × ${FIG.height} placeholder person, same scale as the viewer`;
  setKind("character");
  syncPlay();
  requestAnimationFrame(loop);

  window.AP = { state: S, analyse, checks: () => [...$("report").querySelectorAll("li")].map((li) => ({ level: li.className, check: li.dataset.check, text: li.textContent })) };
})();
