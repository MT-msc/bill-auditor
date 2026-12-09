/* Bill Auditor page. Plain JavaScript, no build step.
   Everything the server sends is shown with textContent (never innerHTML): statement text and
   merchant names come from the user's files and the model.
   The hand-drawn marks are made here: every circle, underline and arrow is drawn from a seed (the
   text it marks), so each one is a little different but stays the same on every redraw. */
"use strict";

const $ = (id) => document.getElementById(id);
const page = {
    plan: null, results: null, answers: [], pending: null, cancellation: null, rejected: null,
    decisions: [], tokens: {}, model: "", keySet: true, transactions: null, choices: {},
    unit: "burrito", swipe: false, justApproved: false, justAudited: false, redrawAnswers: false,
    shownWords: new Set(),  // hidden words the user chose to see on screen (never by default)
};
const MAX_FILE_MB = 10;
const MAX_UPLOAD_MB = 30;
const ANSWERS_SHOWN = 5;
const TX_SHOWN = 1000;
const HOLD_MS = 900;
const SVG = "http://www.w3.org/2000/svg";

// ---------------- small helpers ----------------
/** el("p", {class: "fine"}, "text", child, ...): attributes, then text or nodes. */
function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === "class") node.className = value;
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else if (key in node && typeof value !== "string") node[key] = value;
        else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
        if (child === null || child === undefined || child === false) continue;
        node.append(child instanceof Node ? child : String(child));
    }
    return node;
}

function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
}

function clear(node, ...children) {
    node.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
    return node;
}

function money(n) {
    if (n === null || n === undefined || Number.isNaN(n)) return "";
    const text = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (n < 0 ? "−$" : "$") + text;
}

const count = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;
const sum = (list) => list.reduce((total, n) => total + n, 0);

/** "2026-05-03" -> "May 2026" */
function monthOf(date) {
    if (!date) return "";
    const d = new Date(`${date}T00:00:00`);
    return Number.isNaN(d.getTime()) ? date : d.toLocaleDateString("en-US", { month: "short", year: "numeric" });
}

/** A receipt line: label .......... value */
function line(label, value, cls = "") {
    return el("div", { class: `line ${cls}` },
        el("span", { class: "label" }, label), el("span", { class: "leader", "aria-hidden": "true" }),
        el("span", { class: "value" }, value));
}

function stamp(text, cls = "") {
    return el("span", { class: `stamp ${cls}` }, text);
}

function stored(key, fallback) {
    try {
        return localStorage.getItem(key) ?? fallback;
    } catch {
        return fallback;
    }
}

function store(key, value) {
    try {
        localStorage.setItem(key, value);
    } catch { /* private mode: the choice lasts until reload */ }
}

/** fetch JSON; throws an Error carrying the server's {"error": ...} message. */
async function api(path, { method = "GET", json, form } = {}) {
    const options = { method, headers: {} };
    if (json !== undefined) {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(json);
    } else if (form) {
        options.body = form;
    }
    let response;
    try {
        response = await fetch(path, options);
    } catch {
        throw new Error("I couldn't reach the server. Check your connection and try again.");
    }
    let data = null;
    try {
        data = await response.json();
    } catch { /* not JSON, e.g. a proxy's error page */ }
    if (!response.ok) {
        const error = new Error(errorText(response, data));
        error.status = response.status;
        error.data = data;
        throw error;
    }
    return data;
}

function errorText(response, data) {
    if (data && typeof data.error === "string") return data.error;
    if (response.status === 413) return `That's too much paper: at most ${MAX_UPLOAD_MB} MB in all.`;
    return `The server answered ${response.status}. Please try again.`;
}

/** Disable a button and change its label while `work` runs. */
async function busy(button, label, work) {
    const old = button.textContent;
    button.disabled = true;
    button.textContent = label;
    document.body.classList.add("busy");
    try {
        return await work();
    } finally {
        button.disabled = false;
        button.textContent = old;
        document.body.classList.remove("busy");
    }
}

