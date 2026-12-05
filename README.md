# TrackWorm

![TrackWorm · 把地图上的路开进游戏 / Build a drivable track from map data](docs/media/trackworm-terrain.webp)

**从地图选一条路，把它开进《神力科莎》。** TrackWorm 是一款 Windows 赛道编辑器。你可以选择山路、圈出整片街区，或者单独提取地形。在本机预览三维模型，调整路面和植被，再安装到 Assetto Corsa，用 Content Manager 打开练习。

**Pick a road on a map and drive it in Assetto Corsa.** TrackWorm is a Windows track editor for point-to-point routes, free-roam road networks and standalone terrain. Preview the mesh locally, edit the surfaces and vegetation, then install the track and open it in Content Manager.

[Windows 安装包与便携版 · Downloads](https://github.com/panshangru-netizen/TrackWorm/releases/tag/v0.8.0-beta.2) · [中文使用指南](docs/guide.zh-CN.md) · [English guide](docs/guide.en.md) · [反馈与共建 · Issues](https://github.com/panshangru-netizen/TrackWorm/issues)

## 第一次试跑 · Your first drive

[运行库、离线安装与故障排查 / Runtime and troubleshooting](docs/runtime.md) · [读懂一次构建 / Inside a build](docs/inside-a-build.md)

| 操作 | What to do |
| --- | --- |
| **1　安装。** Windows 10/11 x64 下载 Setup，或直接打开便携版。基础建图工具随程序提供。 | **Install.** Download Setup or launch the portable EXE on Windows 10/11 x64. The map builder and native exporter are included. |
| **2　打样。** 选「简明模式 → A/B 路线 → 使用样例」，用「快速」生成梧桐山路线。内置样区支持离线试跑。 | **Try the sample.** Choose Simple mode → A/B route → Use sample and build at Quick quality. The included Wutong Mountain dataset works offline. |
| **3　检查。** 旋转模型，检查弯道、路宽和高程纵剖面。需要时重铺植被或调整设置。 | **Inspect.** Orbit the model, check the bends, road width and elevation profile. Replant vegetation or change the recipe before driving. |
| **4　开车。** 点击「安装到 AC」。程序识别 Steam 游戏库，也支持扫描本机磁盘或手动选目录。安装后在 CM 打开练习。 | **Drive.** Choose Install to AC. TrackWorm detects Steam libraries and can scan mounted drives or use a folder you select. Once installed, open the track in CM for practice. |

## 可以做什么 · Choose what to build

| 模式 / Mode | 生成结果 / Result |
| --- | --- |
| **A/B 自动导航 · A/B navigation** | 生成点到点路线，支持途经点及独立返程。Build a route between two locations, optionally adding stops and calculating a separate return layout. |
| **自定义走线 · Guided route** | 在路口依次落点，沿可用路网连接，先预览再建模。Place ordered control points at the junctions you want to drive, then inspect the route before building. |
| **全路网自由漫游 · Free roam** | 用多边形或矩形圈选区域。可再指定主线，旁边的可通行支路一起保留。Draw a boundary to build the road network inside it. An optional primary route leaves the surrounding branches available to drive. |
| **纯地形 · Terrain only** | 只生成区域山体，导出模型后继续创作。Generate a terrain mesh without a driving route and export it for further 3D work. |

## 工作原理 · How it works

1. **道路数据 / Road graph** — OpenStreetMap 提供道路几何、连接关系和可用标签。地点搜索、在线导航、本地 OSM 和 GPS 轨迹都可作为入口。TrackWorm turns OSM ways into connected road segments and accepts online routing, local map files and recorded routes.
2. **高程与宽度 / Elevation and width** — 地形格网为沿线采样提供高度。优先使用地图标宽，再用相邻同路参考、车道数及路型估算。结果页可对照输入高程、生成路面和用户观测点。The editor samples a DEM along the route, prefers tagged carriageway widths and estimates missing widths from nearby evidence. Bridge and tunnel elevations are estimates; users can compare the profile with their own measurements.
3. **在本机建模 / Local mesh generation** — 路面、路肩、标线、护栏、地形和植被转换成三维网格。独立长路线默认达到 10 km 后，只生成道路两侧各 150 m 的地形，可调范围和精度。The local builder creates the road and scenery meshes. A configurable corridor limits terrain coverage on long routes to keep the build manageable.
4. **游戏输出 / Native export** — TrackWorm 直接写入 KN5、碰撞网格、出生点、游戏小地图与 CM 封面，打成可安装的 ZIP。The native exporter writes the model, physical surfaces, spawn markers, calibrated minimap and CM artwork into an installable track package.

## 编辑与复用 · Edit and build on it

- **路面与植被 / Surfaces and vegetation.** 调整道路预设、坡度、路拱、排水沟、沥青材质、标线和护栏。按密度整片种植，也能删除挡住弯口的树。Tune road dimensions and slopes, compare materials, and control tree density and distribution. Select bundled imagery or compatible assets from your locally installed tracks. Source assets retain their own licenses.
- **工程管理 / Project library.** 保存草稿、另存方案、搜索、归档、移入回收站和恢复。Keep drafts, branch an experiment into a separate project, archive completed tracks and restore deleted work from the recycle bin.
- **模型交换 / Interchange.** `.twproj` 保存可继续编辑的工程；AC ZIP 用于安装，OBJ 和 FBX 用于后续三维制作。Save the editable project, export a game package, or continue in a 3D editor with OBJ or FBX.
- **硬核模式与 AI / Expert and AI tools.** 编辑 JSON 配方，接入自己的 API 或本机模型，选择当前工程和文件，检查并确认变更后执行。Use repeatable recipes and a scoped local tool interface. The AI workbench shows proposed changes before applying them. [内置操作 Skill / Bundled agent skill](trackbench/studio/data/skills/trackworm/SKILL.md)

## 实际验证 · Tested in Assetto Corsa

在一条 **10.42 km** 的 A/B 路线上，0.8.0-beta.2 修复了高密度网格导致的出生点下坠。使用同一辆 Abarth 500 S1 复测后，车辆在原维修位正常落地。三个独立接缝的 **92 次游戏内采样**均测到四轮载荷。另沿整条导出路线每 5 m 检查中心及左右轮迹，**6,258 个几何采样点**全部命中路面。

On a **10.42 km** A/B build, beta.2 fixed a loss of ground collision on dense meshes. An Abarth 500 S1 settled at the original pit spawn. Across three short seam-crossing drives, **all four wheels carried load in all 92 in-game samples**. A separate offline check found road surfaces at **6,258 positions** along the exported route. The release also passed 176 automated tests.

## 一起开发 · Contribute

熟悉某条路？请提一个 Issue，附上位置、选路模式、数据来源、预期和实际效果。改进几何算法、编辑器、测试、文档、翻译或 Agent 工作流程，也欢迎提交 Pull Request。附一份可复现的小工程或已获授权的样本，会让其他人更容易验证改动。

Know a road that looks wrong? Open an issue with the location, route mode, data source, expected result and actual result. Pull requests for geometry, the editor, tests, documentation, translation and agent workflows are welcome. A small reproducible project or a sample you have permission to share makes changes much easier to test.

**免费用于非商业项目，完整源码可读、可修改。** 原创部分采用 PolyForm Noncommercial 1.0.0。第三方软件、地理数据及素材沿用各自许可。

**Free for noncommercial use, with complete source available to inspect and modify.** Original project code and assets are licensed under PolyForm Noncommercial 1.0.0. Third-party components and data retain their own terms. [License](LICENSE) · [Notice and attribution](NOTICE) · [Scenery credits](trackbench/studio/data/SCENERY-CREDITS.md)

首页地形图由 TrackWorm 工程网格重新渲染。道路数据 © OpenStreetMap contributors。高程来自 Mapzen Terrain Tiles。

The header is rendered from a TrackWorm terrain mesh. Roads © OpenStreetMap contributors; elevation derived from Mapzen Terrain Tiles. [OSM attribution](https://www.openstreetmap.org/copyright) · [Elevation sources](https://github.com/tilezen/joerd/blob/master/docs/data-sources.md)
