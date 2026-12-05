# TrackWorm for Windows

[Project home](../README.md) · [中文指南](guide.zh-CN.md)

## Run the desktop editor

Use the portable EXE or the per-user Setup on 64-bit Windows 10 or 11. The desktop package includes the Python runtime, geometry libraries and the offline Wutong Mountain sample. The native window uses WebView2, with Edge or Chrome as alternative hosts. Setup can download WebView2 when required. For offline setup on a fresh PC, put Microsoft's x64 Evergreen Standalone Installer, named `MicrosoftEdgeWebView2RuntimeInstallerX64.exe`, beside TrackWorm Setup.

Choose Simple mode for map editing. Map Editor, Build Results and Projects are the three main pages. The shipped interface uses Chinese labels. Choose Expert mode for the parameter editor, cross sections, build recipes and the separate AI workbench.

## Build your first track

1. On **地图编辑** (Map Editor), choose **A/B 路线** and **使用样例** (Use sample), or find a place by name, click the map or enter WGS 84 coordinates.
2. Choose automatic navigation, or place control points on the junctions you want to pass. For free roam, choose **区域路网**, draw a polygon and close it. You can set a primary route while keeping the roads around it. For a landscape without a driving surface, select **纯地形**.
3. Select **快速** (Quick) for an initial build. The four presets set road and terrain sample spacing to 6/48, 3/24, 2/12 and 1/6 metres. Smaller spacing increases mesh density and build time.
4. Choose road and ground materials, vegetation density and optional guardrails. A road following the terrain is the default. For a mountain route, inspect the generated elevation profile and compare it with a GPX/CSV survey if available. A DEM measures terrain; bridge decks and tunnel alignments may require manual verification.
5. Click **生成赛道** (Generate track). Switch between queued jobs, cancel a selected job, or return to the map. On the results page, orbit the mesh, inspect the longitudinal profile and edit vegetation. Save a new project copy when you want to compare alternatives.
6. Choose **安装到 AC**. The editor detects Steam libraries, can scan local drives, and accepts a manual game directory containing `acs.exe` and `content/tracks`. Once installed, open practice in Content Manager and confirm the track and layout. Assetto Corsa is required for driving; Content Manager is required for the CM workflow.

## Data, scale and export

The built-in sample provides local map, road and elevation data. New online regions need reachable map and routing services. Local OSM road data and HGT elevation tiles offer an offline alternative. GPX, KML, GeoJSON and CSV routes can also be imported.

Build city districts in separate projects by giving each a boundary. When you want to drive across adjacent districts in a single layout, build an area covering the roads that connect them.

Width estimation prefers an OSM width tag or complete per-lane widths. For missing data the builder checks nearby segments on the same carriageway, then uses lane count, road class and context. The project records the source of the width. Long A/B routes can use an adjustable terrain corridor. Free roam retains the selected road network.

The default driving outputs are an independent `.twproj` and an installable AC ZIP. The latter contains KN5 geometry, physical surfaces, spawn markers, a minimap and CM artwork. Optional OBJ and FBX outputs use metres. Reimporting an edited FBX requires Blender and the original project as a template. Respect the original licenses of locally sampled track assets.

## Project and AI workflows

Projects normally live under `Documents/TrackWorm/Projects`. The library supports drafts, search, archives, editing, recovery from the recycle bin and permanent deletion. Keeping a `.twproj` lets you export again without refetching the original map.

In Expert mode, edit a JSON recipe or use the supported code editor to submit a build. In the separate AI workbench, choose your provider or local Ollama, configure the connection, choose a project and select the file excerpts to include. The workbench shows proposed changes and waits for confirmation before executing them locally. A provider may charge for its own API.

For a local agent or script, run `TrackWorm.exe --studio-server` and use the printed loopback address. `POST /api/ai/plan` returns an ID, actions and changes. Present these to the user before submitting the approved ID to `POST /api/ai/apply`. [Bundled tool instructions](../trackbench/studio/data/skills/trackworm/SKILL.md) · [System prompt](../trackbench/studio/data/skills/trackworm/system-prompt.md)

## Run from source

From the repository root in Windows PowerShell, with Python 3.12 x64 available:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
.\.venv\Scripts\python.exe launch.py --studio-server
```

Open the loopback address printed in the console. For a small, reproducible build without online map services, run the following commands from another terminal:

```powershell
.\.venv\Scripts\python.exe examples\offline_demo.py
.\.venv\Scripts\python.exe -m trackbench.backend --help
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The synthetic sample writes its outputs to `demo-build`. To rebuild the Windows EXE, install `requirements-build.txt` and use `scripts/build-windows.ps1 -Python .\.venv\Scripts\python.exe`. Supply `-InstallerCompiler` with an Inno Setup compiler path to build Setup as well. See the [build scripts](../scripts) for the packaging inputs and source archive process.