function showBanner(message, kind = "error") {
    const banner = $("banner");
    banner.className = kind === "info" ? "banner info" : "banner";
    clear(banner, message);
    banner.hidden = false;
    banner.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function hideBanner() {
    $("banner").hidden = true;
}

/** An error shown where the user is looking (inside a tab, before `before`), not at the top of the page. */
function inlineError(container, message, before = null) {
    clearInlineErrors(container);
    const node = el("div", { class: "banner inline-error", role: "alert" }, message);
    if (before) container.insertBefore(node, before);
    else container.prepend(node);
    return node;
}

function clearInlineErrors(container) {
    container.querySelectorAll(":scope > .inline-error").forEach((n) => n.remove());
}

function scrollTo(node) {
    node.scrollIntoView({ behavior: "smooth", block: "start" });
}

function table(columns, rows, { numeric = [], empty = "Nothing here." } = {}) {
    const head = el("thead", {}, el("tr", {}, columns.map((c, i) =>
        el("th", { scope: "col", class: numeric.includes(i) ? "num" : null }, c))));
    const body = el("tbody");
    if (!rows.length) body.append(el("tr", {}, el("td", { colspan: columns.length, class: "empty" }, empty)));
    for (const row of rows) {
        const tr = row instanceof Node ? row : el("tr", {}, row.map((cell, i) =>
            el("td", { class: numeric.includes(i) ? "num" : null }, cell)));
        body.append(tr);
    }
    return [head, body];
}

// ---------------- the red pen ----------------
/** A repeatable random generator (mulberry32), seeded from a string. */
function seeded(text) {
    let a = 2166136261;
    for (const ch of String(text)) a = Math.imul(a ^ ch.codePointAt(0), 16777619);
    return () => {
        a = (a + 0x6d2b79f5) | 0;
        let t = Math.imul(a ^ (a >>> 15), 1 | a);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
}
const between = (rand, lo, hi) => lo + rand() * (hi - lo);
const pick = (rand, list) => list[Math.floor(rand() * list.length)];
const tilt = (seed, max) => `--tilt: ${between(seeded(seed), -max, max).toFixed(2)}deg`;

/** A smooth path through the points (Catmull-Rom as cubic Béziers), like a pen stroke. */
function smoothPath(p) {
    const n = (v) => v.toFixed(1);
    let d = `M${n(p[0][0])} ${n(p[0][1])}`;
    for (let i = 0; i < p.length - 1; i++) {
        const p0 = p[i - 1] || p[i], p1 = p[i], p2 = p[i + 1], p3 = p[i + 2] || p2;
        d += ` C${n(p1[0] + (p2[0] - p0[0]) / 6)} ${n(p1[1] + (p2[1] - p0[1]) / 6)}` +
            ` ${n(p2[0] - (p3[0] - p1[0]) / 6)} ${n(p2[1] - (p3[1] - p1[1]) / 6)} ${n(p2[0])} ${n(p2[1])}`;
    }
    return d;
}

function wavyLine(rand, y, from, to, wobble) {
    const points = [];
    for (let i = 0; i <= 5; i++) points.push([from + (to - from) * i / 5, y + between(rand, -wobble, wobble)]);
    return points;
}

/** Each shape: [viewBox, [path, ...]]. The second path is drawn a moment after the first. */
const SHAPES = {
    circle(rand) {
        // an ellipse drawn in one go that overshoots its start, so the ends never quite meet
        const start = between(rand, 3.5, 4.1), sweep = Math.PI * 2 + between(rand, 0.35, 0.75);
        const drift = between(rand, -0.1, 0.1), turn = between(rand, -0.07, 0.07), points = [];
        for (let i = 0; i <= 16; i++) {
            const t = i / 16, a = start + sweep * t, grow = 1 + drift * t + between(rand, -0.025, 0.025);
            const x = 48 * grow * Math.cos(a), y = 17 * grow * Math.sin(a);
            points.push([50 + x * Math.cos(turn) - y * Math.sin(turn), 20 + x * Math.sin(turn) + y * Math.cos(turn)]);
        }
        return ["0 0 100 40", [smoothPath(points)]];
    },
    underline(rand) {
        const points = wavyLine(rand, 6, 1, 96, 1.8);
        points.push([99, between(rand, 1, 4)]);  // the little flick at the end
        return ["0 0 100 12", [smoothPath(points)]];
    },
    double(rand) {
        return ["0 0 100 16", [smoothPath(wavyLine(rand, 5, 0, 100, 1.4)),
            smoothPath(wavyLine(rand, 11, between(rand, 4, 12), between(rand, 86, 97), 1.4))]];
    },
    strike(rand) {
        const points = wavyLine(rand, 6, 0, 100, 1.6);
        points[0][1] += between(rand, 1, 3);
        return ["0 0 100 12", [smoothPath(points)]];
    },
    check(rand) {
        const j = () => between(rand, -1, 1);
        return ["0 0 24 24", [`M${3 + j()} ${13 + j()} L${9 + j()} ${19 + j()} Q${13 + j()} ${10 + j()} ${22 + j()} ${3 + j()}`]];
    },
    arrow(rand) {
        // a curved stroke from the note back towards the amount, then the arrowhead
        const shaft = [[38, 4 + between(rand, -1, 2)], [24, between(rand, 4, 8)], [12, between(rand, 12, 15)], [4, 18]];
        return ["0 0 40 26", [smoothPath(shaft), `M${11 + between(rand, -1, 1)} 12 L4 18 L${12 + between(rand, -1, 1)} 22`]];
    },
};

/** Start drawing a mark. The strokes keep their width when the mark is stretched
    (non-scaling-stroke), so their dashes are measured on screen: measure each stroke there. */
function draw(svg) {
    const m = svg.getScreenCTM();
    for (const path of svg.querySelectorAll("path")) {
        if (!m) break;
        const total = path.getTotalLength();
        let length = 0, last = null;
        for (let i = 0; i <= 32; i++) {
            const p = path.getPointAtLength((total * i) / 32);
            const x = m.a * p.x + m.c * p.y, y = m.b * p.x + m.d * p.y;
            if (last) length += Math.hypot(x - last[0], y - last[1]);
            last = [x, y];
        }
        length = Math.ceil(length * 1.05) + 2;
        path.style.strokeDasharray = `${length} ${length}`;
        path.style.strokeDashoffset = String(length);
        // once drawn, a plain stroke (it stays whole if the page is resized later)
        path.addEventListener("animationend", () => { path.style.strokeDasharray = "none"; }, { once: true });
    }
    svg.classList.add("seen");
}

const penWatcher = "IntersectionObserver" in window
    ? new IntersectionObserver((entries) => {
        for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            penWatcher.unobserve(entry.target);
            draw(entry.target);
        }
    }, { threshold: 0.5 })
    : null;

/** A hand-drawn mark that draws itself when it scrolls into view. */
function pen(kind, seedText, { delay = 0 } = {}) {
    const [box, paths] = SHAPES[kind](seeded(`${kind}:${seedText}`));
    const svg = svgEl("svg", { class: `pen pen-${kind}`, viewBox: box, preserveAspectRatio: "none",
        "aria-hidden": "true", focusable: "false" });
    if (delay) svg.style.setProperty("--delay", `${delay}ms`);
    for (const d of paths) svg.append(svgEl("path", { d, "vector-effect": "non-scaling-stroke" }));
    if (penWatcher) penWatcher.observe(svg);
    else svg.classList.add("seen");
    return svg;
}

/** Text with a pen mark on it. */
function ink(content, kind, seedText, options) {
    return el("span", { class: "inked" }, content, pen(kind, seedText, options));
}

// ---------------- sound (off unless you turn it on) ----------------
const SOUND_KEY = "bill-auditor-sound";
const sound = {
    on: stored(SOUND_KEY, "off") === "on",
    ctx: null,
    noiseBuffer: null,
    lastPrint: 0,
    audio() {
        if (!this.on) return null;
        const Context = window.AudioContext || window.webkitAudioContext;
        if (!Context) return null;
        this.ctx ||= new Context();
        if (this.ctx.state === "suspended") this.ctx.resume();
        return this.ctx;
    },
    noise(ctx) {
        if (!this.noiseBuffer) {
            this.noiseBuffer = ctx.createBuffer(1, ctx.sampleRate / 2, ctx.sampleRate);
            const data = this.noiseBuffer.getChannelData(0);
            for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
        }
        return this.noiseBuffer;
    },
    burst(ctx, at, { length, peak, filter, frequency, q = 1 }) {
        const source = ctx.createBufferSource();
        source.buffer = this.noise(ctx);
        const shape = ctx.createBiquadFilter();
        shape.type = filter;
        shape.frequency.value = frequency;
        shape.Q.value = q;
        const gain = ctx.createGain();
        gain.gain.setValueAtTime(0.0001, at);
        gain.gain.exponentialRampToValueAtTime(peak, at + 0.004);
        gain.gain.exponentialRampToValueAtTime(0.0001, at + length);
        source.connect(shape).connect(gain).connect(ctx.destination);
        source.start(at, Math.random() * 0.4, length + 0.02);
    },
    /** a dot-matrix printer line: a quick zzt-zzt-zzt */
    printer() {
        const ctx = this.audio();
        const now = performance.now();
        if (!ctx || now - this.lastPrint < 250) return;
        this.lastPrint = now;
        const t = ctx.currentTime + 0.01;
        for (let i = 0; i < 7; i++) {
            this.burst(ctx, t + i * 0.042, { length: 0.03, peak: 0.12, filter: "bandpass", frequency: 2300 + (i % 2) * 900, q: 3 });
        }
    },
    /** a rubber stamp landing */
    thunk() {
        const ctx = this.audio();
        if (!ctx) return;
        const t = ctx.currentTime + 0.01;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.frequency.setValueAtTime(150, t);
        osc.frequency.exponentialRampToValueAtTime(45, t + 0.18);
        gain.gain.setValueAtTime(0.5, t);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
        osc.connect(gain).connect(ctx.destination);
        osc.start(t);
        osc.stop(t + 0.25);
        this.burst(ctx, t, { length: 0.06, peak: 0.3, filter: "lowpass", frequency: 900 });
    },
};

function renderSoundButton() {
    const button = $("sound-btn");
    button.setAttribute("aria-pressed", String(sound.on));
    button.textContent = sound.on ? "🔊 sound on" : "🔇 sound off";
}

function toggleSound() {
    sound.on = !sound.on;
    store(SOUND_KEY, sound.on ? "on" : "off");
    renderSoundButton();
    sound.printer();
}

// ---------------- press and hold to stamp ----------------
/** The button approves only after being held down (mouse, touch, or Space/Enter) for HOLD_MS.
    A screen reader's click (no pointer, no key held) gets a plain "are you sure?" instead. */
function holdToApprove(button, onDone) {
    const label = button.querySelector(".hold-label");
    const text = label.textContent;
    let started = 0, frame = 0, done = false;
    const fill = (p) => button.style.setProperty("--p", p.toFixed(3));
    const tick = (now) => {
        const p = Math.min(1, (now - started) / HOLD_MS);
        fill(p);
        if (p >= 1) finish();
        else frame = requestAnimationFrame(tick);
    };
    const begin = () => {
        if (button.disabled || started || done) return;
        started = performance.now();
        button.classList.add("holding");
        label.textContent = "Keep holding…";
        frame = requestAnimationFrame(tick);
    };
    const stop = () => {
        if (!started || done) return;
        cancelAnimationFrame(frame);
        started = 0;
        button.classList.remove("holding");
        label.textContent = text;
        fill(0);
    };
    const finish = () => {
        done = true;
        started = 0;
        fill(1);
        button.classList.remove("holding");
        button.classList.add("stamped");
        label.textContent = "Stamped!";
        sound.thunk();
        setTimeout(async () => {
            try {
                await onDone();
            } finally {
                done = false;
                button.classList.remove("stamped");
                label.textContent = text;
                fill(0);
            }
        }, 280);
    };
    const holdKey = (e) => e.key === " " || e.key === "Enter";
    button.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        if (button.setPointerCapture) button.setPointerCapture(e.pointerId);
        begin();
    });
    ["pointerup", "pointercancel", "lostpointercapture"].forEach((type) => button.addEventListener(type, stop));
    button.addEventListener("contextmenu", (e) => e.preventDefault());
    button.addEventListener("keydown", (e) => {
        if (!holdKey(e)) return;
        e.preventDefault();
        if (!e.repeat) begin();
    });
    button.addEventListener("keyup", (e) => {
        if (!holdKey(e)) return;
        e.preventDefault();
        stop();
    });
    button.addEventListener("blur", stop);
    button.addEventListener("click", (e) => {
        if (e.detail !== 0 || done || button.disabled) return;  // a mouse or key click is handled as a hold
        if (window.confirm(button.dataset.confirm || "Approve?")) finish();
    });
}

