"""Read-only gas-system schematic and browser-side historical playback."""
import html
import json


VALVES = {
    1: (975, 682), 2: (975, 640), 3: (975, 585), 4: (975, 540), 5: (975, 487),
    6: (975, 434), 7: (975, 404), 8: (975, 367), 9: (975, 330), 10: (975, 274),
    11: (975, 237), 12: (975, 194), 13: (975, 153), 14: (925, 640),
    15: (832, 434), 16: (873, 237), 17: (785, 237), 18: (715, 237),
    19: (557, 600), 20: (531, 404), 21: (480, 552), 22: (411, 552),
    23: (500, 367), 24: (531, 237), 25: (302, 600), 26: (222, 552),
    27: (155, 434), 28: (155, 367), 29: (155, 552), 30: (452, 237),
}

# Pipes follow the supplied gas-handling diagram; crossing paths are not joined.
PIPES = (
    "M110 76 V120 H30 V697 H557 V600",
    "M230 76 V155 H58 V645 H302 V600",
    "M370 52 H302 V211 H155 V600 H302",
    "M378 109 V237 H1050 M715 237 V153 H975",
    "M155 367 H660 V330 H975",
    "M155 434 H293 M312 434 H975 M832 434 V682 H1150",
    "M155 434 V367 M155 434 V600 M222 600 V520 H155",
    "M302 367 V600 M411 434 V600 H557 M480 600 V520 H411",
    "M557 434 V600 M531 434 V404 H975",
    "M500 367 V280 H715 V237",
    "M531 237 V268 H155",
    "M660 330 V367 H975",
    "M873 237 V194 H975 M873 237 V640 H925",
    "M873 237 H1050 M785 237 H1050",
    "M975 194 H1150 M975 153 H1060 V404 H1150",
    "M975 274 V640 M975 274 H1040 M975 330 H1040 M975 367 H1040",
    "M975 404 H1040 M975 434 H1040 M975 540 H1040 M975 585 H1040 M975 640 H1040",
    "M925 640 H975 M975 682 H1150",
    "M1040 237 H1060 V404 H1040 M1060 434 V682",
    "M1080 274 H1150 M1080 330 H1150 M1080 367 H1150",
    "M1080 434 H1150 M1080 540 H1150 M1080 585 H1110 V640 H1150 M1040 640 H1080",
)

METERS = {
    "MFC1": (1010, 640), "MFC2": (1010, 585), "MFC3": (1010, 540),
    "MFC4": (1010, 404), "MFC5": (1010, 153), "MFC6": (615, 237),
    "MFC7": (557, 515), "MFC8": (302, 515), "MFC9": (1112, 434),
    "MFC10": (1112, 274), "MFC11": (1112, 367), "MFC12": (1112, 330),
    "PT1": (580, 580), "PT2": (326, 580), "PT4": (390, 465),
    "PT5": (135, 465), "PT6": (495, 215), "PT7": (768, 413),
    "PT8": (619, 345), "PT9": (646, 215),
    "PC1": (620, 434), "PC2": (580, 367),
    "VC1": (720, 434), "VC2": (735, 367), "VC3": (735, 330),
}


def _key(label):
    if label.startswith("MFC"):
        return f"gas.MFC.{label}.Value"
    if label.startswith("PC"):
        return f"gas.VPC.V{label}.Value"
    return f"gas.{label[:2]}.{label}"


