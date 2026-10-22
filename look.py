import xarray as xr

ds = xr.open_dataset("weather.nc")
print(ds)