function holdButton(id, confirmText) {
    return el("button", { type: "button", class: "btn stamp-btn hold", id, "data-confirm": confirmText },
        el("span", { class: "hold-fill", "aria-hidden": "true" }),
        el("span", { class: "hold-label" }, "Hold to approve"));
}

// ---------------- what a year of it buys ----------------
const UNIT_KEY = "bill-auditor-unit";
const UNITS = {
    latte: { icon: "☕", one: "latte", many: "lattes", price: 5.5 },
    burrito: { icon: "🌯", one: "burrito", many: "burritos", price: 11 },
    movie: { icon: "🎟️", one: "movie ticket", many: "movie tickets", price: 14 },
    pizza: { icon: "🍕", one: "pizza", many: "pizzas", price: 20 },
};

function inUnits(dollars) {
    const u = UNITS[page.unit];
    const n = Math.round(dollars / u.price);
    if (n < 1) return `less than one ${u.one}`;
    return `≈ ${n.toLocaleString("en-US")} ${n === 1 ? u.one : u.many} ${u.icon}`;
}

/** A conversion that updates itself when the unit changes. */
function unitsText(dollars, suffix = "") {
    return el("span", { class: "units", "data-dollars": String(dollars), "data-suffix": suffix }, inUnits(dollars) + suffix);
}

function setUnit(unit) {
    page.unit = unit;
    store(UNIT_KEY, unit);
    document.querySelectorAll("[data-dollars]").forEach((n) => {
        n.textContent = inUnits(Number(n.dataset.dollars)) + n.dataset.suffix;
    });
    document.querySelectorAll(".units-picker button").forEach((b) => {
        b.setAttribute("aria-pressed", String(b.dataset.unit === unit));
    });
    const note = document.querySelector(".units-price");
    if (note) note.textContent = unitPrice();
}

const unitPrice = () => `(at about ${money(UNITS[page.unit].price)} a ${UNITS[page.unit].one})`;

function unitsPicker() {
    return el("div", { class: "units-picker", role: "group", "aria-label": "Count it in" },
        el("span", {}, "count it in:"),
        Object.entries(UNITS).map(([id, u]) => el("button", {
            type: "button", "data-unit": id, "aria-pressed": String(id === page.unit), "aria-label": u.many,
            title: u.many, onclick: () => setUnit(id),
        }, u.icon)));
}

// ---------------- tabs ----------------
function setupTabs(tablist, onSelect) {
    const tabs = [...tablist.querySelectorAll('[role="tab"]')];
    const select = (tab, focus = false) => {
        for (const t of tabs) {
            const on = t === tab;
            t.setAttribute("aria-selected", String(on));
            t.tabIndex = on ? 0 : -1;
            $(t.getAttribute("aria-controls")).hidden = !on;
        }
        if (focus) tab.focus();
        if (onSelect) onSelect(tab);
    };
    tabs.forEach((tab) => {
        tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
        tab.addEventListener("click", () => select(tab));
        tab.addEventListener("keydown", (e) => {
            const i = tabs.indexOf(tab);
            const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
            if (next === undefined) return;
            e.preventDefault();
            select(tabs[(next + tabs.length) % tabs.length], true);
        });
    });
    return select;
}

// ---------------- footer: tokens and model ----------------
/** Update the token counts, decision log and model name (or just redraw them, with no data). */
function applyMeta(data) {
    if (data) {
        if ("tokens" in data) page.tokens = data.tokens;
        if ("decisions" in data) page.decisions = data.decisions;
        if ("model" in data) page.model = data.model;
    }
    const entries = Object.entries(page.tokens);
    clear($("tokens"), entries.length
        ? entries.map(([task, summary]) => el("li", {}, el("strong", {}, `${task}: `), summary))
        : el("li", { class: "muted" }, "Nothing yet."));
    $("model").textContent = page.model;
    renderDecisions();
}

// ---------------- 1. the desk: pick from the pile, or drop your own ----------------
let source = "sample";
let chosenFiles = [];
let samples = [];

function renderSamples(list) {
    samples = list;
    clear($("samples"), list.map((s, i) => {
        const sheet = el("label", { class: `sheet ${s.kind}`, style: tilt(`sheet${s.id}`, 3.2), draggable: "true" },
            el("input", { type: "radio", name: "sample", value: s.id, checked: i === 0, onchange: pickSample }),
            el("span", { class: "sheet-kind" }, s.kind === "csv" ? "csv file" : "pdf statements"),
            el("span", { class: "sheet-title" }, s.title),
            el("span", { class: "sheet-note" }, s.note),
            el("span", { class: "sheet-lines", "aria-hidden": "true" }),
            el("span", { class: "sheet-pick", "aria-hidden": "true" }, pick(seeded(s.id), ["this one!", "ooh, this", "try me"])),
            pen("circle", `sheet${s.id}`));
        sheet.addEventListener("dragstart", (e) => e.dataTransfer.setData("text/x-sample", s.id));
        return sheet;
    }));
    renderTray();
}

function pickedSample() {
    const input = document.querySelector('input[name="sample"]:checked');
    return input ? samples.find((s) => s.id === input.value) : null;
}

function pickSample() {
    source = "sample";
    chosenFiles = [];
    $("file-input").value = "";
    selectionChanged();
}

function setFiles(list) {
    const files = [...list].filter((f) => /\.(pdf|csv)$/i.test(f.name));
    const skipped = list.length - files.length;
    if (files.length) {
        source = "upload";
        chosenFiles = files;
        document.querySelectorAll('input[name="sample"]').forEach((input) => { input.checked = false; });
    }
    selectionChanged();
    if (skipped) $("file-list").append(el("li", { class: "muted" }, `${count(skipped, "file")} skipped: I only read PDF and CSV.`));
}

/** The inbox tray lists whatever is about to be read. */
function renderTray() {
    const sample = source === "sample" ? pickedSample() : null;
    clear($("file-list"), sample
        ? el("li", { style: tilt(sample.id, 1.5) }, `${sample.title} · ${sample.note} `, el("span", { class: "muted" }, "(made up)"))
        : chosenFiles.map((f) => el("li", { style: tilt(f.name, 1.5) }, `${f.name} `,
            el("span", { class: "muted" }, `(${Math.max(1, Math.round(f.size / 1024))} KB)`))));
}

/** Picking other statements hides the old review (the server keeps it until a new one replaces it). */
function selectionChanged() {
    renderTray();
    updateReviewButton();
    if (!$("step-review").hidden) $("step-review").hidden = true;
}

function updateReviewButton() {
    $("review-btn").disabled = source === "upload" ? chosenFiles.length === 0 : !pickedSample();
}

