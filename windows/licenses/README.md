# TrackWorm Windows distribution notices

TrackWorm's original code and examples use PolyForm Noncommercial 1.0.0.
Each runtime or tool below retains its own license. Full license texts are included
in this directory. They are also packed inside the portable executable.

| Component | Version in this build | Upstream source |
| --- | --- | --- |
| CPython | 3.12.11 x64 | https://www.python.org/downloads/release/python-31211/ |
| Tcl/Tk | 8.6.12 | https://www.tcl.tk/software/tcltk/download.html |
| PyInstaller bootloader | 6.22.2 | https://pypi.org/project/pyinstaller/6.22.2/#files |
| Shapely | 2.1.2 | https://pypi.org/project/shapely/2.1.2/#files |
| GEOS shared library | 3.13.1 | https://download.osgeo.org/geos/geos-3.13.1.tar.bz2 |
| NumPy and its bundled components | 2.5.5 | https://pypi.org/project/numpy/2.5.5/#files |
| Pillow | 13.0.0 | https://pypi.org/project/Pillow/13.0.0/#files |
| Microsoft Visual C++ runtime | CPython and bundled wheel runtime | https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist |
| Inno Setup installer stub | 6.7.0 | https://github.com/jrsoftware/issrc/releases/tag/is-6_7_0 |
| Leaflet | 1.9.4, BSD-2-Clause | https://github.com/Leaflet/Leaflet/tree/v1.9.4 |
| Microsoft WebView2 SDK bindings and loader | 1.0.2903.40, accompanying package license | https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.2903.40 |
| Microsoft WebView2 Evergreen Bootstrapper (Setup only) | 1.3.323.19, distributed unmodified | https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution |
| Wutong OSM extract | Open Database License 1.0 | https://www.openstreetmap.org/copyright |
| Mapzen terrain tiles | Regional sources and attribution in the shipped DEM manifest | https://github.com/tilezen/joerd/blob/master/docs/attribution.md |

See the NumPy license for the bundled OpenBLAS license, runtime-library notices
and source locations. Shapely uses GEOS dynamically under the LGPL. The
separate full source ZIP includes the original GEOS release archive. The
application may be modified for the user's permitted use. Reverse engineering
the linkage to debug user-modified LGPL libraries is permitted.

To replace GEOS, build compatible x64 GEOS and GEOS C libraries with the
wheel's C API version. Put `geos.dll` and `geos_c.dll` in a directory you
control. Set `TRACKWORM_GEOS_DIR` to that directory before launching
TrackWorm. The frozen application uses them from its per-run extraction
directory. The same application works with the compatible modified libraries.
See the build script if you want to rebuild a complete executable.