def schematic_svg():
    parts = [
        '<svg viewBox="0 0 1320 725" role="img" aria-label="Gas system schematic: '
        'holder and scope lines, valves, flow and pressure instruments, and gas sources">',
        '<rect width="1320" height="725" rx="8" fill="#141b22"/>',
        '<g fill="none" stroke="#aab9c7" stroke-width="3" stroke-linejoin="round">',
    ]
    parts.extend(f'<path d="{path}"/>' for path in PIPES)
    parts.append('</g><g class="static-label">')
    for x, y, label in [
        (79, 68, "Holder 2"), (200, 68, "Holder 1"), (350, 48, "Vent"),
        (354, 105, "Scope"), (1155, 194, "N2"), (1155, 404, "H2"),
        (1155, 682, "O2"),
    ]:
        parts.append(f'<text x="{x}" y="{y}">{html.escape(label)}</text>')
    parts.append('</g>')
    for number, (x, y) in VALVES.items():
        key = f"gas.Valves.SV{number}"
        parts.append(
            f'<g class="valve" data-key="{key}" transform="translate({x} {y})">'
            f'<title>SV{number}: unknown</title><circle r="8" fill="#75808a" stroke="#eef3f6" stroke-width="1.5"/>'
            f'<text x="-10" y="-13">SV{number}</text></g>'
        )
    for label, (x, y) in METERS.items():
        key = _key(label)
        parts.append(
            f'<g class="meter" data-key="{key}" data-label="{label}" transform="translate({x} {y})">'
            f'<title>{label}: unknown</title><rect x="-20" y="-9" width="40" height="18" rx="3"/>'
            f'<text class="value" text-anchor="middle" y="4">--</text>'
            f'<text class="meter-label" text-anchor="middle" y="22">{label}</text></g>'
        )
    for number, y in [(10, 274), (12, 330), (11, 367), (9, 434), (3, 540), (2, 585), (1, 640)]:
        parts.append(f'<text class="source" data-mfc="{number}" x="1155" y="{y + 4}">MFC{number}</text>')
    parts.append("</svg>")
    return "".join(parts)


def update_button(experiment, image_channel, image_times, channel):
    data = json.dumps({
        "experiment": experiment, "imageChannel": image_channel,
        "times": image_times, "channel": channel,
    }).replace("<", "\\u003c")
    return """<button id="update" style="font:14px sans-serif;padding:7px 12px;cursor:pointer">
Update schematic</button><script>
const config = DATA;
document.getElementById("update").onclick = () => {
  let index = 0;
  if (config.imageChannel) {
    try { index = Number(localStorage.getItem(config.imageChannel)) || 0; } catch (error) {
      console.warn("Could not read the image selection", error);
    }
  }
  index = Math.max(0, Math.min(index, config.times.length - 1));
  const message = {experiment: config.experiment, time: config.times[index] || null};
  try { localStorage.setItem(config.channel, JSON.stringify(message)); } catch (error) {
    console.warn("Could not save the schematic selection", error);
  }
  new BroadcastChannel(config.channel).postMessage(message);
};
</script>""".replace("DATA", data)