function uploadProblem() {
    const mb = 1024 * 1024;
    const big = chosenFiles.find((f) => f.size > MAX_FILE_MB * mb);
    if (big) return `${big.name} is larger than ${MAX_FILE_MB} MB.`;
    if (chosenFiles.reduce((total, f) => total + f.size, 0) > MAX_UPLOAD_MB * mb) {
        return `The files add up to more than ${MAX_UPLOAD_MB} MB.`;
    }
    const csv = chosenFiles.filter((f) => /\.csv$/i.test(f.name)).length;
    if (csv && chosenFiles.length > 1) return "Give me PDFs (one per month and account) or a single CSV, not both.";
    return null;
}

async function review() {
    hideBanner();
    const form = new FormData();
    if (source === "sample") {
        const picked = pickedSample();
        if (!picked) return showBanner("Pick a statement from the pile first.");
        form.append("sample", picked.id);
    } else {
        const problem = uploadProblem();
        if (problem) return showBanner(problem);
        chosenFiles.forEach((f) => form.append("files", f, f.name));
    }
    try {
        const plan = await busy($("review-btn"), "Reading…", () => api("/api/review", { method: "POST", form }));
        page.plan = plan;
        page.shownWords.clear();
        renderPlan();
        scrollTo($("step-review"));
    } catch (e) {
        showBanner(e.message);
    }
}

// ---------------- 2. review what will be sent ----------------
const hiddenWords = () => (page.plan ? page.plan.hidden : []);

/** Text with every "[hidden]" drawn as a marker bar. */
function redacted(text, swipe) {
    const nodes = [];
    text.split("[hidden]").forEach((part, i) => {
        if (i) nodes.push(el("span", { class: swipe ? "redacted swipe" : "redacted", role: "img", "aria-label": "blacked out" }));
        if (part) nodes.push(part);
    });
    return nodes;
}

function renderPlan() {
    const p = page.plan;
    $("step-review").hidden = !p;
    if (!p) return;
    clear($("review-tally"),
        line("Statements", p.source),
        line("Files", `${p.files.length} ${p.kind.toUpperCase()}`),
        line("Transactions", `about ${p.rows.toLocaleString("en-US")}`),
        line("AI calls", String(p.llm_calls)),
        line("Tokens", `about ${p.input_tokens.toLocaleString("en-US")} in + ${p.output_tokens.toLocaleString("en-US")} out`),
        line("Time", `about ${p.seconds} s`),
        line("Cost, roughly", p.cost, "total"),
        el("p", { class: "fine" }, "A rough guess from the model's list prices and the length of this text."));
    clear($("review-warnings"), p.warnings.map((w) => el("div", { class: "warning", role: "note" }, w)));
    $("hidden-box").hidden = p.kind !== "pdf";
    renderChips();
    renderPreviews();
    $("approve-btn").disabled = !page.keySet;
    page.swipe = false;
}

/** The hidden words, each drawn as a marker bar: they are the user's name and address, and
    screens get shared. "show" reveals one on this screen only. The bar's width does not
    follow the word's length. */
function renderChips() {
    const words = page.plan.hidden;
    clear($("hidden-chips"), words.length
        ? words.map((word, i) => {
            const shown = page.shownWords.has(word);
            const n = i + 1;
            return el("li", { style: tilt(word, 1.6) },
                shown ? el("span", {}, word)
                    : el("span", { class: "chip-bar", role: "img", "aria-label": `hidden word ${n}`,
                        style: `--w: ${between(seeded(word), 4.5, 8).toFixed(1)}em` }),
                el("button", { type: "button", class: "peek", "aria-pressed": String(shown),
                    "aria-label": `${shown ? "Hide" : "Show"} hidden word ${n} on this screen`,
                    title: shown ? "black it out again" : "show it (only on this screen)",
                    onclick: () => {
                        if (shown) page.shownWords.delete(word);
                        else page.shownWords.add(word);
                        renderChips();
                        $("hidden-chips").querySelectorAll(".peek")[i].focus();
                    } }, shown ? "hide" : "show"),
                el("button", { type: "button", "aria-label": `Let the AI see hidden word ${n} again`, title: "let the AI see it again",
                    onclick: () => setHidden(words.filter((w) => w !== word)) }, "×"));
        })
        : el("li", { class: "none" }, "nothing yet"));
}

/** The statements as the AI would read them. Opened ones stay open (and scrolled) when redrawn. */
function renderPreviews() {
    const p = page.plan;
    const open = new Map([...$("previews").querySelectorAll("details[open]")].map((d) =>
        [d.dataset.file, d.querySelector("pre") ? d.querySelector("pre").scrollTop : 0]));
    clear($("previews"), p.files.map((f) => {
        const label = f.kind === "pdf" ? `~${count(f.rows, "transaction")}` : "header + first 5 rows";
        const details = el("details", { "data-file": f.file },
            el("summary", {}, `What the AI will read: ${f.file} `, el("span", { class: "muted" }, `(${label})`)));
        const fillIn = () => {
            if (details.querySelector("pre")) return;
            details.append(el("pre", { class: "paper-text", tabindex: "0" }, redacted(f.text, page.swipe)));
        };
        details.addEventListener("toggle", () => { if (details.open) fillIn(); });  // long text: only when opened
        if (open.has(f.file)) {
            details.open = true;
            fillIn();
            requestAnimationFrame(() => { details.querySelector("pre").scrollTop = open.get(f.file); });
        }
        return details;
    }));
}

async function setHidden(words) {
    const box = $("hidden-box");
    box.setAttribute("aria-busy", "true");
    document.body.classList.add("busy");
    try {
        page.plan = await api("/api/review/hidden", { method: "POST", json: { hidden: words } });
        page.swipe = true;
        renderPlan();
    } catch (e) {
        showBanner(e.message);
    } finally {
        box.removeAttribute("aria-busy");
        document.body.classList.remove("busy");
    }
}

function addHidden(text) {
    const word = text.trim();
    if (!word || hiddenWords().some((w) => w.toLowerCase() === word.toLowerCase())) return;
    setHidden([...hiddenWords(), word]);
}

/** Select text in a statement preview, then black it out with the marker. */
function setupMarker() {
    const button = $("marker-btn");
    let picked = "";
    const hide = () => {
        button.hidden = true;
        picked = "";
    };
    const place = () => {
        const selection = window.getSelection();
        if (!selection || selection.isCollapsed || !selection.rangeCount || !page.plan || page.plan.kind !== "pdf") return hide();
        const range = selection.getRangeAt(0);
        const node = range.commonAncestorContainer;
        const pre = (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement).closest("pre.paper-text");
        const text = selection.toString().trim();
        const crossesBar = pre && [...pre.querySelectorAll(".redacted")].some((bar) => range.intersectsNode(bar));
        if (!pre || crossesBar || text.length < 2 || text.length > 80 || text.includes("\n")) return hide();
        picked = text;
        button.hidden = false;
        const rect = range.getBoundingClientRect();
        const left = rect.left + rect.width / 2 - button.offsetWidth / 2;
        button.style.left = `${Math.max(8, Math.min(window.innerWidth - button.offsetWidth - 8, left))}px`;
        button.style.top = `${rect.top > 64 ? rect.top - button.offsetHeight - 10 : rect.bottom + 10}px`;
    };
    document.addEventListener("selectionchange", place);
    // follow the selection when the page or the statement text scrolls
    window.addEventListener("scroll", () => { if (!button.hidden) place(); }, { passive: true, capture: true });
    button.addEventListener("pointerdown", (e) => e.preventDefault());  // keep the selection
    button.addEventListener("click", () => {
        const text = picked;
        window.getSelection().removeAllRanges();
        hide();
        if (text) addHidden(text);
    });
}

async function cancelReview() {
    try {
        applyMeta(await api("/api/review/cancel", { method: "POST" }));
    } catch (e) {
        return showBanner(e.message);
    }
    page.plan = null;
    renderPlan();
    scrollTo($("step-choose"));
}

