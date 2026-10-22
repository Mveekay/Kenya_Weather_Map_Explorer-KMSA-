# From a text file to a weather map: a hands-on tutorial

**Who this is for:** an IT student on Debian Linux who knows some Python and the command line, but is new to weather data and to plotting maps.

**What you will build, one small piece at a time:**

1. A map of **day 1** (rainfall, minimum temperature, maximum temperature) from a plain text file.
2. An **animation** (a GIF) that flips through the variables, and another that flips through several days.
3. **Country borders and Kenya's 47 county borders** drawn on top, by two different routes.

**How to use it:** do not just run the finished script. Type (or at least read line by line) each small snippet, run it, look at the output, and then answer the "Check your understanding" question *before* reading the answer. Each step also has a ready-made script in `steps/` so you can compare with your own version. The finished, assembled script is `final_day1_map.py`.

> All outputs shown below were produced by running the scripts in this folder on the real data file.

---

## Contents

| Step | What you learn |
|---|---|
| 0 | Setup: Python, libraries, project folder |
| 1 | Look at the raw file with shell tools |
| 2 | Load it into NumPy and work out which column is what |
| 3 | Turn a flat list of points into a 2-D grid |
| 4 | Your first map (and the upside-down trap) |
| 5 | Colours that tell the truth (colormaps, levels, missing data) |
| 6 | All three variables, saved as images |
| 7 | Borders: vector data, cartopy route, manual GeoJSON route, county check |
| 8 | Animation: frames, `FuncAnimation`, GIFs, fixed colour scales |
| 9 | Common errors and debugging habits |
| 10 | How this connects to weather science and ICT, and what next |

---

## Step 0. Setup

**The idea.** We need Python 3 and three libraries:

- **NumPy** holds big tables of numbers and does fast maths on them.
- **Matplotlib** draws the pictures.
- **Pillow** lets Matplotlib write GIF files.

(We also use **cartopy** in one optional part of Step 7. It is a library for map drawing.)

**Check Python:**

```bash
python3 --version
```

Expected: something like `Python 3.13.x` (any 3.9 or newer is fine).

**Install the libraries, route A: Debian packages (simplest).**

```bash
sudo apt update
sudo apt install python3-numpy python3-matplotlib python3-pil python3-cartopy
```

Why `apt` and not `pip`? Recent Debian versions mark the system Python as "externally managed", to stop `pip` from overwriting files that `apt` owns. If you try `pip install numpy` directly you will see:

```text
error: externally-managed-environment
```

That is a safety feature, not a bug. Use route A, or route B.

**Route B: a virtual environment (a private set of libraries for this project).**

```bash
sudo apt install python3-venv          # only if "python3 -m venv" complains
python3 -m venv ~/weather_venv         # create it once
source ~/weather_venv/bin/activate     # your prompt now starts with (weather_venv)
pip install numpy matplotlib pillow    # installs into the venv only
```

Every new terminal needs the `source ... activate` line again. Cartopy is optional: `pip install cartopy` also works inside a venv (it may take a while). Everything except Step 7a works without it.

**Check it worked:**

```bash
python3 -c "import numpy, matplotlib, PIL; print(numpy.__version__, matplotlib.__version__, PIL.__version__)"
```

Expected: three version numbers, for example `2.5.3 3.11.2 12.3.0`. Yours may differ. An error here is covered in Step 9.

**Create the project folder** and put the data file in it:

```bash
mkdir -p ~/weather_map/{data,steps,images,borders_cache}
cd ~/weather_map
cp /path/to/your/day1.txt data/day1.txt      # use the real path of your file
ls data
```

From now on, **always run commands from inside `~/weather_map`**. Our scripts use short relative paths like `data/day1.txt`, so they only work from there.

**Check your understanding.** What does `python3 -m venv ~/weather_venv` actually create? *(Answer: a folder containing its own copy of the Python launcher and its own empty library area. Packages you install while the venv is active go there and nowhere else.)*

---

## Step 1. Look at the raw file (before any Python)

**The idea.** Never plot data you have not looked at. A text file is the simplest data format there is. Each line is a **row**. Each row here describes one **grid point**: one spot on the map, given by its **longitude** (how far east, in degrees) and **latitude** (how far north, in degrees), followed by measured or forecast values at that spot.

Script: `steps/step01_look_at_file.sh`. Run it with `sh steps/step01_look_at_file.sh`, or type the commands one at a time:

```bash
head -n 5 data/day1.txt            # first 5 rows
wc -l < data/day1.txt              # count lines = number of rows
awk '{print NF}' data/day1.txt | sort | uniq -c    # how many columns does each row have?
```

Expected output:

```text
   33.10    -5.55     0.00    18.61    34.32
   33.14    -5.55     0.00    18.63    34.19
   33.18    -5.55     0.00    18.67    34.17
   33.21    -5.55     0.00    18.77    34.16
   33.25    -5.55     0.00    18.84    33.78
95436
  95436 5
```

So: **95,436 rows, every row has exactly 5 numbers separated by spaces, and there is no header line** (no column names). We will have to work out the meaning of the columns ourselves.

Two more tricks. `awk` can find the smallest and largest of each column, and count distinct values:

```bash
awk '{print $1}' data/day1.txt | sort -u | wc -l     # distinct longitudes
awk '{print $2}' data/day1.txt | sort -u | wc -l     # distinct latitudes
awk '{print $2}' data/day1.txt | uniq -c | head -n 3 # rows per latitude, first 3 latitudes
```

Expected:

```text
291
328
    279 -5.55
    291 -5.52
    291 -5.48
```

What we learn:

- Column 1 ranges over 291 different values, column 2 over 328 different values.
- The file runs **west to east along one latitude** (longitude grows, latitude stays the same for a whole block), then steps north to the next latitude.
- 291 x 328 = 95,448, but the file has 95,436 rows. **12 points are missing**, and the first block (latitude -5.55) has only 279 points instead of 291. Keep that in mind; we will find them in Step 3.

