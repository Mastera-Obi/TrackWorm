# TrackWorm · 把家门口的路开进神力科莎
**Turn real roads into drivable Assetto Corsa prototypes.**

[![Windows x64](https://img.shields.io/badge/Windows_x64-0.14.0--beta.1-175cd3)](https://github.com/Poon-KK/TrackWorm/releases/tag/v0.14.0-beta.1)
[![Apple Silicon](https://img.shields.io/badge/macOS_14%2B-Apple_Silicon-303842)](docs/runtime.md#macos-apple-silicon)
[![License](https://img.shields.io/badge/PolyForm-Noncommercial-363c50)](LICENSE)
[![BeamNG](https://img.shields.io/badge/BeamNG-DAE_preview-e36531)](docs/guide.en.md#exports)

**[下载 Windows 安装程序 · Setup](https://github.com/Poon-KK/TrackWorm/releases/download/v0.14.0-beta.1/TrackWorm-0.14.0-beta.1-Setup.exe)**　·　[便携版 · Portable](https://github.com/Poon-KK/TrackWorm/releases/download/v0.14.0-beta.1/TrackWorm-0.14.0-beta.1.exe)　·　[源码 · Source](https://github.com/Poon-KK/TrackWorm/releases/download/v0.14.0-beta.1/TrackWorm-0.14.0-beta.1-Source.zip)

**[Mac 安装与构建 · Apple Silicon](docs/runtime.md#macos-apple-silicon)**　解压本分支构建的 `TrackWorm-0.14.0-beta.1-macOS-arm64.zip`，打开 `TrackWorm.app`。需要 macOS 14 或更高版本。上方 Windows 和源码链接指向上游版本。

On macOS 14 or later, open the app in this branch’s ARM64 archive. The Windows and source downloads above are upstream builds.

[中文使用指南](docs/guide.zh-CN.md) · [English guide](docs/guide.en.md) · [运行环境 / Runtime](docs/runtime.md) · [原理与架构 / Architecture](docs/inside-a-build.md) · [更新记录 / Changes](docs/changes.md) · [贡献 / Contribute](docs/contributing.md)

导航总想带你钻隧道，你偏想跑隧道上面那几个发卡弯？在岔路分开后补一个点，看看预览线有没有绕上山。想顺道拐进旁边的村子，就圈一片路网。TrackWorm 会把地图上的路、山坡和沿途景物搭成一版能试跑的粗模。先开一趟，再把时间花在你最熟悉的弯、路口和地标上。

Pick the bends you want to drive, or outline a neighborhood and keep the side streets. TrackWorm builds a first pass from OpenStreetMap and elevation data. Drive it in Assetto Corsa, then refine the places you know best in the editor, in Blender or with the optional AI workspace.

![用两台车判断会车空间。三维样段演示参数效果 / Compare road widths in the interactive design sample](docs/media/road-design.png)

*上图是可旋转的三维样段。实际路线在生成后的项目成品中查看。 / The design sample illustrates settings. Open the built project to inspect your route.*

## 🏁 先跑一条路 · First drive

1. **我的项目 → 新建项目**。起个名字，打开「选线」，点「使用样例」或在地图上选 A、B。
   Start a project and try the sample, or pick two points on the map.
2. **道路 → 山路预设**。先看两台车能否会车，再选「跟随山势」。短路段适合第一轮试跑。
   Apply the mountain preset, check the passing space and follow the terrain.
3. **导出 → 生成赛道**。在「生成任务」里打开成品，检查小地图、剖面和出生点。
   Build the track. Check the map, elevation profile and spawn position.
4. **安装到 AC → 在 CM 打开练习**。首次使用先设置 AC 目录。也可把赛道 ZIP 拖进 Content Manager。
   Locate AC, install the track and open practice in Content Manager, or import the track ZIP into CM.

编辑器支持 Windows 10/11 x64 和 Apple Silicon Mac。成品程序随附 Python 和几何库。在 Windows 上安装 Assetto Corsa 试跑。在线地图需要网络，离线样例、建模和导出无需模型账号。
Both builds include Python and geometry libraries. Use AC on Windows to drive the exported track. Online maps need a connection. The offline demo, geometry and export work without an AI key.

## 🗺️ 从一条路到一个小镇 · Route, district or terrain

| 想做什么 / Goal | 去哪里 / Controls | 得到什么 / Result |
|---|---|---|
| 跑一段山路 / Point to point | A/B → 自动导航或自定义走线 | 途经点控制走向，可单独规划返程。Shape the route and plan a separate return. |
| 自由漫游 / Free roam | 区域路网 → 矩形或多边形 | 保留选区内可通行支路，还能指定主线。Set a preferred route without losing the branches. |
| 先做山体 / Terrain | 纯地形 | 给外部建模工具的地形底稿。A landscape to model on. |
| 加街区和桥 / Scenery | 环境与分区 | 复用地图轮廓，手绘村落、水面和留白。Combine footprints, generated blocks and exclusions. |
| 修坡和弯心 / Surface | 道路 → 实测修正、弯心与交叉口 | 对照轨迹，处理短波和接缝。Compare measurements and smooth local folds. |
| 接着精修 / Exchange | 导出 → OBJ、FBX、DAE | Continue in a DCC tool. BeamNG DAE is a **static scene beta**. Configure materials, collision and spawns in the target editor. |

| 画出一个分区 / Draw a zone | 生成的河湾小镇样例 / Fictional river town |
|:---:|:---:|
| ![Draw a district on the map](docs/media/draw-district.png) | ![Fictional town with water, buildings and a bridge](docs/media/river-town.png) |

两张图分别演示选区工具和虚构样例。地图有轮廓时沿轮廓建，缺失的楼房按用地、道路和种子推算。
These are separate examples. Mapped footprints come from the data. Infill is generated from land use, road clearance and a seed.

## 🔧 怎么做出来的 · How it works

OSM 提供道路走向、标签和连接关系。DEM 提供地面高程。程序沿里程拟合纵坡，再处理同层路面三角形的接缝。这样可以分别检查「山还在不在」和「轮胎压过弯心时有没有折痕」。[查看算法、源码入口和诊断方法](docs/inside-a-build.md)。

The builder fits a longitudinal profile along the route, then checks the angle across shared mesh edges on each layer. A smooth centerline can still hide a crease under a wheel. [See the pipeline, source map and reproducible checks](docs/inside-a-build.md).

**AI 工作台 / Agent interface** · [Skill](trackbench/studio/data/skills/trackworm/SKILL.md) · [系统提示词 / Prompt](trackbench/studio/data/skills/trackworm/system-prompt.md) · [本地 API / API](docs/interfaces.md)

> 在当前项目找出折角最大的三个位置。保留路宽和路线，先列出修改前后的参数，等我确认。
> Find the three largest folds. Keep the width and route. Show the proposed parameter changes before applying them.

## 🧪 不接地图也能验证 · Offline quickstart

从源码目录运行。首次安装依赖需要网络。 / From the source root, install the dependencies once and run the local fixture.

macOS Apple Silicon

~~~sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements-macos.txt
.venv/bin/python examples/offline_demo.py
~~~

Windows x64

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
.\.venv\Scripts\python.exe examples\offline_demo.py
~~~

打开 `demo-build/tw_sample_hills.zip`。这个合成样例的去程为 **304.56 m**，返程为 **612.11 m**。比较两个布局的小地图，就能看到单行道怎样改变回程。
The sample uses a one-way street. Compare the two minimaps in the ZIP to see why the **612.11 m** return differs from the **304.56 m** outbound leg.

## 🤝 带一段你熟悉的路来 · Help improve TrackWorm

[报告问题 / Issues](https://github.com/Poon-KK/TrackWorm/issues) · [提交改动 / Pull requests](https://github.com/Poon-KK/TrackWorm/pulls) · [构建与测试 / Build and test](docs/contributing.md)

遇到奇怪的坡顶？给出最小复现路段、行驶方向和预期效果就很有帮助。也欢迎补充素材、导出器、测试和翻译。公开分享前，先移除私人轨迹、密钥和无权再分发的素材。
A short reproducible segment, direction of travel and expected result make a great report. Contributions to exporters, assets, tests and translations are welcome. Remove private tracks, credentials and unlicensed assets first.

**免费供非商业使用，公开完整源码。** 原创部分采用 [PolyForm Noncommercial 1.0.0](LICENSE)。第三方依赖、地图和导入素材各有许可，见 [NOTICE](NOTICE)。
**Free for noncommercial use, with full source available.** Third-party components, map data and imported assets retain their own terms. © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