// ---------------- the audit, printing ----------------
function progressLine(message) {
    const tape = $("progress-lines");
    tape.querySelectorAll(".current").forEach((n) => n.classList.remove("current"));
    tape.append(el("li", { class: "current" }, message));
    sound.printer();
}

function setRunning(running) {
    $("step-progress").hidden = !running;
    $("approve-btn").disabled = running || !page.keySet;
    if (running) $("review-btn").disabled = true;
    else updateReviewButton();
    if (running) {
        clear($("progress-lines"));
        $("step-review").hidden = true;
        $("results").hidden = true;
    }
}

async function approveAudit() {
    hideBanner();
    let response;
    try {
        response = await fetch("/api/audit", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ hidden: hiddenWords() }),
        });
    } catch {
        return showBanner("I couldn't reach the server. Check your connection and try again.");
    }
    if (!response.ok) {
        let data = null;
        try { data = await response.json(); } catch { /* not JSON */ }
        if (data && data.plan) {  // the hidden words changed: show the new preview first
            page.plan = data.plan;
            renderPlan();
            return showBanner(data.error, "info");
        }
        return showBanner(errorText(response, data));
    }

    page.results = null;
    page.answers = [];
    page.pending = page.cancellation = page.rejected = null;
    page.transactions = null;
    page.choices = {};
    setRunning(true);
    progressLine("Stamped. Sending the reviewed text to the AI…");
    scrollTo($("step-progress"));

    let finished = false;
    try {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        while (!finished) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let end;
            while ((end = buffer.indexOf("\n\n")) >= 0) {
                const chunk = buffer.slice(0, end);
                buffer = buffer.slice(end + 2);
                const data = chunk.split("\n").filter((l) => l.startsWith("data: ")).map((l) => l.slice(6)).join("\n");
                if (data) finished = handleAuditEvent(JSON.parse(data)) || finished;
            }
        }
    } catch { /* the connection dropped: the audit keeps running on the server */ }
    if (!finished) await waitForAudit();
}

/** Returns true when the audit is over. */
function handleAuditEvent(event) {
    if (event.type === "progress") {
        progressLine(event.message);
        return false;
    }
    setRunning(false);
    if (event.type === "done") {
        page.plan = null;
        page.results = event.results;
        page.justAudited = true;
        applyMeta(event);
        renderAll();
        selectResultsTab($("tab-audit"));
        scrollTo($("results"));
        setTimeout(() => sound.thunk(), 300);
    } else {
        renderPlan();  // the reviewed upload is kept: fix it, approve again, or cancel
        showBanner(event.message);
        api("/api/meta").then(applyMeta).catch(() => {});
    }
    return true;
}

/** After a reload, or a dropped connection, while the server is still auditing. */
async function waitForAudit() {
    setRunning(true);
    progressLine("Still working on it on the server. This page will catch up when it's done…");
    for (;;) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        let state;
        try {
            state = await api("/api/state");
        } catch {
            continue;
        }
        if (state.busy) continue;
        setRunning(false);
        loadState(state);
        if (page.results) scrollTo($("results"));
        else showBanner("The audit stopped before it finished. Check the statements and try again.");
        return;
    }
}

// ---------------- 3. results ----------------
let selectResultsTab = () => {};

function renderAll() {
    renderPlan();
    renderResults();
    renderAnswers();
    renderCancel();
    applyMeta(null);
}

function renderResults() {
    const r = page.results;
    $("results").hidden = !r;
    if (!r) return;
    $("results-source").textContent = r.source;
    const meta = [count(r.transactions, "transaction")];
    if (r.accounts.length > 1) {
        meta.push(`${r.accounts.length} accounts, read together`);
        if (r.transfers) meta.push(`${count(r.transfers, "payment")} between your own accounts (like paying a card from checking) not counted as spending`);
    }
    $("results-meta").textContent = meta.join(" · ");
    $("summary").textContent = r.summary;
    $("summary-fallback").hidden = r.summary_from_llm;

    clear($("left-out"), r.left_out.length ? el("div", { class: "warning", role: "note" },
        el("strong", {}, `Left out of this audit: ${count(r.left_out.length, "statement")}. `),
        "I couldn't prove their numbers, so everything below comes from the others.",
        el("ul", { class: "left-out-list" }, r.left_out.map((s) => el("li", {}, el("code", {}, s.file), `: ${s.why}`))))
        : null);

    const t = r.totals;
    clear($("totals"),
        line("Recurring charges", String(t.subscriptions)),
        line("Per month", money(t.monthly)),
        line("Per year", ink(money(t.yearly), "double", `total${t.yearly}`, { delay: 200 }), "total"),
        line("Money leaks", t.leaks ? ink(String(t.leaks), "circle", `leaks${t.leaks}`, { delay: 500 }) : "0",
            t.leaks ? "flagged" : ""),
        t.yearly ? el("p", { class: "hand-tip" }, "that's ", unitsText(t.yearly, " a year")) : null);

    renderLeaks(r);
    renderSorter();
    const usage = page.tokens["Upload + audit"];
    $("audit-tokens").textContent = usage ? `Tokens used: ${usage}` : "";
    renderHowRead(r);
    renderMerchants(r);
    page.justAudited = false;
}

/** A short note in the margin, worded from the finding. Notes next to each other never repeat. */
function marginNote(f, i) {
    const rand = seeded(`${f.kind}${f.merchant}${f.amount}`);
    const old = f.old_amount;
    const up = old ? f.amount - old : 0;
    const notes = {
        price_increase: old
            ? [`up ${money(up)}!`, `+${Math.round((up / old) * 100)}%, sneaky`, `was ${money(old)}, now ${money(f.amount)}`]
            : ["went up!", "sneaky price hike"],
        duplicate: ["charged twice?!", "twice. really?", "double dip"],
        paid_twice: ["paying for it twice", "one thing, two cards", "×2. pick one?"],
        trial_converted: old !== null && old !== undefined
            ? [`“free” trial, now ${money(f.amount)}`, "trial quietly went paid", `${money(old)} trial… then this`]
            : ["the trial went paid", "not free anymore"],
    }[f.kind] || ["look at this one"];
    return notes[(Math.floor(rand() * notes.length) + i) % notes.length];
}

function renderLeaks(r) {
    clear($("leaks"), r.leaks.length ? r.leaks.map((f, i) => {
        const seed = `${f.merchant}${f.kind}${i}`;
        const amount = el("span", { class: "leak-amount" },
            f.old_amount !== null && f.old_amount !== undefined && f.kind === "price_increase"
                ? el("span", { class: "leak-old" }, ink(el("span", { class: "muted" }, money(f.old_amount)), "strike", seed, { delay: 100 }))
                : null,
            ink(money(f.amount), "circle", seed, { delay: 250 }));
        return el("li", { class: "leak" },
            el("div", {},
                el("div", { class: "leak-kind" }, f.label),
                el("div", { class: "leak-merchant" }, f.merchant),
                el("p", { class: "leak-detail" }, f.detail),
                f.account ? el("p", { class: "leak-account" }, `on ${f.account}`) : null),
            amount,
            el("p", { class: "margin-note", style: tilt(seed, 4) }, pen("arrow", seed, { delay: 700 }), marginNote(f, i)));
    })
        : el("li", { class: "no-leaks" }, ink("Nothing sneaky.", "underline", "no-leaks"),
            " No double charges, price hikes or trials that turned paid."));
}

// ---------------- keep it or cut it ----------------
const choiceOf = (id) => page.choices[String(id)] || null;
const CHOICE_LABELS = { keep: "Keep", cut: "Cut", unsure: "Not sure" };