**Check your understanding.** Why does `sort -u | wc -l` count *distinct* values? *(Answer: `sort -u` sorts and removes duplicate lines, `wc -l` then counts the lines left.)*

**Mini-exercise.** Use `awk` to print only the rows where column 3 is bigger than 100. Hint: `awk '$3 > 100' data/day1.txt`. Where on the map do you think those points are? Keep the answer for Step 6.

---

## Step 2. Load it into NumPy and work out the columns

**The idea.** `numpy.loadtxt` reads a text file of numbers into a **2-D array**: a table where `array[row, column]` picks one number. `array[:, 3]` means "every row, column number 3" (counting starts at 0!).

Script: `steps/step02_load.py`.

```python
import numpy as np

data = np.loadtxt("data/day1.txt")
print("shape:", data.shape)              # (rows, columns)
print("any NaN?", np.isnan(data).any())  # NaN = "not a number" = missing value

names = ["lon", "lat", "rainfall", "tmin", "tmax"]     # our GUESS for the labels
for i, name in enumerate(names):
    col = data[:, i]
    print(f"{name:9s} min {col.min():8.2f}   max {col.max():8.2f}   mean {col.mean():8.2f}")
```

Expected output:

```text
shape: (95436, 5)
any NaN? False
lon       min    32.67   max    43.11   mean    37.89
lat       min    -5.55   max     6.19   mean     0.32
rainfall  min     0.00   max   167.68   mean     2.31
tmin      min    -2.18   max    30.39   mean    20.87
tmax      min    12.25   max    39.63   mean    29.62
```

**Detective work: what are columns 3, 4 and 5?** The file has no header, so we reason from the numbers.

- Columns 1 and 2 are clearly **lon 32.67 to 43.11** and **lat -5.55 to 6.19**. That is a box over **East Africa** (Kenya and its neighbours).
- Column 3 is never negative, goes up to 168, and is exactly 0 for many points. Rain behaves like that. We guess **rainfall in mm per day**.
- Columns 4 and 5 look like temperatures in **degrees Celsius**. To decide which is the minimum and which is the maximum, use logic: on any day the lowest temperature cannot be higher than the highest.

```python
print("rows where column 4 > column 5:", np.sum(data[:, 3] > data[:, 4]))
print("rows where rainfall < 0:       ", np.sum(data[:, 2] < 0))
print("share of points with rain > 0: ", np.mean(data[:, 2] > 0).round(3))
print("rainfall percentiles 50/90/99/100:", np.percentile(data[:, 2], [50, 90, 99, 100]).round(1))
```

```text
rows where column 4 > column 5: 0
rows where rainfall < 0:        0
share of points with rain > 0:  0.458
rainfall percentiles 50/90/99/100: [  0.    4.1  46.5 167.7]
```

Column 4 is never bigger than column 5, in all 95,436 rows. So column 4 = **Tmin**, column 5 = **Tmax**. Just over half the points are dry, 90% have under 4 mm, and a few get over 100 mm. That is typical rainfall: mostly nothing, occasionally a lot. (Remember this skewed shape in Step 5.)

> **Be honest about what is a guess.** The *ordering* Tmin < Tmax is proven by the data. That column 3 is rainfall in **mm/day** and the temperatures are in **degrees Celsius** is an **inference** from typical value ranges. If you can, confirm with whoever gave you the file.

**Check your understanding.** If you had found 5,000 rows where column 4 was bigger than column 5, what would you conclude? *(Answer: our assumption is wrong or the file has errors; for example the columns might be swapped for some rows, or column 4 might be something else entirely. Never push on until the reasoning is consistent.)*

---

## Step 3. From a flat list to a 2-D grid

**The idea.** A map is a picture made of rows and columns of coloured squares. Our file is a **long list** with one line per point. To draw, we need a **2-D array**: rows = latitudes, columns = longitudes, one cell per grid point. The job is to "pour" the list into the right cells.

The recipe:

1. Find the sorted list of distinct longitudes (`lons`) and latitudes (`lats`) with `np.unique`.
2. For each row of the file, find which column and which row it belongs to with `np.searchsorted` ("at which position in this sorted list does this number sit?").
3. Create an empty grid filled with NaN, then drop each value into its cell.

### 3a. A toy example first

Script: `steps/step03a_toy_grid.py`. Nine points on a 3x3 grid:

```python
import numpy as np

toy = np.array([
    [10.0, 1.0, 5],  [10.5, 1.0, 6],  [11.0, 1.0, 7],     # latitude 1.0, west -> east
    [10.0, 1.5, 8],  [10.5, 1.5, 9],  [11.0, 1.5, 10],    # latitude 1.5
    [10.0, 2.0, 11], [10.5, 2.0, 12], [11.0, 2.0, 13],    # latitude 2.0
])
lon, lat, val = toy[:, 0], toy[:, 1], toy[:, 2]

lons = np.unique(lon)                 # [10.  10.5 11. ]
lats = np.unique(lat)                 # [1.  1.5 2. ]
ix = np.searchsorted(lons, lon)       # column of each point
iy = np.searchsorted(lats, lat)       # row of each point
print(ix)   # [0 1 2 0 1 2 0 1 2]
print(iy)   # [0 0 0 1 1 1 2 2 2]

grid = np.full((lats.size, lons.size), np.nan)   # 3x3 board of NaN
grid[iy, ix] = val                               # every value goes to its square
print(grid)
```

```text
[[ 5.  6.  7.]
 [ 8.  9. 10.]
 [11. 12. 13.]]
```

The line `grid[iy, ix] = val` is the heart of the whole tutorial. It means: "for point number k, put `val[k]` into row `iy[k]`, column `ix[k]`". NumPy does all nine at once.

Now pretend the first line of the file was lost:

```python
grid2 = np.full((3, 3), np.nan)
grid2[iy[1:], ix[1:]] = val[1:]
print(grid2)
```

