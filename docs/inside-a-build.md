# 读懂一次构建 · Inside a build

从同一段山路出发，A/B 模式生成一条要驾驶的路线，自由漫游模式把选区内可通行的支路一起做出来，纯地形模式则交付可以继续编辑的山体。三种模式共用工程与导出流程。  
An A/B build follows a chosen route. Free roam retains eligible branches inside the boundary. Terrain-only builds produce a landscape for editing. All three use the same project and export pipeline. [首页 / Home](../README.md)

~~~mermaid
flowchart TD
    selection["选路或圈选 / Route or boundary"] --> roads["道路与标签 / Road graph"]
    selection --> dem["高程采样 / DEM samples"]
    roads --> design["路线、路宽与纵坡 / Alignment, width, grade"]
    dem --> design
    dem --> mesh["地形与场景网格 / Terrain and scene meshes"]
    design --> mesh
    mesh --> project["可编辑工程 / .twproj"]
    project --> game["KN5、碰撞、小地图 / Game package"]
    project --> exchange["OBJ and FBX"]
~~~

| 源码入口 / Start here | 能从中读到什么 / What to look for |
| --- | --- |
| [pipeline.py](../trackbench/backend/pipeline.py) · [osm.py](../trackbench/backend/osm.py) | 选区和地图输入怎样变成可建模的路网。How the builder reads map input and constructs a usable road network. |
| [route_width_tags.py](../trackbench/backend/route_width_tags.py) · [width_neighbors.py](../trackbench/backend/width_neighbors.py) | 道路宽度的证据从哪里来，以及缺失、分叉和相互矛盾时如何回退。How tagged widths and nearby evidence are resolved when road data is incomplete. |
| [road_profile.py](../trackbench/backend/road_profile.py) · [road_corridor.py](../trackbench/backend/road_corridor.py) | 实测或栅格高程怎样影响纵断面，以及长路线如何节省地形网格。How elevation shapes the road profile and a corridor bounds long-route terrain. |
| [road_markings.py](../trackbench/backend/road_markings.py) · [guardrail_collision.py](../trackbench/backend/guardrail_collision.py) | 哪些网格用于视觉标线，哪些网格提供护栏碰撞。Where visual markings and physical guardrail geometry are generated. |
| [project.py](../trackbench/project.py) · [kn5.py](../trackbench/kn5.py) · [cartography.py](../trackbench/cartography.py) | 怎样保存工程、写游戏模型，以及从实际路线生成小地图及封面。How projects, game models, maps and covers are written. |
| [jobs.py](../trackbench/studio/jobs.py) · [ac_link.py](../trackbench/studio/ac_link.py) · [assistant_api.py](../trackbench/studio/assistant_api.py) | 怎样跟踪构建、连接本机游戏，以及审核并执行 AI 提出的操作。How the editor tracks jobs, integrates with the game and handles reviewed AI changes. |

### 可以自己复现的检查 · Reproduce a local check

完成源码环境安装后，在仓库根目录运行以下两行。样例在本机创建小型合成高程，使用随附 OSM 文件，分别生成去程和返程。去程 **304.56 m**、返程 **612.11 m**，工程网格有 **40,123 个面**。`demo-build` 下有 FBX 与 OBJ。打开 `tw_sample_hills.zip` 可以看到两套游戏布局以及各自的小地图、表面定义和出生点模型。

Run the commands from the repository root after installing the source dependencies. The synthetic OSM and elevation fixture produced an outbound route of **304.56 m**, a return of **612.11 m** and a **40,123-face** mesh. Find the FBX and OBJ in `demo-build`, and inspect `tw_sample_hills.zip` for two game layouts with their own minimaps, surface definitions and spawn marker models.

```powershell
.\.venv\Scripts\python.exe examples\offline_demo.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

可选的 Blender 往返测试需要先将 `TRACKBENCH_TEST_BLENDER` 设为本机 `blender.exe` 的完整路径。它会在临时目录中编辑 FBX，再用原工程重新打包。游戏内验证应另外记录车辆、布局和出生点。  
Set `TRACKBENCH_TEST_BLENDER` to your local Blender executable to include the optional FBX round-trip test. The test edits and repackages a model in a temporary directory. Report the car, layout and spawn point separately for in-game tests. [Offline example](../examples/offline_demo.py) · [FBX round-trip test](../tests/test_backend_mesh_import.py) · [Release verification](https://github.com/panshangru-netizen/TrackWorm/releases/tag/v0.8.0-beta.2)