function subNote(s, choice) {
    const rand = seeded(`${choice}${s.merchant}`);
    return {
        keep: () => pick(rand, ["worth it", "keeper", "fine, it stays", "yes, I use this"]),
        cut: () => pick(rand, [`bye! that's ${money(s.yearly)} a year`, `so long, ${money(s.yearly)}/yr`, "cut! ✂"]),
        unsure: () => pick(rand, ["hmm… sleep on it", "do I even use this?", "maybe?"]),
    }[choice]();
}

function subCard(s) {
    const choice = choiceOf(s.id);
    const head = el("div", { class: "sub-head" },
        el("span", {}, s.merchant),
        el("span", { class: "sub-price" }, choice === "cut" ? ink(money(s.amount), "strike", s.merchant) : money(s.amount),
            el("small", {}, ` ${s.period || ""}`)),
        choice === "keep" ? pen("check", s.merchant) : null);
    const flags = [...s.flags.map((f) => el("span", { class: "flag" }, f)),
        s.unclear ? el("span", { class: "flag unclear", title: "I wasn't sure about this merchant's name: worth a check" }, "name unclear?") : null];
    const meta = [s.first_date ? `since ${monthOf(s.first_date)}` : null, count(s.charges, "charge"),
        `${money(s.total_paid)} so far`, s.account].filter(Boolean).join(" · ");
    return el("li", { class: "sub-card", "data-id": String(s.id), "data-choice": choice, style: tilt(`card${s.merchant}`, 1.3) },
        choice === "unsure" ? el("span", { class: "question-mark", "aria-hidden": "true" }, "?") : null,
        head,
        flags.some(Boolean) ? el("div", { class: "sub-flags" }, flags) : null,
        el("p", { class: "sub-meta" }, meta),
        el("p", { class: "sub-year" }, `${money(s.yearly)} a year `, unitsText(s.yearly)),
        choice ? el("p", { class: "sub-note" }, subNote(s, choice)) : null,
        el("div", { class: "choice", role: "group", "aria-label": `Keep or cut ${s.merchant}?` },
            Object.entries(CHOICE_LABELS).map(([value, label]) => el("button", {
                type: "button", "data-choice": value, "aria-pressed": String(choice === value),
                onclick: () => setChoice(s, value),
            }, label))));
}

function renderSorter() {
    const subs = page.results.subscriptions;
    clear($("subs"), subs.length ? subs.map(subCard) : el("li", { class: "empty" }, "No recurring charges found."));
    renderSavings();
}

function updateCard(s) {
    const old = $("subs").querySelector(`[data-id="${s.id}"]`);
    if (!old) return;
    const focused = old.contains(document.activeElement) ? document.activeElement.dataset.choice : null;
    const card = subCard(s);
    old.replaceWith(card);
    if (focused) card.querySelector(`.choice [data-choice="${focused}"]`).focus();
}

async function setChoice(s, value) {
    const before = choiceOf(s.id);
    const next = before === value ? null : value;  // pressing it again takes it back
    const show = (choice) => {
        if (choice) page.choices[String(s.id)] = choice;
        else delete page.choices[String(s.id)];
        updateCard(s);
        renderSavings();
        renderCutList();
    };
    show(next);
    clearInlineErrors($("panel-audit"));
    try {
        page.choices = (await api("/api/choice", { method: "POST", json: { subscription: s.id, choice: next } })).choices;
    } catch (e) {
        show(before);
        inlineError($("panel-audit"), e.message, $("subs").closest(".sorter"));
    }
}

/** The savings receipt: it prints a line for everything you cut. */
function renderSavings() {
    const subs = page.results.subscriptions;
    const box = $("savings");
    box.hidden = !subs.length;
    if (!subs.length) return clear(box);
    const cut = subs.filter((s) => choiceOf(s.id) === "cut");
    const yearly = sum(cut.map((s) => s.yearly));
    const decided = (c) => subs.filter((s) => choiceOf(s.id) === c).length;
    const left = subs.length - decided("keep") - decided("cut") - decided("unsure");
    clear(box,
        el("h4", {}, "If you cut these"),
        cut.length
            ? el("ul", { class: "tape" }, cut.map((s) => el("li", {}, line(s.merchant, money(s.yearly)))))
            : el("p", { class: "empty-tape" }, "Nothing cut yet. Hit “Cut” on anything you could live without."),
        line("a month", money(yearly / 12)),
        line("a year", money(yearly), "total"),
        cut.length ? el("p", { class: "in-units" }, unitsText(yearly, " a year")) : null,
        unitsPicker(),
        el("p", { class: "fine units-price" }, unitPrice()),
        el("p", { class: "fine" }, `kept ${decided("keep")} · cut ${decided("cut")} · not sure ${decided("unsure")}` +
            (left ? ` · ${left} to go` : " · all sorted!")),
        cut.length ? el("button", { type: "button", class: "btn primary", onclick: () => {
            selectResultsTab($("tab-cancel"));
            scrollTo($("results"));
        } }, `Cancel ${cut.length === 1 ? "it" : `these ${cut.length}`} →`) : null);
}

// ---------------- how it was read ----------------
function renderHowRead(r) {
    const body = $("how-read-body");
    if (r.statements.length) {
        const rows = r.statements.map((s) => [s.file, s.account || "", s.period, money(s.opening), money(s.closing),
            String(s.transactions), s.reconciled ? "✓ adds up" : "not printed", s.retried ? "yes" : "", s.note || ""]);
        clear(body,
            el("p", { class: "fine" }, "I pulled the text out of each PDF on this server and masked the account numbers. " +
                "The AI copied out the transactions; then plain code checked every date, amount and description " +
                "against the PDF text, and that opening balance + transactions = closing balance."),
            el("div", { class: "table-wrap" }, el("table", { class: "ledger nowrap" },
                table(["File", "Account", "Period", "Opening", "Closing", "Transactions", "Balance check", "Retried", "Note"],
                    rows, { numeric: [3, 4, 5] }))));
    } else {
        const mapping = Object.entries(r.mapping || {}).filter(([, v]) => v !== null);
        clear(body,
            el("p", { class: "fine" }, "The AI picked which column is which; plain code checked its picks."),
            el("div", { class: "table-wrap" }, el("table", { class: "ledger" },
                table(["Field", "Value"], mapping.map(([k, v]) => [k, String(v)])))));
    }
    for (const note of r.notes) body.append(el("div", { class: "warning", role: "note" }, note));
}

function renderMerchants(r) {
    const review = r.merchants.filter((m) => m.needs_review).length;
    clear($("merchants-body"),
        el("p", { class: "fine" }, `${count(r.raw_descriptions, "raw description")} → ${count(r.merchants.length, "merchant")}` +
            (review ? `. The ${review} marked ? are guesses I'm less sure of: worth a look.` : ".")),
        el("div", { class: "table-wrap tall" }, el("table", { class: "ledger" },
            table(["Merchant", "Category", "Transactions", "Confidence", "Variants", "Check"],
                r.merchants.map((m) => [m.merchant, m.category, String(m.transactions), m.confidence.toFixed(2),
                    m.variants.join(" | "), m.needs_review ? "?" : ""]),
                { numeric: [2, 3] }))));
}

// ---------------- ask (Text2SQL + a pencil chart) ----------------
function renderExamples(examples) {
    clear($("examples"), examples.map((q) => el("button", {
        type: "button", class: "sticky-chip", style: tilt(q, 2.5), onclick: () => askQuestion(q),
    }, q)));
}

function renderAnswers() {
    // a chart drawn in a hidden tab gets no width: draw it again when the tab is opened
    page.redrawAnswers = $("results").hidden || $("panel-ask").hidden;
    clear($("answers"), page.answers.slice(0, ANSWERS_SHOWN).map((a, i) => renderAnswer(a, i === 0)));
}