```text
[[nan  6.  7.]
 [ 8.  9. 10.]
 [11. 12. 13.]]
```

A missing point is not an error. Its square simply **stays NaN**, which is exactly what we want.

**Notice:** row 0 of the grid is **latitude 1.0, the south**. Tables are written top-down but maps have north at the top. This causes the upside-down trap in Step 4.

### 3b. The real file

Script: `steps/step03b_real_grid.py`. Same recipe, real data:

```python
data = np.loadtxt("data/day1.txt")
lons, lats = np.unique(data[:, 0]), np.unique(data[:, 1])
ix = np.searchsorted(lons, data[:, 0])
iy = np.searchsorted(lats, data[:, 1])

def to_grid(values):
    g = np.full((lats.size, lons.size), np.nan)
    g[iy, ix] = values
    return g

tmax = to_grid(data[:, 4])
print("grid shape:", tmax.shape)
print("NaN squares:", np.isnan(tmax).sum())
```

Output (plus a few extra lines in the script):

```text
distinct lons: 291  distinct lats: 328
grid squares : 95448  rows in file: 95436
missing      : 12
first lon steps: [0.04 0.03 0.04 0.04 0.03 0.04] (rounded to 2 decimals in the file)
mean lon step : 0.036  mean lat step: 0.0359
grid shape: (328, 291) (rows = latitudes, columns = longitudes)
NaN squares: 12
they are all in row(s): [0] -> latitude [-5.55]
and columns 0 to 11 -> lon 32.67 to 33.07
```

What this tells us:

- The grid is **328 rows x 291 columns**. Shape is always written (rows, columns), so (lat, lon) here.
- Spacing is about **0.036 degrees**. One degree of latitude is about 111 km, so that is roughly **4 km** between neighbouring points. This is a **regular grid**: evenly spaced in both directions. The steps look uneven (0.03, 0.04, 0.04...) only because the file stores 2 decimals; the true spacing is about 0.036.
- The 12 missing points are **the westernmost 12 points of the southernmost row**. That solves the mystery from Step 1.

**Check your understanding.** Why did we use `np.unique` on the longitudes instead of just assuming 291 columns? *(Answer: so the code works for any file. It discovers the grid size from the data, and `searchsorted` then finds the right column even if some points are missing.)*

**Mini-exercise.** Print `tmax[0, :3]` and `tmax[-1, :3]`. Which one is the northern edge? *(Answer: `tmax[-1]`, the last row, is latitude 6.19, the north.)*

---

## Step 4. Your first map

