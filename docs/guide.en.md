# TrackWorm 0.14 for Windows

[Home](../README.md) · [Downloads](https://github.com/Poon-KK/TrackWorm/releases/tag/v0.14.0-beta.1) · [中文](guide.zh-CN.md) · [Runtime](runtime.md) · [Architecture](inside-a-build.md)

The current editor uses Chinese control labels. The labels below match the controls you will see on screen.

## First drive

1. On Windows 10/11 x64, run Setup or the portable EXE. Both include Python and the geometry libraries. WebView2, Edge or Chrome hosts the window. [Preparing an offline PC](runtime.md).
2. Choose **我的项目 → 新建项目** (My projects → New). Name your project. To resume, choose **编辑地图** (Edit map). Save a separate draft before testing another configuration. An existing model keeps its old geometry until rebuilt.
3. Choose **选线 → A/B 路线 → 使用样例** to try the bundled sample. For a real route, search or place A and B on the map. Pick a short stretch with a hill, bend and junction you know.
4. Open **道路** (Road) and apply **山路预设** (Mountain preset) before editing individual controls. Start with **标准** (Standard width) and **跟随山势** (Follow terrain). Use the two cars to judge passing space. The design sample illustrates the controls. The built preview shows your actual route.
5. Open **导出 → 生成赛道** (Export → Build). Leave the default project and AC package enabled. **生成任务** tracks jobs. Switch jobs or cancel from there. Allow the final file write to finish. Clearing job history leaves saved projects intact.
6. Inspect the minimap and elevation profile. Check the inside of a tight bend, bridge approaches and pit position. Edit and rebuild if required.
7. Set **AC 游戏目录** to the game root containing `content/tracks`. Try automatic discovery, an all-drive scan or manual selection. Install the current result into AC, select a layout and open practice in Content Manager. You can also import the track ZIP into CM. Driving requires Assetto Corsa. CM is needed for its own launch flow.

Select a project and press Space to preview it. Archive for later, restore a mistaken deletion from the recycle bin and back up anything you want to keep before permanent deletion. Installed tracks and separately exported copies have their own lifecycles.

## Choose the roads

| Action | When to use it |
|---|---|
| 自动导航 · Navigation | A to B, with optional independent routing for the return. One-way streets can change the distance. |
| 自定义走线 · Custom | Add a point **after** a fork on your chosen branch. Drag it or insert another point until the preview follows the road. Check the layer at bridges. |
| 区域路网 · Road network | Draw a rectangle or close a polygon. Free roam keeps eligible roads inside it. 指定走线 adds a preferred path while keeping side streets. |
| 纯地形 · Terrain | Prepare a landscape for external modeling. Choose a road mode if you need a drivable surface. |

A visible basemap does not guarantee routing or elevation service availability. Check the direction of travel, one-way rules and connectivity. Reduce the area, remove suspect waypoints one at a time or supply local OSM and elevation files. Searches and online planning send queries or coordinates to the selected services.

## Road and terrain

- **Width.** Start with the map tags. Look at 路宽明细与道路 ID for the evidence behind each segment. Compensation affects estimates. A minimum width opens bottlenecks. A fixed total width overrides automatic settings. A measured per-road override takes priority. Two 1.86 m cars in the sample give a useful sense of scale.
- **Slopes.** Compare input DEM and final deck at the same distance in the profile. Move toward 更平缓 for abrupt crests or 保留更多起伏 for a more pronounced climb. Check that 全程平地 is off if the hill disappears. For repeated ripples, try 弯心与交叉口 → 加强平顺. Hold width and route constant between tests.
- **Detail.** Denser sampling increases mesh cost. It cannot recover measurements missing from the DEM. For long routes, use 路线地形范围 to follow the route, for example after 10 km with 150 m on each side. Keep full terrain when the entire valley matters.
- **Survey data.** Under 实测修正 · 手机与轨迹日志, use a single RoadLog 1.1 ZIP up to 64 MiB, GPX with elevation, latitude/longitude/altitude-in-metres CSV or a comma-separated LOG with a lat,lon,alt header. Use WGS84 decimal degrees. Compare the track first and enable fitting after checking alignment. Inertial readings alone cannot locate a road.
- **Cross-section.** A 2% crown across a 4 m half-width drops 8 cm. Adjust center height, crown, ditches, markings and guardrails separately. Zero ditch depth removes the ditch. P marks the pit, S the start and H a hotspot. Verify the snapped positions after building.

## Scenery

Start with bundled materials. When sampling local tracks, inspect the candidates in 检查本机树木. The loose, balanced and strict thresholds are 60, 78 and 90. The top 12 candidates can overlap. Review the source license before sharing imported assets.

Set density separately from distribution. 沿路为主 favors roadside visibility, 近远均衡 mixes roadside and distant trees, and 全区均匀 fills an area. Edit individual trees in 编辑植被. Check the outside of a bend and the sightline to the exit before reinstalling.

In 环境与分区, use 自动 · 按 OSM 用地 for mapped buildings and land use. For manual work, select 仅使用手绘分区, choose village, housing, business, industry, water or exclusion, then draw and finish the polygon. Keep the same input data, seed and settings to reproduce a layout. Each project supports up to 24 zones, 3–96 vertices per zone and up to 550 buildings. Slope, water and road clearances reduce the final count. Water is visual. Trace complex shorelines manually. Bridge decks and supports depend on road tags and layer data. Missing interchange geometry needs manual work.

## Exports

| Output | Next step |
|---|---|
| .twproj | Reopen a built model or use it as a conversion template. Retain the recipe, inputs and seed to regenerate. |
| AC ZIP | Install in AC. Check the selected layout, map, surfaces and start points. |
| OBJ | Keep the MTL and textures with the model. |
| FBX | Refine externally. Preserve scale, orientation, object names and materials for reimport with the original template. |
| BeamNG DAE · Beta | Static Z-up geometry in metres with groups, normals and UVs. Supply trees, materials, a level, collision, spawn points and AI roads in the target editor. |

## AI workspace

Switch to 硬核模式, open AI 工作台 → 连接设置, choose a provider and test your model and key. Verify custom base URLs. The provider may charge for requests. Ordinary modeling works without it. Review selected file excerpts and route coordinates before sending them. Ask for a specific change, review the difference and choose 确认应用到本机 to apply. [API, review process and examples](interfaces.md).

## Run from source

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
.\.venv\Scripts\python.exe launch.py --studio-server
~~~

Open the local URL printed in the terminal. For the native window, run `launch.py` without the server flag. [Offline example and packaging](contributing.md) · [Report an issue](https://github.com/Poon-KK/TrackWorm/issues).