function renderAnswer(a, latest) {
    const body = el("div", { class: "answer-body" }, el("p", { class: "answer-a" }, a.answer));
    const node = el("article", { class: "answer" }, el("h3", { class: "answer-q" }, a.question), body);
    let drawn = false;
    if (a.chart && window.vegaEmbed) {
        const box = el("div", { class: "chart" });
        body.append(box);
        drawn = true;
        window.vegaEmbed(box, a.chart, { actions: false, renderer: "svg" }).catch(() => box.remove());
    }
    if (a.sql) {
        body.append(el("details", {}, el("summary", {}, "The query I ran"),
            el("pre", { class: "sql" }, a.sql),
            el("p", { class: "fine" }, `Attempts: ${a.attempts} (read-only check + read-only connection)`),
            a.errors.map((err) => el("p", { class: "fine" }, `Tried again after: ${err}`))));
    }
    if (a.table && a.table.columns.length) {
        const t = a.table;
        const more = t.total > t.rows.length ? ` (first ${t.rows.length} of ${t.total})` : "";
        const numeric = t.columns.map((_, i) => i).filter((i) => t.rows.some((r) => typeof r[i] === "number"));
        body.append(el("details", { open: !drawn && t.total <= 20 },
            el("summary", {}, `The numbers: ${count(t.total, "row")}${more}`),
            el("div", { class: "table-wrap" }, el("table", { class: "ledger" },
                table(t.columns, t.rows.map((r) => r.map(formatCell)), { numeric, empty: "No rows." })))));
    }
    if (latest && a.tokens) body.append(el("p", { class: "fine" }, `Tokens used: ${a.tokens}`));
    return node;
}

function formatCell(v) {
    if (v === null || v === undefined) return "";
    if (typeof v === "boolean") return v ? "yes" : "";
    if (typeof v === "number" && !Number.isInteger(v)) return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return String(v);
}

async function askQuestion(question) {
    question = question.trim();
    if (!question) return;
    const panel = $("panel-ask");
    clearInlineErrors(panel);
    const submit = $("ask-form").querySelector('button[type="submit"]');
    const thinking = el("article", { class: "answer thinking", role: "status" },
        el("h3", { class: "answer-q" }, question),
        el("div", { class: "answer-body" }, el("p", { class: "answer-a" }, "Writing a query and running it…")));
    $("answers").prepend(thinking);
    $("question").value = "";
    $("examples").querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
        const data = await busy(submit, "Thinking…", () => api("/api/ask", { method: "POST", json: { question } }));
        page.answers = [data.answer, ...page.answers];
        applyMeta(data);
        renderAnswers();
    } catch (e) {
        thinking.remove();
        $("question").value = question;
        inlineError(panel, e.message, $("answers"));
    } finally {
        $("examples").querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
}

// ---------------- cancel, with your stamp ----------------
function renderCancel() {
    const r = page.results;
    if (!r) return;
    const select = $("cancel-select");
    const picked = select.value;
    clear(select, r.subscriptions.map((s) => el("option", { value: String(s.id) },
        `${s.merchant} · ${money(s.amount)} ${s.period || ""}${s.account ? ` · ${s.account}` : ""}`)));
    if (picked && [...select.options].some((o) => o.value === picked)) select.value = picked;
    const none = !r.subscriptions.length;
    $("cancel-picker").hidden = none;
    const panel = $("panel-cancel");
    panel.querySelectorAll(":scope > .no-subs").forEach((n) => n.remove());
    if (none) $("cancel-picker").after(el("p", { class: "no-subs empty" }, "I didn't find any subscriptions in these statements."));
    renderCutList();
    renderApproval();
    renderCancellation();
    renderDecisions();
}

function renderCutList() {
    const r = page.results;
    const box = $("cut-list");
    box.hidden = !r || !r.subscriptions.length;
    if (box.hidden) return clear(box);
    const cut = r.subscriptions.filter((s) => choiceOf(s.id) === "cut");
    clear(box, el("h3", {}, "Your cut list"), cut.length
        ? el("ul", {}, cut.map((s) => {
            const button = el("button", { type: "button", class: "btn small" }, "Where do I cancel this?");
            button.addEventListener("click", () => proposeCancel(s.id, button));
            return el("li", {},
                el("span", { class: "cut-name" }, ink(s.merchant, "strike", `cutlist${s.merchant}`)),
                el("span", { class: "cut-year" }, `${money(s.amount)} ${s.period || ""} · ${money(s.yearly)} a year`),
                button);
        }))
        : el("p", { class: "empty-tape" }, "Empty so far. Mark things “Cut” in The leaks tab and they'll land here."));
}

function renderApproval() {
    const p = page.pending;
    const slip = $("approval");
    slip.hidden = !p;
    if (!p) return clear(slip);
    const approve = holdButton("approve-cancel", `Let the agent look up how to cancel ${p.merchant}?`);
    holdToApprove(approve, approveCancel);
    clear(slip,
        el("h3", {}, "Okay to look this up?"),
        el("p", { class: "fine" }, "I stopped right before using my tool. Nothing happens until you stamp it."),
        el("dl", {},
            el("dt", {}, "Subscription"), el("dd", {}, `${p.merchant} · ${money(p.amount)} ${p.period || ""}`),
            p.account ? [el("dt", {}, "Account"), el("dd", {}, p.account)] : null,
            el("dt", {}, "Billed as"), el("dd", {}, p.billed_as),
            el("dt", {}, "Cancel with"), el("dd", {}, el("strong", {}, p.platform)),
            el("dt", {}, "Tool"), el("dd", {}, p.tool_name),
            el("dt", {}, "Arguments"), el("dd", {}, p.arguments),
            el("dt", {}, "Sends"), el("dd", {}, "Nothing. It only works out how you cancel.")),
        el("div", { class: "actions" },
            approve,
            el("button", { type: "button", class: "btn danger", id: "reject-cancel", onclick: rejectCancel }, "No thanks"),
            el("span", { class: "hand-tip" }, "press and hold the stamp")));
}

function renderCancellation() {
    const box = $("cancel-result");
    const c = page.cancellation;
    if (page.rejected && !c) {
        box.hidden = false;
        return clear(box, el("div", { class: "result-card" },
            stamp("Rejected", "big thunk"),
            el("p", {}, `Fine by me. Nothing was prepared for ${page.rejected}.`)));
    }
    box.hidden = !c;
    if (!c) return clear(box);
    const link = /^https:\/\//i.test(c.url || "")
        ? el("p", { class: "fine" }, el("a", { href: c.url, target: "_blank", rel: "noopener noreferrer" }, "Official help page"),
            c.checked ? ` · checked ${c.checked}` : "")
        : null;
    let email;
    if (c.email) {
        const subject = el("input", { type: "text", id: "email-subject", value: c.subject || "" });
        const body = el("textarea", { id: "email-body", spellcheck: "true" });
        body.value = c.email;
        const copy = el("button", { type: "button", class: "btn small" }, "Copy email");
        copy.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(`Subject: ${subject.value}\n\n${body.value}`);
                copy.textContent = "Copied ✓";
            } catch {
                body.select();
                copy.textContent = "Press ⌘C / Ctrl+C to copy";
            }
            setTimeout(() => { copy.textContent = "Copy email"; }, 2500);
        });
        email = el("div", { class: "email-box" },
            el("h4", {}, "Email draft ", el("span", { class: "muted" }, "(not sent: copy it and send it yourself)")),
            el("label", { for: "email-subject", class: "fine" }, "Subject"), subject,
            el("label", { for: "email-body", class: "fine" }, "Email"), body,
            el("div", {}, copy));
    } else if (c.email_can_help) {
        email = el("div", { class: "email-box" },
            el("p", { class: "fine" }, "Rather cancel in writing? I can draft an email to them for you."),
            el("div", {}, el("button", { type: "button", class: "btn small", id: "email-btn", onclick: draftEmail },
                "Draft a cancellation email (optional)")));
    } else {
        email = el("p", { class: "fine" }, `No email needed: you cancel it with ${c.platform} yourself, using the steps above.`);
    }
    const usage = page.tokens["Last cancellation"];
    clear(box, el("div", { class: "result-card" },
        stamp("Approved", `blue big${page.justApproved ? " thunk" : ""}`),
        el("p", { class: "where" }, el("span", {}, `Where to cancel ${c.merchant}: `),
            el("span", { class: "where-platform" }, ink(c.platform, "underline", `where${c.platform}`))),
        el("p", {}, c.summary),
        el("p", { class: "fine" }, "Billed as ", el("code", {}, c.billed_as), `. ${c.why}`),
        el("h4", {}, "Steps"),
        el("ol", { class: "steps" }, c.steps.map((s) => el("li", {}, s))),
        link, email,
        usage ? el("p", { class: "fine" }, `Tokens used: ${usage}`) : null));
    page.justApproved = false;
}

