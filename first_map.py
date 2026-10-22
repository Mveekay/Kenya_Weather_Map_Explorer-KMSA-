import xarray as xr
import matplotlib.pyplot as plt

ds = xr.open_dataset("weather.nc")
air = ds["air"]

snap = air.isel(time=0)   # the first time step
print(snap.time.values)   # which moment this is
print(snap.attrs)         # units and description

snap.plot()
plt.savefig("map1.png")
print("saved map1.png")
plt.figure()
point = air.sel(lat=50, lon=260, method="nearest")
point.plot()
plt.savefig("trend.png")
print("saved trend.png")
