# Weather Project – Bug Review and Animation Fixes Documentation

**Date:** 2026-10-22  
**Target Script:** [`new_parameter.py`](file:///home/mveekay/Desktop/weather-project/new_parameter.py)  
**Output Page:** [`rainfall_county_explorer.html`](file:///home/mveekay/Desktop/weather-project/rainfall_county_explorer.html)  
**Project Directory:** `/home/mveekay/Desktop/weather-project`

---

## 1. Overview & Context

The script `new_parameter.py` extends `parameter.py` by adding an **animated playback loop**, **frame scrubber**, **speed controls**, and **CSS raster cross-fading** for the 7-day Kenya forecast explorer (covering Rainfall, Maximum Temperature, and Minimum Temperature across Counties, Constituencies, and Wards).

Upon review, several visual glitches, desynchronization issues, and keyboard event conflicts were identified in the frontend animation implementation. All issues were analyzed and resolved directly in `new_parameter.py`, and `rainfall_county_explorer.html` was rebuilt.

---

## 2. Issues Identified

### Issue 1: "White Flash" / Opacity Dip Mid-Transition
* **Root Cause:** Both the outgoing raster (`frontEl`) and the incoming raster (`backEl`) had CSS opacity transitions running simultaneously. At $t = 150\text{ ms}$, both layers were at `0.5` opacity. Because the underlying mapbox container has a solid white background (`#fff`), the effective combined opacity was only $75\%$ ($1 - 0.5 \times 0.5 = 0.75$), causing $25\%$ of the white background to show through.
* **Symptom:** On every day change or animation frame, the entire map (ocean blue, rainfall bands, temperature ramp) flashed washed-out white and dimmed.

### Issue 2: Blank Screen on Initial Page Load
* **Root Cause:** In the HTML template, `#base` began at `opacity: 1` (with `href=""`), and `#base2` began at `opacity: 0`. The initialization call `setDay(1)` routed through `switchRaster()`, placing Day 1 on `#base2` and fading it from `0` to `1`.
* **Symptom:** On page load, the map appeared completely blank for 300 ms while fading in instead of displaying immediately.

### Issue 3: Stutter & Image Snapping on Fast Playback / Rapid Clicks
* **Root Cause:** In fast playback mode (400 ms) or during rapid scrubbing, `switchRaster()` was called before the prior 300 ms fade had completed. Calling `backEl.setAttribute('href', ...)` while `backEl` was still partially transparent (e.g. 40% opacity) caused the new frame to instantly snap onto the screen mid-fade.

### Issue 4: Redundant Fade on Active Day Click
* **Root Cause:** Clicking the already selected day on the scrubber (or dropdown) still invoked `switchRaster()`, initiating an unnecessary 300 ms fade-out and fade-in cycle of the identical image.

### Issue 5: Dropdown Desynchronization with Animation Loop
* **Root Cause:** Clicking day buttons in the scrubber properly paused the animation (`if (animPlaying) pauseAnim()`), but changing the day via the `<select id="day">` dropdown did not pause the loop.
* **Symptom:** If playback was active and a user selected a day from the dropdown, the animation continued running and immediately advanced to the next day on the next timer tick.

### Issue 6: Spacebar Shortcut Broken After Clicking Buttons
* **Root Cause:** The keydown listener checked `document.activeElement === document.body`. Once a user clicked Play, Speed buttons, Scrubber buttons, or Zoom buttons, focus remained on that `<button>`. Pressing Space then triggered the browser's native button click instead of toggling playback (e.g. clicking "D4" on the scrubber caused Space to repeatedly select Day 4 and pause).

### Issue 7: Arrow Keys Hijacking Form Dropdowns
* **Root Cause:** The global keydown listener intercepted `ArrowRight` and `ArrowLeft` without checking if the user was focused on an interactive dropdown (`<select id="county">`, `<select id="ward">`, or `<select id="param">`).
* **Symptom:** Attempting to navigate dropdown options with arrow keys advanced or rewound the forecast day.

### Issue 8: Progress Bar Reverse Sliding on Loop
* **Root Cause:** The progress bar element `#animProgress` had a CSS rule `transition: width 0.25s linear`. When wrapping from Day 7 (100%) back to Day 1 (0%), the bar animated backwards across the screen from right to left instead of snapping to 0%.

### Issue 9: Redundant DOM Rebuilding on Every Animation Frame
* **Root Cause:** `$('ramp').innerHTML = ...` and `$('ticks').innerHTML = ...` were executed inside `setDay(k)`. These legend components depend exclusively on `PARAM` (Rainfall, Max Temp, Min Temp) and never change between forecast days, causing unnecessary DOM reflows every frame.

---

## 3. Fixes Implemented in `new_parameter.py`

### 1. SVG Structure & Stacking Order
Wrapped the raster `<image>` tags inside a dedicated `<g id="rasters">` group so that the incoming layer can be brought to the top of the raster stack dynamically via DOM `appendChild()` without affecting other layers (borders, counties, labels):

```html
<g id="rasters">
  <image id="base2" href="" x="%%X0%%" y="%%Y0%%" width="%%W%%" height="%%H%%" preserveAspectRatio="none" style="image-rendering:auto;opacity:0"/>
  <image id="base"  href="" x="%%X0%%" y="%%Y0%%" width="%%W%%" height="%%H%%" preserveAspectRatio="none" style="image-rendering:auto;opacity:1"/>
</g>
```

### 2. Solid Cross-Fade Engine (`switchRaster`)
Updated `switchRaster` to:
- Instantly display Day 1 on load without transition.
- Guard against re-fading if the target image is already active.
- Prepare the incoming layer at `opacity: 0`, move it to the top of `#rasters`, and fade it in from `0` to `1` while keeping the previous layer at `opacity: 1` underneath.
- Once the incoming layer is fully opaque (260 ms), hide the underlying layer.

```javascript
let frontEl = $('base');   // currently visible layer
let backEl  = $('base2');  // incoming layer
let fadeTimeout = null;

function switchRaster(href) {
  const newHref = 'data:image/png;base64,' + href;
  if (!frontEl.getAttribute('href')) {
    frontEl.setAttribute('href', newHref);
    frontEl.style.opacity = '1';
    backEl.style.opacity = '0';
    return;
  }
  if (frontEl.getAttribute('href') === newHref) return;

  if (fadeTimeout) {
    clearTimeout(fadeTimeout);
    fadeTimeout = null;
  }

  backEl.style.transition = 'none';
  backEl.style.opacity = '0';
  backEl.setAttribute('href', newHref);
  $('rasters').appendChild(backEl);

  backEl.getBoundingClientRect();
  backEl.style.transition = 'opacity 0.25s ease';
  backEl.style.opacity = '1';

  const outgoing = frontEl;
  frontEl = backEl;
  backEl = outgoing;

  fadeTimeout = setTimeout(() => {
    outgoing.style.transition = 'none';
    outgoing.style.opacity = '0';
    fadeTimeout = null;
  }, 260);
}
```

### 3. Synchronized State & Isolated Legend Updates
Extracted legend rendering into `updateLegend()` triggered only on parameter change, added a guard `if (k === DAY && !force) return;` to `setDay()`, and ensured `daySel` changes pause the animation loop:

```javascript
function updateLegend() {
  const P = PARAMS[PARAM];
  $('ramp').innerHTML = P.colors.map(c => `<i style="background:${c}"></i>`).join('');
  $('ticks').innerHTML = P.labels.map((v, j) => `<span style="left:${P.frac(j)*100}%${P.center?';transform:translateX(-50%)':''}">${v}</span>`).join('');
}

daySel.addEventListener('change', () => {
  if (animPlaying) pauseAnim();
  setDay(+daySel.value);
});

parSel.addEventListener('change', () => {
  PARAM = +parSel.value;
  updateLegend();
  setDay(DAY, true);
});
```

### 4. Progress Bar Loop Reset
When wrapping to Day 1, temporarily disable transition so the bar snaps to 0% immediately:

```javascript
function updateAnimUI(k) {
  const pBar = $('animProgress');
  if (k === 1) {
    pBar.style.transition = 'none';
    pBar.style.width = '0%';
    pBar.getBoundingClientRect();
    pBar.style.transition = 'width 0.25s linear';
  } else {
    pBar.style.transition = 'width 0.25s linear';
    pBar.style.width = (((k - 1) / 6) * 100) + '%';
  }
  // Date badge & scrubber highlights updated...
}
```

### 5. Keyboard Navigation Fixes
Protected form inputs (`SELECT`, `INPUT`, `TEXTAREA`) so arrow keys and Space operate normally within dropdowns, while Space anywhere else cleanly toggles playback:

```javascript
addEventListener('keydown', e => {
  const isFormEl = ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName);
  if (e.key === ' ' && !isFormEl) {
    e.preventDefault();
    toggleAnim();
  }
  if (e.key === 'Escape' && st.c) go('', '', '');
  if (!isFormEl && !animPlaying) {
    if (e.key === 'ArrowRight') { setDay(DAY < 7 ? DAY + 1 : 7); }
    if (e.key === 'ArrowLeft')  { setDay(DAY > 1 ? DAY - 1 : 1); }
  }
});
```

---

## 4. How to Rebuild and Run

### Environment Requirement
The script requires Python with `cartopy`, `pandas`, `shapely`, `matplotlib`, `scipy`, `PIL`, and `numpy`.
Use the configured virtual environment:
`/home/mveekay/Documents/Attachment (KMD)/venv/bin/python3`

### Command to Rebuild:
```bash
"/home/mveekay/Documents/Attachment (KMD)/venv/bin/python3" new_parameter.py \
  --files day1.txt day2.txt day3.txt day4.txt day5.txt day6.txt day7.txt \
  --out rainfall_county_explorer.html
```

### Command to Open the Page:
```bash
xdg-open ~/Desktop/weather-project/rainfall_county_explorer.html
```