function renderDecisions() {
    const decided = { approved: "stamp-blue-text", rejected: "red-text", cancelled: "red-text", requested: "muted" };
    clear($("decisions"), table(["Time", "Merchant", "Action", "Your call"],
        page.decisions.map((d) => el("tr", {},
            el("td", {}, d.time), el("td", {}, d.merchant), el("td", {}, d.action),
            el("td", {}, el("span", { class: decided[d.decision] || "" }, d.decision)))),
        { empty: "Nothing decided yet." }));
}

function cancelError(e) {
    inlineError($("panel-cancel"), e.message, $("approval"));
}

async function proposeCancel(id = Number($("cancel-select").value), button = $("propose-btn")) {
    clearInlineErrors($("panel-cancel"));
    $("cancel-select").value = String(id);
    try {
        const data = await busy(button, "Asking the agent…", () =>
            api("/api/cancel/propose", { method: "POST", json: { subscription: id } }));
        page.pending = data.pending;
        page.cancellation = page.rejected = null;
        applyMeta(data);
        renderCancel();
        $("approval").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (e) {
        cancelError(e);
    }
}

async function approveCancel() {
    $("reject-cancel").disabled = true;
    $("approve-cancel").disabled = true;
    document.body.classList.add("busy");
    try {
        const data = await api("/api/cancel/approve", { method: "POST" });
        page.pending = null;
        page.cancellation = data.cancellation;
        page.justApproved = true;
        applyMeta(data);
        renderCancel();
    } catch (e) {
        // the server dropped the paused run: ask again
        page.pending = null;
        renderCancel();
        cancelError(e);
    } finally {
        document.body.classList.remove("busy");
    }
}

async function rejectCancel() {
    try {
        const data = await busy($("reject-cancel"), "Okay…", () => api("/api/cancel/reject", { method: "POST" }));
        page.pending = null;
        page.rejected = data.rejected;
        applyMeta(data);
        renderCancel();
        sound.thunk();
    } catch (e) {
        page.pending = null;
        renderCancel();
        cancelError(e);
    }
}

async function draftEmail() {
    try {
        const data = await busy($("email-btn"), "Writing it…", () => api("/api/cancel/email", { method: "POST" }));
        page.cancellation = data.cancellation;
        applyMeta(data);
        renderCancel();
    } catch (e) {
        cancelError(e);
    }
}

// ---------------- every transaction ----------------
async function loadTransactions() {
    if (page.transactions) return renderTransactions();
    $("tx-count").textContent = "Loading…";
    try {
        page.transactions = await api("/api/transactions");
        renderTransactions();
    } catch (e) {
        $("tx-count").textContent = "";
        inlineError($("panel-data"), e.message, $("tx-table").parentNode);
    }
}

function renderTransactions() {
    const t = page.transactions;
    if (!t) return;
    const query = $("tx-filter").value.trim().toLowerCase();
    const matches = query
        ? t.rows.filter((r) => r.some((v) => v !== null && String(v).toLowerCase().includes(query)))
        : t.rows;
    const amount = t.columns.indexOf("amount");
    const numeric = t.columns.map((_, i) => i).filter((i) => t.rows.some((r) => typeof r[i] === "number"));
    const shown = matches.slice(0, TX_SHOWN);
    $("tx-count").textContent = (query ? `${matches.length.toLocaleString("en-US")} of ` : "") +
        count(t.total, "transaction") + (matches.length > TX_SHOWN ? ` (showing the first ${TX_SHOWN}: filter to narrow it down)` : "");
    clear($("tx-table"), table(t.columns, shown.map((r) => el("tr", {}, r.map((v, i) =>
        el("td", { class: [numeric.includes(i) ? "num" : "", i === amount && v > 0 ? "pos" : ""].join(" ").trim() || null },
            i === amount && typeof v === "number" ? (v < 0 ? "−" : "+") + Math.abs(v).toFixed(2) : formatCell(v))))),
    { numeric, empty: query ? "Nothing matches." : "No transactions." }));
}

// ---------------- start ----------------
function loadState(state) {
    page.keySet = state.key_set;
    page.plan = state.plan;
    page.results = state.results;
    page.answers = state.answers || [];
    page.pending = state.pending;
    page.cancellation = state.cancellation;
    page.rejected = state.rejected;
    page.choices = state.choices || {};
    page.transactions = null;
    applyMeta(state);
    renderAll();
}

function setupTray() {
    $("file-input").addEventListener("change", (e) => setFiles(e.target.files));
    const zone = $("dropzone");
    ["dragenter", "dragover"].forEach((type) => zone.addEventListener(type, (e) => {
        e.preventDefault();
        zone.classList.add("over");
    }));
    ["dragleave", "dragend"].forEach((type) => zone.addEventListener(type, () => zone.classList.remove("over")));
    zone.addEventListener("drop", (e) => {
        e.preventDefault();
        zone.classList.remove("over");
        const sample = e.dataTransfer && e.dataTransfer.getData("text/x-sample");
        if (sample) {  // a sheet from the pile, dropped in the tray
            const input = document.querySelector(`input[name="sample"][value="${CSS.escape(sample)}"]`);
            if (input) {
                input.checked = true;
                pickSample();
            }
        } else if (e.dataTransfer && e.dataTransfer.files.length) {
            setFiles(e.dataTransfer.files);
        }
    });
}

async function start() {
    $("title-leaks").append(pen("underline", "title", { delay: 400 }));
    selectResultsTab = setupTabs(document.querySelector("#results .folder-tabs"), (tab) => {
        if (tab.id === "tab-data") loadTransactions();
        if (tab.id === "tab-ask" && page.redrawAnswers) renderAnswers();
    });
    setupTray();
    setupMarker();
    page.unit = UNITS[stored(UNIT_KEY, "burrito")] ? stored(UNIT_KEY, "burrito") : "burrito";
    renderSoundButton();

    $("sound-btn").addEventListener("click", toggleSound);
    $("review-btn").addEventListener("click", review);
    $("cancel-review-btn").addEventListener("click", cancelReview);
    holdToApprove($("approve-btn"), approveAudit);
    $("hidden-add").addEventListener("submit", (e) => {
        e.preventDefault();
        addHidden($("hidden-new").value);
        $("hidden-new").value = "";
    });
    $("ask-form").addEventListener("submit", (e) => {
        e.preventDefault();
        askQuestion($("question").value);
    });
    $("propose-btn").addEventListener("click", () => proposeCancel());
    $("tx-filter").addEventListener("input", renderTransactions);

    let state;
    try {
        state = await api("/api/state");
    } catch (e) {
        return showBanner(e.message);
    }
    renderSamples(state.samples);
    renderExamples(state.examples);
    loadState(state);
    updateReviewButton();
    if (!state.key_set) {
        showBanner("The OpenAI key isn't set on the server, so I can't run the audit. You can still look at " +
            "what would be sent. Set OPENAI_API_KEY (in .env locally, or the secret on Cloud Run) and restart.");
    }
    if (state.busy) waitForAudit();
}

start();
