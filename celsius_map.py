import xarray as xr
import matplotlib.pyplot as plt

ds = xr.open_dataset("weather.nc")
air_c = ds["air"] - 273.15          # Kelvin to Celsius
air_c.attrs["units"] = "°C"

# Map: first time step
snap = air_c.isel(time=0)
snap.plot(cmap="coolwarm", cbar_kwargs={"label": "Temperature (°C)"})
plt.title("Air temperature, 2013-01-01 00:00")
plt.savefig("map_celsius.png", dpi=150)

# Trend at one point
plt.figure(figsize=(10, 4))
point = air_c.sel(lat=50, lon=260, method="nearest")
point.plot()
plt.ylabel("Temperature (°C)")
plt.title("Temperature at 50°N, 260°E, 2013-2014")
plt.savefig("trend_celsius.png", dpi=150)

print("done")