def schematic_html(experiments, channel):
    data = json.dumps({"experiments": experiments, "channel": channel}, allow_nan=False).replace("<", "\\u003c")
    return """<!doctype html><html><head><meta charset="utf-8"><style>
body { margin: 0; font: 14px sans-serif; color: #24292f; }
.controls { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin:4px 0 12px; }
select, input, button { font:inherit; padding:5px; } input[type=range] { flex:1; min-width:140px; }
svg { width:90%; height:auto; display:block; }
svg text { fill:#edf3f7; font:12px sans-serif; }
svg .static-label text, svg .source { font-size:15px; }
svg .meter rect { fill:#284b62; stroke:#adccd9; }
svg .meter .value { font-size:10px; }
svg .meter-label { font-size:11px; }
.legend { margin:8px 0; color:#525e69; }
.dot { display:inline-block; width:10px; height:10px; border-radius:50%; margin-left:12px; }
#notice { min-height:20px; color:#805400; }
</style></head><body>
<div class="controls"><label for="experiment">Experiment</label><select id="experiment"></select>
<label for="time">Time</label><input id="time" type="datetime-local" step="1">
<input id="slider" type="range" aria-label="Schematic time">
<button id="fewer-decimals" type="button" aria-label="Fewer decimal places">−</button>
<span id="decimal-count">1 decimal</span>
<button id="more-decimals" type="button" aria-label="More decimal places">+</button>
</div>
<div id="notice"></div>
SVG
<div class="legend"><span class="dot" style="background:#3bb779"></span> Open
<span class="dot" style="background:#e76565"></span> Closed
<span class="dot" style="background:#75808a"></span> Unknown.
Values are recorded states, not commands. Hover over a symbol for its last observation time.</div>
<script>
const config = DATA;
const experiments = config.experiments;
const select = document.getElementById("experiment"), input = document.getElementById("time");
const slider = document.getElementById("slider"), notice = document.getElementById("notice");
const fewerDecimals = document.getElementById("fewer-decimals"), moreDecimals = document.getElementById("more-decimals");
const decimalCount = document.getElementById("decimal-count");
let decimals = 1;
for (const item of experiments) {
  const option = document.createElement("option"); option.value = item.id; option.textContent = item.name;
  select.appendChild(option);
}
function current() { return experiments.find(e => String(e.id) === select.value); }
function asInput(ms) { return new Date(ms).toISOString().slice(0, 19); }
function asTime(text) { return Date.parse(text + "Z"); }
function latest(records, time) {
  if (!records || !records.length) return null;
  let low = 0, high = records.length;
  while (low < high) { const mid = (low + high) >> 1;
    if (records[mid][0] <= time) low = mid + 1; else high = mid;
  }
  return low ? records[low - 1] : null;
}
function redraw() {
  const exp = current(), time = asTime(input.value);
  if (!exp || !Number.isFinite(time)) { notice.textContent = "Select a valid time."; return; }
  decimalCount.textContent = decimals + (decimals === 1 ? " decimal" : " decimals");
  fewerDecimals.disabled = decimals === 1;
  moreDecimals.disabled = decimals === 8;
  slider.value = Math.max(exp.start, Math.min(exp.end, time));
  const outside = time < exp.start || time > exp.end;
  const connection = latest(exp.connections, time);
  notice.textContent = outside ? "Selected time is outside the gas log; all readings are unknown." :
    "Showing the most recent recorded state at or before this time; observations may be old.";
  document.querySelectorAll("[data-key]").forEach(node => {
    let row = outside ? null : latest(exp.channels[node.dataset.key], time);
    if (connection && (!connection[1] || (row && row[0] < connection[0]))) row = null;
    const value = row && row[1] !== null ? row[1] : null;
    const name = node.dataset.label || node.dataset.key.split(".").slice(-1)[0];
    node.querySelector("title").textContent = name + ": " + (value === null ? "unknown" : value) +
      (row ? " — observed " + asInput(row[0]).replace("T", " ") : "");
    if (node.classList.contains("valve")) {
      node.querySelector("circle").setAttribute("fill",
        value === "open" ? "#3bb779" : value === "closed" ? "#e76565" : "#75808a");
    } else {
      const text = node.querySelector(".value");
      text.textContent = value === null ? "--" : Number(value).toFixed(decimals);
      text.removeAttribute("textLength");
      if (text.getComputedTextLength() > 36) {
        text.setAttribute("textLength", "36");
        text.setAttribute("lengthAdjust", "spacingAndGlyphs");
      }
    }
  });
  document.querySelectorAll("[data-mfc]").forEach(node => {
    node.textContent = exp.sources[node.dataset.mfc] || "MFC" + node.dataset.mfc + " (source unspecified)";
  });
}
function setExperiment(id, time) {
  const exp = experiments.find(e => String(e.id) === String(id));
  if (!exp) return;
  const firstSecond = Math.ceil(exp.start / 1000) * 1000;
  const lastSecond = Math.floor(exp.end / 1000) * 1000;
  const hasWholeSecond = firstSecond <= lastSecond;
  select.value = exp.id;
  slider.min = hasWholeSecond ? firstSecond : exp.start;
  slider.max = hasWholeSecond ? lastSecond : exp.end;
  slider.step = 10000;
  input.value = time || asInput(hasWholeSecond ? firstSecond : exp.start); redraw();
}
select.onchange = () => setExperiment(select.value, null);
input.onchange = redraw;
slider.oninput = () => { input.value = asInput(Number(slider.value)); redraw(); };
slider.onkeydown = event => {
  const direction = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1}[event.key];
  if (!direction) return;
  event.preventDefault();
  const time = asTime(input.value);
  const selected = Number.isFinite(time) ? time : Number(slider.value);
  input.value = asInput(Math.max(Number(slider.min), Math.min(Number(slider.max), selected + direction * 60000)));
  redraw();
};
fewerDecimals.onclick = () => { if (decimals > 1) { decimals--; redraw(); } };
moreDecimals.onclick = () => { if (decimals < 8) { decimals++; redraw(); } };
const bus = new BroadcastChannel(config.channel);
bus.onmessage = event => setExperiment(event.data.experiment, event.data.time);
let initial = null;
try { initial = JSON.parse(localStorage.getItem(config.channel)); } catch (error) {
  console.warn("Could not restore the schematic selection", error);
}
if (initial && experiments.some(e => String(e.id) === String(initial.experiment))) {
  setExperiment(initial.experiment, initial.time);
} else {
  setExperiment(experiments[0].id, null);
}
</script></body></html>""".replace("SVG", schematic_svg()).replace("DATA", data)
