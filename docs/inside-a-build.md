# 从地图到轮胎下面的路 · Inside a build

[首页 / Home](../README.md) · [操作指南](guide.zh-CN.md) · [Interfaces](interfaces.md) · [复现与测试 / Reproduce](contributing.md)

## 一次构建经过哪些模块 · Data flow

~~~mermaid
flowchart TD
    UI["Studio / CLI"] --> A["选择路线或边界 · Selection"]
    A --> B["OSM 道路、层级、用地 · Road graph"]
    A --> C["DEM 地形采样 · Terrain"]
    B --> D["走线、分段路宽 · Alignment and width"]
    D --> E["里程与纵坡 · Vertical fit"]
    C --> E
    X["可选实测 · Survey"] --> E
    E --> F["分层路面与接缝 · Deck mesh"]
    F --> G["标线、护栏、桥梁 · Road furniture"]
    B --> H["建筑、水面、植被 · Scenery"]
    C --> H
    F --> H
    C --> I["场景与工程 · Scene and project"]
    G --> I
    H --> I
    I --> J["AC ZIP · KN5 / surfaces / map"]
    I --> K["OBJ / FBX / DAE"]
    I --> L[".twproj / preview / provenance"]
~~~

纯地形可以从高程直接走到场景。AI 工作台通过审核过的操作改配方，下一次构建仍走同一条几何流水线。
Terrain-only builds bypass routing. AI proposals pass through review and feed the same local builder.

## 1 · 选线与宽度 / Route and width

相邻的两个发卡弯在平面上可能只差几米，沿路却隔着几百米。路线需要保留节点连接、方向和层级。A/B 选一条连续路径，返程可独立计算。框选路网时按边界裁切，指定主线后仍能保留支路。

Two bends can be close on a map yet far apart along the road. The graph carries connectivity, direction and layers. Route mode selects an ordered path. Area mode clips eligible roads to a boundary and can mark a preferred path inside it.

道路标签提供宽度证据。缺项时结合相邻道路、车道数和路型估算，在变化处渐变。估宽补偿作用于估算段。按 ID 指定的宽度可以校正局部。用路宽明细检查数据来源，特别留意双向分离的道路。
Width evidence comes from tags, connected segments, lane counts and road classes. The geometry tapers across changes. Check divided roads and use per-road overrides when measurements are available.

[Selection](../trackbench/backend/selection.py) · [OSM](../trackbench/backend/osm.py) · [Width tags](../trackbench/backend/route_width_tags.py) · [Neighbors](../trackbench/backend/width_neighbors.py) · [Road design](../trackbench/backend/road_design.py)

## 2 · 始终沿着路量坡 / Longitudinal fit

DEM 网格描述一片地表。在陡坡旁，它可能同时覆盖道路和边坡。先把高程与沿线里程对应，再用观测可信度和地形估计约束高度。用一个简化式理解拟合目标：

~~~text
cost = Σ wᵢ (hᵢ − referenceᵢ)² + Σ λᵢ (hᵢ₋₁ − 2hᵢ + hᵢ₊₁)²
~~~

第一项约束偏离参考高度的程度。第二项对连续坡度的变化加权。等距采样时，稳定长坡的二阶差分为零，孤立的坑和尖峰则会产生较大代价。急弯和剧烈变坡处增加局部权重，并把影响扩散到前后路段。实测数据按位置匹配，离群点降低权重。迭代最多 24 轮，最大改变量小于 1 毫米时可提前结束。这个数值衡量求解的稳定性，实际误差还取决于地形分辨率和轨迹质量。

A DEM cell may cover both the shoulder and a hillside. The solver balances fidelity to observations against changes in grade. A steady climb has zero second difference at uniform spacing. A short dip has a large penalty. The fit increases smoothing locally and tapers it along both approaches. Outliers carry less influence. The 1 mm stopping criterion measures iteration-to-iteration change, **not survey accuracy**.

[Terrain profile](../trackbench/backend/terrain_profile.py) · [Survey input](../trackbench/studio/roadlog.py) · [Solver](../trackbench/backend/vertical_fit.py) · [Long-route corridor](../trackbench/backend/road_corridor.py)