**The idea.** `imshow` ("image show") draws a 2-D array as a picture, one coloured square per cell. A **colorbar** is the key that links colours to values. We give `imshow` an `extent` (the real-world coordinates of the picture's edges) so the axes show degrees instead of cell numbers.

Script: `steps/step04_first_map.py`. First the **wrong** way, so you recognise the trap:

```python
import matplotlib
matplotlib.use("Agg")            # draw into files, no window (works over ssh too)
import matplotlib.pyplot as plt

extent = [lons.min(), lons.max(), lats.min(), lats.max()]   # left, right, bottom, top

fig, ax = plt.subplots(figsize=(5, 6))
ax.imshow(tmax, extent=extent)            # <-- missing origin="lower"
ax.set_title("WRONG: upside down")
fig.savefig("images/step04_wrong_origin.png")
```

![wrong origin](images/step04_wrong_origin.png)

By default `imshow` puts **row 0 at the top**, like a spreadsheet. But our row 0 is the **south**. The picture is flipped, and, worse, the axis numbers still look sensible, so nothing warns you. (Tip: the lake at lon 33-34, lat -3 to 0 should be in the lower left. Here it is in the upper left.)

The fix is one word, `origin="lower"`:

```python
fig, ax = plt.subplots(figsize=(6, 6))
im = ax.imshow(tmax, origin="lower", extent=extent)
cbar = fig.colorbar(im, ax=ax, shrink=0.8)
cbar.set_label("Maximum temperature (°C)")
ax.set_title("Day 1 maximum temperature")
ax.set_xlabel("Longitude (°E)")
ax.set_ylabel("Latitude (°N)")
fig.savefig("images/step04_first_map.png", dpi=120, bbox_inches="tight")
```

![first map](images/step04_first_map.png)

You can already see real geography: cooler (dark) highlands along the middle of the map, hot (bright) lowlands in the north, and a uniform, smooth Indian Ocean in the south-east corner.

**Things to notice**

- A tiny white sliver at the bottom-left corner: those are the 12 NaN squares from Step 3.
- A **vertical stripe at the far left**, roughly lon 32.7 to 33.1. It has a different, smoother look, and is separated from its neighbour by a sharp line. A real landscape does not do that. This looks like an **artifact** (a quirk of how the data were assembled) rather than weather. We do not know the cause (a guess would be that two pieces of data were stitched together there). Good habit: when something looks odd, **say so** and do not interpret it as science.
- `matplotlib.use("Agg")` tells Matplotlib to draw into image files only. If you remove it and have a desktop, you can call `plt.show()` to open a window instead.

> `imshow` vs `pcolormesh`: `pcolormesh(lons, lats, grid)` draws each cell at its real coordinates and works even for unevenly spaced grids. For our evenly spaced grid, `imshow` with `extent` looks the same and is simpler.

**Check your understanding.** If we passed the *same grid* with `origin="lower"` but a wrong `extent` (say `[0, 1, 0, 1]`), would the picture look different? *(Answer: no, the pixels are identical; only the axis numbers would be wrong. `extent` is a label for the axes, `origin` decides which way the rows go.)*

---

## Step 5. Colours that tell the truth

**The idea.** A colour scale is part of the data. A poor choice can hide real patterns or invent fake ones. Three decisions:

1. **Which colormap** (the sequence of colours)?
2. **Linear or levels?** (how values are cut into colours)
3. **What colour for missing data?**

Script: `steps/step05_colors.py`.

### 5a. Colormaps

```python
for ax, name in zip(axes, ["jet", "viridis", "YlOrRd"]):
    im = ax.imshow(tmax, origin="lower", extent=extent, cmap=name)
```

![colormaps](images/step05_colormaps.png)

- `jet` (rainbow) creates fake bands: our eye sees "edges" where the colour changes quickly, even if the data change smoothly. It also does not print well in black and white. Avoid it.
- `viridis` is designed to be perceptually even and readable by colour-blind people. A safe default.
- `YlOrRd` (yellow-orange-red) matches how we think about heat. A good choice for **maximum temperature**. For **minimum temperature**, which can be below 10, we use `coolwarm` (blue = cold, red = warm). That also gives you the "diverging" idea: colours meet in the middle.

### 5b. Rainfall needs levels

Remember Step 2: half the points are dry, 99% are under 47 mm, the maximum is 168 mm. With a **linear** colour scale (colour proportional to the value) almost the entire map gets the very lightest colour:

```python
from matplotlib.colors import BoundaryNorm

levels = [0, 0.5, 1, 2, 5, 10, 20, 40, 80, 170]      # band edges, mm/day
norm = BoundaryNorm(levels, ncolors=plt.get_cmap("YlGnBu").N)
im = ax.imshow(rain, origin="lower", extent=extent, cmap="YlGnBu", norm=norm)
```

A **norm** is a rule that turns a data value into a position on the colour scale. `BoundaryNorm` says: "values from 0 to 0.5 get the 1st colour, 0.5 to 1 get the 2nd...". The bands roughly double each time, which suits rain, where the difference between 1 mm and 2 mm matters as much as between 40 mm and 80 mm.

![rain linear vs levels](images/step05_rain_linear_vs_levels.png)

Left: linear, you can barely see where it rained. Right: levels, bands of rain are clear. You can now see two rainy areas: one along the **western edge** and one in the **far north** of the map (around 38-41 E).

### 5c. Missing data

```python
cmap = plt.get_cmap("YlGnBu").copy()
cmap.set_bad("lightgrey")                      # colour used for NaN / masked cells
grid = np.ma.masked_invalid(rain)              # "masked array": NaN cells are marked as 'no data'
```

NaN cells are drawn in the "bad" colour (or left transparent). Never fill missing data with 0: that would claim "it did not rain here" when the truth is "we do not know".

**Check your understanding.** Why are the rainfall levels not evenly spaced (0, 20, 40, ...)? *(Answer: because rain amounts are very skewed. Even steps would put nearly every point in the first band.)*

**Mini-exercise.** Change `levels` to `[0, 1, 5, 20, 170]`. What do you lose? *(Answer: detail among light rain, since fewer bands.)* Try `cmap="Blues"` too.

---

## Step 6. All three variables, saved as images

**The idea.** We now have all the pieces. To avoid copy-pasting three times, we describe each variable in a **dictionary** (name, label, colormap), and write one `draw` function used for all.

Script: `steps/step06_three_maps.py`. The key part:

```python
fields = {
    "rainfall": dict(grid=to_grid(data[:, 2]), label="Rainfall (mm/day)",
                     cmap="YlGnBu", title="Day 1 rainfall"),
    "tmin":     dict(grid=to_grid(data[:, 3]), label="Minimum temperature (°C)",
                     cmap="coolwarm", title="Day 1 minimum temperature"),
    "tmax":     dict(grid=to_grid(data[:, 4]), label="Maximum temperature (°C)",
                     cmap="YlOrRd", title="Day 1 maximum temperature"),
}

for name, f in fields.items():                        # one PNG per variable
    fig, ax = plt.subplots(figsize=(6, 6))
    draw(ax, fig, f)                                   # imshow + colorbar + labels
    fig.savefig(f"images/step06_{name}.png", dpi=120, bbox_inches="tight")
    plt.close(fig)                                     # free memory

fig, axes = plt.subplots(1, 3, figsize=(17, 5.5))      # 1 row, 3 panels
for ax, f in zip(axes, fields.values()):
    draw(ax, fig, f)
fig.tight_layout()
fig.savefig("images/step06_overview.png", dpi=100)
```

![overview](images/step06_overview.png)

- `plt.subplots(1, 3)` makes a figure with 3 side-by-side panels (axes), returned as an array you can loop over.
- `savefig(..., dpi=120)`: **dpi** (dots per inch) is image sharpness. Bigger means sharper and a bigger file. `bbox_inches="tight"` trims empty margins.
- `plt.close(fig)` matters in loops. Otherwise Matplotlib keeps every figure in memory.

Can you read the weather? On this day the rain is on the western side and in the far north, while the east and south-east are dry. The hottest maximums are in the north-centre, and the coldest minimums are in the highlands (blue). Think of why: height above sea level. Air cools roughly 6 degrees for every 1000 m you climb. **Mini-exercise (from Step 1):** the points with more than 100 mm of rain should sit inside the darkest blue patches of the first panel. Can you confirm that with `np.where`?

**Check your understanding.** Tmin over the ocean (south-east) looks uniform. Why would the sea be so smooth compared with the land? *(Answer: water heats and cools slowly, so its temperature changes little between night and day and between places. Land varies with height and ground type.)*

---

## Step 7. Borders

**The idea.** A border is not a picture; it is **vector data**: a list of coordinates (points) that you join up with straight lines. A country or a county is a **polygon**: a closed line made of lon/lat points. Because the points are lon/lat just like our grid, they line up with our map automatically.

Two levels of borders:

| Level | Name | Example |
|---|---|---|
| Admin level 0 | countries | Kenya, Uganda, Tanzania |
| Admin level 1 | the first subdivision | Kenya's **47 counties** |

Common file formats: **Shapefile** (a bundle of `.shp`, `.shx`, `.dbf` files) and **GeoJSON** (one plain text file in JSON format). GeoJSON is great for learning because you can open it with anything.

We show two routes.

### Route (a): cartopy and Natural Earth

**Natural Earth** is a free public-domain map dataset. **Cartopy** is a library that draws maps and knows how to fetch Natural Earth data for you.

Script: `steps/step07a_cartopy.py`. The important lines:

```python
import cartopy.crs as ccrs
import cartopy.feature as cfeature

ax = fig.add_subplot(projection=ccrs.PlateCarree())          # a map axes
ax.set_extent(extent, crs=ccrs.PlateCarree())
im = ax.imshow(tmax, origin="lower", extent=extent,
               transform=ccrs.PlateCarree(), cmap="YlOrRd")
ax.add_feature(cfeature.COASTLINE.with_scale("50m"))
ax.add_feature(cfeature.BORDERS.with_scale("50m"), linestyle="--")
```

New words:

- A **projection** is a way to flatten the round Earth onto paper. **PlateCarree** is the simplest one: lon is x, lat is y, with no distortion tricks. Our data is already in plain lon/lat, so we tell cartopy `transform=ccrs.PlateCarree()` ("these coordinates are lon/lat").
- `"50m"` means a 1:50,000,000 scale. Natural Earth has 110m (rough), 50m (medium) and 10m (detailed). Our area is small, so 50m is fine.

![cartopy borders](images/step07a_cartopy_borders.png)

The dashed lines are country borders; the solid line is the coast. Notice the coast lines up with the edge of the warm land and the smooth ocean. That is a good sign that the data and the borders agree.

**First run: the download.** The first time you ask for a feature, cartopy **downloads** that Natural Earth file from the internet and stores it on disk (default: `~/.local/share/cartopy`). You will see a `DownloadWarning: Downloading: https://naturalearth.s3.amazonaws.com/...`. That is normal. Later runs use the saved copy and need no internet.

**If the download is blocked** (offline, school firewall, restricted sandbox), you get something like:

```text
URLError: <urlopen error Tunnel connection failed: 403 Forbidden>
```

This is exactly what happened on the machine where this tutorial was written. The script catches the error, still draws the map, and prints a message. To fix it, put the files in by hand from a place that is reachable. Natural Earth's source files are also on GitHub, and `steps/step07a_get_natural_earth_offline.sh` fetches them into `borders_cache/cartopy/shapefiles/natural_earth/`. Our script then tells cartopy to look there:

```python
import os, cartopy
cartopy.config["data_dir"] = os.path.abspath("borders_cache/cartopy")
```

(The files must sit in `physical/` or `cultural/` subfolders with the exact names cartopy expects, for example `ne_50m_coastline.shp`.)

**The limit of route (a):** Natural Earth's admin-1 data for Kenya contains only its **8 old provinces** (I checked the file: 8 features), not the **47 counties** created under the 2010 constitution. For counties we need another source. That leads to route (b).

### Route (b): do it by hand with a GeoJSON file

No cartopy, no magic. Just: download, read with `json`, draw with `ax.plot`.

#### 7b-1. Download

Script: `steps/step07b_download_borders.sh` (run `sh steps/step07b_download_borders.sh`). It uses `curl`:

```bash
G=https://media.githubusercontent.com/media/wmgeolab/geoBoundaries/main/releaseData/gbOpen/KEN
curl -fLsS -o borders_cache/kenya_counties_geoBoundaries.geojson "$G/ADM1/geoBoundaries-KEN-ADM1_simplified.geojson"
curl -fLsS -o borders_cache/kenya_country_geoBoundaries.geojson  "$G/ADM0/geoBoundaries-KEN-ADM0_simplified.geojson"
curl -fLsS -o borders_cache/ne_10m_admin_0_countries.geojson \
  https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_0_countries.geojson
```

- **geoBoundaries** is an open dataset of administrative borders. "ADM1" is the first level below the country: Kenya's counties (about 0.9 MB). "ADM0" is the country outline. "simplified" means fewer points per outline, which is plenty for a map this size.
- The Natural Earth countries file (about 13 MB) gives us the neighbours: Uganda, Tanzania, Ethiopia, Somalia, South Sudan.
- `curl` flags: `-f` fail on HTTP errors, `-L` follow redirects, `-sS` quiet but still show errors.

> **A gotcha you may hit.** The geoBoundaries files are stored with "Git LFS" (large file storage). If you use the usual `raw.githubusercontent.com` address you get a tiny text stub that begins `version https://git-lfs.github.com/spec/v1` instead of your data. The `media.githubusercontent.com` address above returns the real file. The script prints the first bytes so you can check: they should start with `{`.

#### 7b-2. Open the file and look inside

Script: `steps/step07b_read_geojson.py`. GeoJSON is just **nested dictionaries and lists**:

```python
import json
with open("borders_cache/kenya_counties_geoBoundaries.geojson") as f:
    counties = json.load(f)

print("type:", counties["type"], "| features:", len(counties["features"]))
feat = counties["features"][0]
print("properties:", feat["properties"])
ring = feat["geometry"]["coordinates"][0]
print("outer ring has", len(ring), "points; first three:", ring[:3])
print("closed?", ring[0] == ring[-1])
```

```text
top-level keys: ['type', 'crs', 'features']
type: FeatureCollection | number of features: 47
properties: {'shapeName': 'Turkana', 'shapeISO': 'KE-43', 'shapeID': '32016919B72266624462344', 'shapeGroup': 'KEN', 'shapeType': 'ADM1'}
geometry type: Polygon
outer ring has 995 points; first three: [[36.05060958836185, 4.456217766236989], [35.94394683797623, 4.548029422619834], [35.93885421734831, 4.584362507224]]
first point == last point (ring is closed)? True
```

So the structure is:

```text
FeatureCollection
  └─ features (a list; here 47 items, one per county)
       ├─ properties   (labels: shapeName = "Turkana", ...)
       └─ geometry
            ├─ type: "Polygon" or "MultiPolygon"
            └─ coordinates: rings of [lon, lat] points
```

- A **Polygon** has a list of **rings**: ring 0 is the outer boundary, any extra rings are holes.
- A **MultiPolygon** is a *list of polygons*. It is used for a country with islands, or a county with separate pieces (for example a coast with islands). Our **country** file is a MultiPolygon; this matters in code below.
- Points are `[lon, lat]`, **longitude first**. Many people expect lat first and mix it up.

The script also prints all 47 county names, so you can count: **47 features = 47 counties**.

#### 7b-3. Draw the outlines

Script: `steps/step07c_manual_borders.py`. First a helper that always returns a list of rings, whatever the geometry type:

```python
def rings_of(geometry):
    if geometry["type"] == "Polygon":
        return list(geometry["coordinates"])
    if geometry["type"] == "MultiPolygon":
        return [ring for polygon in geometry["coordinates"] for ring in polygon]
    return []
```

Then drawing is just "connect the dots":

```python
def draw_outlines(ax, collection, **style):
    for feature in collection["features"]:
        for ring in rings_of(feature["geometry"]):
            xs = [p[0] for p in ring]     # all longitudes
            ys = [p[1] for p in ring]     # all latitudes
            ax.plot(xs, ys, **style)

draw_outlines(ax, counties, color="black", linewidth=0.4)     # thin county lines
draw_outlines(ax, kenya,    color="black", linewidth=1.6)     # thick country line
draw_outlines(ax, neighbours, color="dimgrey", linewidth=1.0, linestyle="--")
ax.set_xlim(extent[0], extent[1])     # outlines reach beyond our data: keep the data window
ax.set_ylim(extent[2], extent[3])
```

`ax.plot(xs, ys)` is the very same plotting call you would use for any line graph. A border is a line graph whose x is longitude and y is latitude. The `set_xlim/set_ylim` lines are needed because the Ethiopia and Somalia outlines extend far outside our data box and would otherwise zoom the map out.

![manual borders](images/step07c_manual_borders.png)

#### 7b-4. Check that it is correct

Never trust a map just because it looks nice. Three checks, all in the script:

**Check 1: count.** The script prints `county features: 47 (Kenya has 47 counties)`.

**Check 2: look.** The thick Kenya outline runs along the coast at the edge of the warm land, where the smooth ocean values start. The blue **Lake Victoria** outline (from the Natural Earth lakes file) encloses the cool, smooth patch in the west (the lake is cooler in the day than the land around it). The thin county lines sit inside the country. Everything agrees.

**Check 3: ask a question.** Which county contains a point? We can answer with a tiny algorithm called **ray casting**: from the point, imagine a ray going east. Count how many polygon edges it crosses. **Odd = inside, even = outside.**

```python
def point_in_ring(x, y, ring):
    inside = False
    for (x1, y1), (x2, y2) in zip(ring[:-1], ring[1:]):
        if (y1 > y) != (y2 > y):                               # edge straddles our latitude
            x_cross = x1 + (y - y1) * (x2 - x1) / (y2 - y1)    # where the edge crosses it
            if x_cross > x:
                inside = not inside
    return inside
```

Test it with city coordinates:

```text
Nairobi                        -> Nairobi
Mombasa                        -> Mombasa
Kisumu                         -> Kisumu
Nakuru                         -> Nakuru
a point in the Indian Ocean    -> None
```

Four known cities fall into the county with their own name, and a point in the ocean falls into none. That is real evidence the file is right.

> **What we have not checked:** how *accurate* the county lines are. "Simplified" files trade detail for size, so the coast and small boundaries are approximate at the street scale. At a 4 km grid that does not matter.

**Which route should I use?**

| | cartopy + Natural Earth | manual GeoJSON |
|---|---|---|
| Needs | cartopy installed, maybe internet on first run | only `json` + Matplotlib |
| Coast, countries | easy, one line | draw the outlines yourself |
| Kenyan counties (47) | **not available** (only 8 provinces) | **yes** (geoBoundaries) |
| Map projections | many | plain lon/lat only |
| Learning value | convenient | you see exactly how it works |

For this project, use the manual route for counties. Cartopy is nicer when you need other map projections or the whole world.

**Check your understanding.** In a MultiPolygon, why does `rings_of` need two nested loops? *(Answer: a MultiPolygon is a list of polygons, and each polygon is a list of rings. Two levels of list to unpack before we reach the points.)*

**Mini-exercise.** Add the label "Nairobi" to the map: find the point (36.82, -1.29) and call `ax.text(36.82, -1.29, "Nairobi")`. Then try `county_at(...)` with the coordinates of your own hometown.

---

## Step 8. Animation

**The idea.** An animation is a **flip-book**: many still pictures (**frames**) shown quickly one after another. A **GIF** is an image file that stores a list of frames and plays them in a loop. In Matplotlib:

- `FuncAnimation(fig, update, frames=N)` calls your function `update(i)` for `i = 0, 1, ..., N-1`. Your job in `update` is to change the picture to show frame number `i`.
- `PillowWriter` is the object that saves the frames into a GIF (that is why we installed Pillow).
- `fps` = frames per second. We use slow values (about 1) because each frame is a full map that you want time to read.

### 8a. Cycle through the three variables

Script: `steps/step08a_animate_cycle.py`. Frame 0 is rainfall, 1 is Tmin, 2 is Tmax.

```python
from matplotlib.animation import FuncAnimation, PillowWriter

frames = [   # one entry per frame: grid, title, unit, colormap, levels (or None)
    (rain_grid, "Rainfall",            "mm/day", "YlGnBu",  rain_levels),
    (tmin_grid, "Minimum temperature", "°C",     "coolwarm", None),
    (tmax_grid, "Maximum temperature", "°C",     "YlOrRd",   None),
]

fig, ax = plt.subplots(figsize=(6.5, 6))
cax = fig.add_axes([0.86, 0.15, 0.03, 0.7])        # a fixed place for the colourbar

def update(i):
    grid, title, unit, cmap, levels = frames[i]
    ax.clear(); cax.clear()                         # wipe the previous frame
    im = ax.imshow(grid, origin="lower", extent=extent, cmap=cmap)   # (+ norm for rain)
    fig.colorbar(im, cax=cax, label=unit)
    ax.set_title(f"Day 1 - {title}")

anim = FuncAnimation(fig, update, frames=len(frames))
anim.save("images/step08a_cycle.gif", writer=PillowWriter(fps=0.8), dpi=80)
```

Expected: `saved images/step08a_cycle.gif with 3 frames`. Open the file in a browser (`firefox images/step08a_cycle.gif`) or an image viewer to watch it. A still of each frame:

![the three frames side by side](images/step08a_cycle_frames.png)

The GIF itself, which plays in most Markdown viewers and browsers:

![cycle](images/step08a_cycle.gif)

Why `ax.clear()`? Each frame has a **different colormap and colorbar**, so the simplest honest approach is: wipe and redraw everything. It is slow for huge animations but easy to understand. Pointing the colorbar at a fixed axes `cax` stops it from jumping around.

### 8b. Several days, with a fixed colour scale

We only have **one real day**, so first we will manufacture **practice days** to learn the mechanics. Script: `steps/step08_make_practice_days.py`.

> **These practice days are NOT forecasts.** They are day 1 with the rain pattern slid east by 10 cells per day and temperatures raised by 1.5 °C per day. They exist only so we can test animation code. Delete them and use real files when you get them.

```bash
python3 steps/step08_make_practice_days.py
```

```text
wrote data/practice_day2.txt  max rain 167.7  mean Tmax 31.12
wrote data/practice_day3.txt  max rain 167.7  mean Tmax 32.62
wrote data/practice_day4.txt  max rain 167.7  mean Tmax 34.12
```

Now the animation of Tmax over four days: `steps/step08b_animate_days.py`. Two new ideas:

**1. Load many files with a function.** We wrapped Steps 2-3 into `load_tmax(path)` and call it once per file:

```python
files = ["data/day1.txt", "data/practice_day2.txt", "data/practice_day3.txt", "data/practice_day4.txt"]
days = [load_tmax(f) for f in files]
```

We also `assert` that all files have the same grid size. If a file had a different grid, stacking them in an animation would silently show nonsense.

**2. A fixed colour scale.** Look at this key part:

```python
vmin = min(g.min() for g in grids)      # coldest value on ANY day
vmax = max(g.max() for g in grids)      # hottest value on ANY day

im = ax.imshow(grids[0], origin="lower", extent=extent, cmap="YlOrRd", vmin=vmin, vmax=vmax)

def update(i):
    im.set_data(grids[i])               # change only the pixels
    title.set_text(f"Day {i+1} maximum temperature")
```

`vmin` and `vmax` pin the ends of the colour scale. Here `update` only swaps the data inside the existing picture (`set_data`), which is faster than `ax.clear()`.

**Why does a fixed scale matter?** By default, Matplotlib stretches the colours to fit **each image's own** min and max. Then "dark red" means a different temperature on every frame. A day that is 4.5 °C hotter than day 1 would look the same as day 1, because the colours get re-stretched. The animation would hide the very change you want to show. The script makes this image:

![fixed vs auto](images/step08b_fixed_vs_auto.png)

Top row (AUTO): look at the ocean in the south-east. It is the same orange on day 1 and day 4, yet the colorbar numbers differ (12-40 vs 17-44). Bottom row (FIXED): the ocean is visibly warmer on day 4, and both colorbars show the same range. The rule: **when you compare maps, give them the same colour scale.**

The animation: `images/step08b_tmax_days.gif`.

![tmax days](images/step08b_tmax_days.gif)

**For rainfall** we already have a fixed scale, because `BoundaryNorm(levels)` is the same for every frame.

**Check your understanding.** In `update(i)` for the days animation, why don't we call `fig.colorbar(...)` again? *(Answer: the colorbar belongs to the image `im`, which we reuse. With `vmin/vmax` fixed it never changes, so it is drawn once.)*

**Mini-exercise.** Make `fps=1` into `fps=2`. Then change the cmap to `"viridis"`. Which do you find easier to read, and why? Then try `vmin=0, vmax=50`: what is the downside of a scale wider than the data? *(Answer: you use fewer of the colours, so small differences become harder to see.)*

---

## The finished script

Everything together, in one file: `final_day1_map.py`. Run it from the project folder:

```bash
python3 final_day1_map.py                       # day 1 only: PNG maps + cycle GIF
python3 final_day1_map.py data/day1.txt data/practice_day2.txt data/practice_day3.txt data/practice_day4.txt
```

Outputs in `images/`: `final_rainfall.png`, `final_tmin.png`, `final_tmax.png`, `final_overview.png`, `final_cycle.gif`, and (with several files) `final_tmax_days.gif`.

![final overview](images/final_overview.png)

Read the script top to bottom. Every block carries a comment with the step number it came from. If you understood Steps 1-8, there should be nothing in it that surprises you.

---

## Step 9. Common errors and debugging habits

### Habit 1: read the LAST line of a traceback first

A **traceback** is the list of calls Python shows when something fails. It reads from "where it started" down to "where it broke". The **last line** says what went wrong; the lines just above it say where.

```text
Traceback (most recent call last):
  File "steps/step02_load.py", line 5, in <module>
    data = np.loadtxt("data/day9.txt")
  ...
FileNotFoundError: data/day9.txt not found.      <- read this line first
```

### Habit 2: know where you are typing

- `$` prompt = the **shell**. Here you type `python3 script.py`.
- `>>>` prompt = the **Python REPL** (you typed `python3` alone). Here you type Python code, not shell commands.

If you paste `python3 steps/step02_load.py` into the REPL you get a `SyntaxError`. If you paste Python code like `import numpy as np` into the shell you get strange errors from the shell, because it is not a shell command. To leave the REPL: `exit()` or Ctrl-D.

### Habit 3: when pasting code

- Do **not** copy the `$` or `>>>` characters.
- Indentation is part of Python. If it is lost when pasting, you get `IndentationError`.
- Web pages sometimes replace `"` with curly quotes. Python rejects them (`SyntaxError: invalid character`).
- The safest way to create a script from a snippet: put the code in a file with an editor (`nano steps/test.py`) and run the file.

### Habit 4: shrink the problem

If a big script fails, print the shapes and sizes of your variables (`print(data.shape, lons.size, lats.size)`) and test on the tiny 3x3 toy first.

### Error table (these messages are real; most were produced while testing)

| Message (last line) | What it means | Fix |
|---|---|---|
| `error: externally-managed-environment` (from pip) | Debian protects its system Python | Use `apt install python3-...` or a venv (Step 0) |
| `ModuleNotFoundError: No module named 'numpy'` | Library not installed for the Python you are running (or venv not activated) | Install it; run `source ~/weather_venv/bin/activate`; check `which python3` |
| `FileNotFoundError: data/day1.txt not found.` | Wrong path, or you are not in the project folder | `pwd`, `ls data`; run from `~/weather_map` |
| `ValueError: could not convert string 'lon' to float64 at row 0, column 1.` | The file has a text header line | Use `np.loadtxt(path, skiprows=1)` |
| `IndexError: index 5 is out of bounds for axis 1 with size 5` | Columns are numbered 0 to 4, there is no column 5 | Use 0-based numbering |
| `IndexError: index 3 is out of bounds for axis 0 with size 3` | Using an index larger than the array | Print the shapes; check `searchsorted` input |
| `ValueError: could not broadcast input array from shape (4,) into shape (3,3)` | Shapes do not match when assigning | Check `.shape` of both sides |
| `ModuleNotFoundError: No module named 'cartopy'` | cartopy is optional | Skip Step 7a, or install it (Step 0) |
| `URLError: ... Tunnel connection failed: 403 Forbidden` (cartopy first run) | Download blocked | Use `steps/step07a_get_natural_earth_offline.sh` or the manual route |
| Map is upside down | Forgot `origin="lower"` | Step 4 |
| Border file starts with `version https://git-lfs...` | You downloaded an LFS stub | Use the `media.githubusercontent.com` address |
| Map zoomed way out after adding borders | Outlines of other countries stretch the axes | `ax.set_xlim(...)` / `ax.set_ylim(...)` |
| `UserWarning: ... FigureCanvasAgg is non-interactive, and thus cannot be shown` | You called `plt.show()` with the `Agg` backend | Open the saved image instead, or remove `matplotlib.use("Agg")` on a desktop |
| GIF colours look slightly odd | GIFs are limited to 256 colours | Normal; use PNG for exact colours |
| `FileNotFoundError` from `PillowWriter` / GIF not created | Missing `images/` folder or Pillow | `mkdir -p images`; `import PIL` |

---

## Step 10. Where this connects to weather science and ICT

**What your file really is.** The text file is a slice of the output of a **numerical weather prediction (NWP) model**, a computer program that solves the physics equations of the atmosphere on a **grid** laid over the Earth. Each grid point holds numbers for the weather at that spot. Your grid has points every 4 km. A smaller spacing means more detail and more computing power. That is where ICT comes in: supercomputers run the model, networks move the results, and software like yours turns numbers into pictures people can use.

**Why these three variables?**

- **Rainfall**: drives farming, floods and water supply.
- **Maximum temperature**: heat stress, energy demand, crop damage.
- **Minimum temperature**: frost in highlands, night comfort, disease and pest cycles.

They are standard because they are easy to measure with ordinary weather stations, so a forecast can be **checked against reality**. They are also useful to decision makers.

**Data format reality.** Real model output is usually **netCDF** or **GRIB**, not text. Those formats store the grid, the coordinates, the units, the variable names and the time steps *inside* the file, so you do not have to infer them as we did in Step 2. The text file we used is a "flattened" version of such data.

**A few things to keep in mind**

- A single snapshot is one possible "day 1"; forecasts get less certain with time.
- A forecast value at a 4 km grid point is an **average over a 4 km square**, not a measurement at one spot.
- Colour and scale choices (Step 5 and Step 8) change how people read risk. Choose honestly.

### Suggested next steps

1. **netCDF with xarray.** Learn the `xarray` library, which reads netCDF files and keeps lon/lat/time with the data. The grid code from Step 3 becomes one line.
2. **More days.** Replace the practice days with real day 2, day 3 files. Your Step 8b code already supports it.
3. **Verification.** Compare the forecast at the grid point nearest a weather station (Nairobi, Mombasa, Kisumu) with the station's observation. Compute the error. This is how forecast skill is measured.
4. **Zoom in on a county.** Use the county polygon with `point_in_ring` to extract just the grid points inside one county and compute their mean rainfall.
5. **Time series and anomalies.** Plot a point's Tmax over many days; compare to the normal for that month.
6. **Other layers.** Add wind arrows (`ax.quiver`), contours (`ax.contour`), or town names.

---

## Appendix: what is in this folder

```text
day1_map_tutorial.md          this tutorial
final_day1_map.py             the assembled script
data/                         day1.txt (the real data), practice_day2..4.txt (made-up, Step 8b)
steps/                        one runnable script per step
borders_cache/                downloaded border files (GeoJSON, plus cartopy's Natural Earth shapefiles)
images/                       all outputs shown above
```

## Appendix: what is a guess in this tutorial

- Column 3 = rainfall in mm/day, columns 4 and 5 = Tmin and Tmax in degrees Celsius. Only the ordering Tmin <= Tmax is proven by the data.
- The vertical stripe at lon 32.7 to 33.1 is treated as a data artifact; its cause is unknown.
- The practice days (Step 8b) are invented and are not weather.
- The `apt` package names in Step 0 are standard Debian names but were not run in the test environment (Python libraries were already present). The venv route was tested.