## 3 · 中心线顺了，为什么弯心还能颠？ / Why a smooth centerline can still feel rough

轮胎压在三角面上。相邻两面即使共享一条边，也可能像折起来的纸那样改变朝向。程序在同层路面上检查共享边两侧的坡度突变，局部修整尖楔与折痕。桥头与下层实际网格对接，标线和护栏再取修整后的路面高度。

The tire follows a surface. A shared edge can join two faces at a sharp angle even with a smooth centerline. The builder fairs neighboring triangles within a layer and aligns bridge approaches to the underlying mesh. Markings and barriers then sample the corrected deck.

**读懂 deck_audit**　8° 是诊断筛查值。统计忽略任一侧面积不超过 0.0025 m² 的小三角面。对比时固定输入、路宽和采样参数。再检查实际轮迹、桥头、起点和跨层过渡。
The audit screens same-layer folds above 8° and excludes edges touching a face of 0.0025 m² or less. Keep inputs and settings fixed between runs. Test wheel paths and layer transitions separately in the simulator.

[Deck solver](../trackbench/backend/deck_fit.py) · [Bridges](../trackbench/backend/bridge_assets.py) · [Markings](../trackbench/backend/road_markings.py) · [Barrier collision](../trackbench/backend/guardrail_collision.py)

## 4 · 场景和导出 / Scene and delivery

地图已有的建筑轮廓与推算的填充建筑分开处理。自动布局按地块用途、道路净距、水面、坡度和随机种子决定位置。指定留空能给精修保留空间。较长路线沿走廊建地形，控制网格与植被覆盖面积。树木候选按名称、尺寸、模型和贴图筛选，再按密度与分布布置。

Mapped footprints and procedural infill have distinct origins. Zoning uses land use, clearance, water, slope and a seed. Exclusions reserve space for hand-built assets. A corridor bounds terrain and vegetation cost on long drives. Candidate trees are ranked by name, geometry and texture evidence.

AC 导出将场景写成 KN5 和赛道目录，附布局、小地图、表面定义和来源信息。外部精修保留模板工程。导入 FBX 前检查单位、轴向和材质。DAE 提供静态几何，关卡配置由目标工具完成。
AC export writes KN5 and track layouts, maps, surface definitions and provenance. Keep the template project when editing FBX. The DAE path supplies static geometry for further level work.

[Districts](../trackbench/backend/districts.py) · [Landscape](../trackbench/backend/landscape.py) · [Tree ranking](../trackbench/ac_forest.py) · [KN5](../trackbench/kn5.py) · [Maps](../trackbench/cartography.py) · [FBX](../trackbench/backend/fbx.py) · [DAE](../trackbench/backend/collada.py)

## 5 · 从哪里读源码 / Source map

| 目录或文件 | 责任 / Responsibility |
|---|---|
| [launch.py](../launch.py) · [studio/desktop.py](../trackbench/studio/desktop.py) | 进程入口、窗口与本机服务 / Launch modes, window host and loopback server |
| [studio/web](../trackbench/studio/web) | 地图、三维样段、参数及成品预览 / Maps, design sample, settings and viewer |
| [studio/server.py](../trackbench/studio/server.py) · [jobs.py](../trackbench/studio/jobs.py) · [build_worker.py](../trackbench/studio/build_worker.py) | 请求、排队、取消与构建进度 / Requests, job queue, cancellation and worker progress |
| [library.py](../trackbench/studio/library.py) · [recipe.py](../trackbench/studio/recipe.py) · [ac_link.py](../trackbench/studio/ac_link.py) | 项目生命周期、参数、安装与 CM / Library, recipes, installation and practice |
| [backend/pipeline.py](../trackbench/backend/pipeline.py) · [scene.py](../trackbench/backend/scene.py) · [products.py](../trackbench/backend/products.py) | 输入、场景装配与产物 / Input, scene assembly and products |
| [assistant_api.py](../trackbench/studio/assistant_api.py) · [Skill](../trackbench/studio/data/skills/trackworm/SKILL.md) | 提案、文件边界与应用 / Plans, scoped files and application |
| [tests](../tests) · [examples](../examples) · [scripts](../scripts) · [windows](../windows) | 回归样例、构建与分发 / Tests, examples, packaging and distribution |
