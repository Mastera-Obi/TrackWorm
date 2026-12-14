# 接口与自动化 · Interfaces

[首页 / Home](../README.md) · [使用指南](guide.zh-CN.md) · [English guide](guide.en.md) · [开发环境 / Build](contributing.md)

## 先选服务 · Choose a service

| 入口 / Entry | 用途 / Purpose | 地址 / Address |
|---|---|---|
| `python launch.py --studio-server` | 工作台、项目、异步任务、AI。Studio, projects, jobs and agent actions. | 以终端输出的本机地址为准。Use the printed URL. |
| `python -m trackbench.backend serve --output out/jobs` | 独立后端，搜索、规划与生成。Standalone search, route and build. | 默认 / default `http://127.0.0.1:8765` |
| `python -m trackbench.backend --help` | 本地命令行，不启动工作台。Use the CLI without Studio. | Windows EXE 用 `--core` 加相同子命令。Pass the same commands after `--core` on Windows. |

macOS 应用包可直接运行 `./TrackWorm.app/Contents/MacOS/TrackWorm --studio-server`。将 `--studio-server` 换成 `--core --help` 查看建模和导出命令。 / Run the bundled executable with `--studio-server` for the editor API or `--core --help` for the command line.

本机服务保持在回环地址。两套服务使用不同的端口和请求结构。坐标按纬度、经度排列，范围按南、西、北、东排列，距离单位为米。
Keep both services on loopback. They use different ports and schemas. Use latitude then longitude, bounds in south/west/north/east order, and distances in metres.

## 工作台与 Agent · Studio and agent workflow

[Skill](../trackbench/studio/data/skills/trackworm/SKILL.md) · [Prompt](../trackbench/studio/data/skills/trackworm/system-prompt.md) · [Actions](../trackbench/studio/assistant_api.py) · [Project endpoints](../trackbench/studio/project_api.py) · [Server](../trackbench/studio/server.py)

| 顺序 / Step | 请求 / Request | 用途 / Result |
|---|---|---|
| 1 | `GET /api/projects?state=active` → `GET /api/projects/{id}` | 选工程，核对配方和修订。Select a project and read its revision. |
| 2 | `GET /api/ai/context?project_id={id}` | 核对当前模型、导出和最近任务。Inspect the current model, outputs and latest job. |
| 3 | `GET /api/ai/files?project_id={id}` | 选要提供的文本，按 URL 编码路径。Select text attachments and encode paths. |
| 4 | `POST /api/ai/plan` | 返回说明和动作提案。Request a plan from the configured provider. |
| 5 | `POST /api/ai/apply` | 用户审核后提交方案编号。Apply the reviewed plan by ID. |
| 6 | `GET /api/jobs/{id}` | 跟踪生成直到 ready、error 或 cancelled。Poll a build to a terminal state. |

第四步的 UTF-8 JSON 示例。替换成当前工程 ID，在工作台选好模型后再发送。 / Example for step 4. Replace the placeholder and configure a provider first.

~~~json
{
  "project_id": "PROJECT_ID",
  "instruction": "保留路线、路宽和总爬升，先检查弯心折角，给出参数修改建议。",
  "files": []
}
~~~

可提供同一工程的 `job_id` 让模型看到构建摘要。操作支持 `write_file`、`save_draft`、`build`、`scatter`，以当前 Skill 的字段和白名单为准。文件写入限工作区 `work/` 下允许的单级文本文件。方案最多 8 项，保存、构建或重铺放最后。确认请求形如 `{"id":"PLAN_ID"}`。方案 15 分钟内有效且只能用一次。项目、文件或连接已变化时重新拟案。

A job ID from the same project supplies a build summary. A plan can have up to eight actions. Review file contents, parameter differences and the final save, build or scatter step. Plans expire after 15 minutes and are single-use. Re-plan after edits or connection changes. File writes are limited to allowed text files directly under the project's work area.

模型可收到请求、工程名、含坐标的配方、构建摘要、近期对话和已选附件摘录。每个附件最多取前 8192 字节。分享反馈时移除密钥和私密轨迹。
The provider can receive the request, project name, recipe including coordinates, build summary, recent messages and up to the first 8192 bytes per selected attachment. Redact secrets and private routes from reports.

## Standalone CLI in English

From a configured environment, try the bundled route without a live map service. The example creates the synthetic HGT file used below.

~~~powershell
python examples/offline_demo.py
python -m trackbench.backend plan --help
python -m trackbench.backend route --start "Quarry Gate" --end "Hill View" --return --osm examples/offline-road.osm --dem demo-build/inputs/N40E010.hgt --id tw_demo --name "Hill Run" --output out/demo
python -m trackbench.backend convert out/demo/tw_demo.twproj --id tw_copy --output out/copy
~~~

Use `search` to geocode, `plan` to preview GeoJSON, `route` for a point-to-point build, `area` for free roam and `terrain` for a bare landscape. Use `import-route` for an existing route and `convert` for external editing. See [CLI flags](../trackbench/backend/cli.py) and the standalone service examples below. The standalone server exposes `GET /health` and three JSON POST endpoints for search, route planning and building.

## Windows 快速试跑

需要 Python 3.12 或更新版本。双击 `run-core.cmd`，首次安装开源几何依赖，随后用自带的合成 OSM 和 HGT 样例生成 `demo-build`。样例包含一条单行去程和另一条返程。生成后可以查看 `.twproj`、AC 赛道 ZIP、OBJ、FBX 与来源记录。

也可以在 PowerShell 运行下列命令。首次安装依赖需要网络。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-core.txt
$py = '.\.venv\Scripts\python.exe'
& $py -m trackbench.backend --help
& $py -m unittest discover -s tests -v
~~~

## 地名、路线与框选

~~~powershell
$box = '22.5605,114.1708,22.5745,114.1932'
.\run-core.cmd search '莲馨家园总站' --bounds $box
.\run-core.cmd search 'Panshan Road' --bounds $box
.\run-core.cmd plan --start '莲馨家园总站' --end '22.5650853,114.1709102' --bounds $box --return
.\run-core.cmd route --start '莲馨家园总站' --end '22.5650853,114.1709102' --bounds $box --return --id tw_wutong --output out\wutong
.\run-core.cmd area --bounds '22.568,114.188,22.5735,114.192' --all-ways --id tw_network --output out\network
.\run-core.cmd terrain --bounds '22.568,114.188,22.5735,114.192' --id tw_terrain --output out\terrain
~~~

- 地点可用名称或 `纬度,经度`。同名结果先用 `search` 查点，再传坐标，或用 `--start-match` 和 `--end-match` 选序号。返回的 GeoJSON 同时记录实际吸附道路和地点的偏移量。
- `route` 按机动车路网查去程。加 `--return` 时独立计算返程，AC 安装包提供 **A → B** 和 **B → A** 两个练习布局，共用道路与地形。路线按距离选择，遵守已有单行标注与简单经一个节点的转向限制。时段规则、经多段道路的转向限制和实时交通暂未纳入。
- `area` 裁切矩形内的道路。命令行默认生成机动车道路，`--all-ways` 也包括 OSM 标注的步道、骑行道和小径。地面层合并交叉口并与地形共边，桥梁和隧道按 OSM 层级近似调整。道路模式可加 `--guardrails`，道路和纯地形都可加 `--vegetation`。
- `terrain` 只读高程，不查路网。纯地形可导出工程、OBJ 和 FBX。道路模式支持 `--roads-only`，路面高程仍从 DEM 读取。使用 `--terrain-step`、`--road-step`、`--road-width` 和 `--side-blend` 调整网格。A/B 模式还可调纵断面平滑距离和限坡。
- `--osm local.osm --dem N22E114.hgt` 使用本地数据，也支持带几何或节点引用的 Overpass JSON。可重复传入 HGT。在线 DEM 缓存有瓦片 SHA-256。缺测会提示需要补齐的数据坐标。

在线模式通过 Overpass 读取道路，通过 Mapzen Terrain Tiles 读取区域高程。高程覆盖地形表面，桥面与路面的实际高程需要额外测量。当前工作台可选「跟随山势」「让坡更缓」或「全程平地」。配方中的 max_grade=0.08 表示 8% 纵坡。 [Overpass](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html) · [DEM 来源和署名](https://github.com/tilezen/joerd/blob/master/docs/data-sources.md)

### 路宽和标线

默认采用 OSM 登记的行车道宽度，其次采用完整的逐车道标宽合计。对缺少宽度标记的路段，程序沿同一路幅和连通节点查找标宽。两端都有合适的标宽时，按沿路距离插值。只有一端有标宽时最多延用 120 米。道路等级、行车方向、已知车道数或桥隧层级发生变化会中止推算。地图直接提供的估宽会保留。以上资料均缺失时，才根据车道数、道路等级、城区环境和单向性自动补偿。工程记录每段路用到的依据及相邻参照的 OSM 道路编号。 [OSM 道路宽度](https://wiki.openstreetmap.org/wiki/Key:width) · [OSM 车道数](https://wiki.openstreetmap.org/wiki/Key:lanes)

补偿按路段自动计算。以缺少标宽的典型路段为例，城市双向四车道次干道生成 15 米，城市双向六车道主干道 22 米，乡村普通双车道 7 米。分开绘制的单向车行道按本幅计算，道路宽度不含人行道。以上是模拟驾驶预设，现场标宽优先。硬核模式可调整估宽倍率和最小通行宽度。留空使用自动规则，明确指定总宽可以统一路幅。

城市预设参考深圳 SJG 69-2024 表 3.0.7 中不同设计速度和车型对应的单车道最小宽度。建德路公开设计的四车道机动车部分为 15 米，深圳规划说明也给出了双车道支路车行道为 7 米的断面。道路红线还包括人行道等设施。缺少实测时生成器采用的车道数和边缘余量都属于估值。 [深圳《城市道路设计标准》](https://zjj.sz.gov.cn/attachment/1/1470/1470344/11405027.pdf#page=10) · [建德路横断面设计](https://qh.sz.gov.cn/attachment/1/1645/1645487/12482090.pdf) · [深圳市规划说明](https://pnr.sz.gov.cn/attachment/1/1133/1133902/9950746.pdf)

使用在线导航时，构建器会用 OSRM 返回的连续两个 OSM 节点编号及坐标核对原始道路，再读该路幅的车道和宽度。缺少车道数时，可以沿同名或同编号、同层且行向一致的道路查找相邻的明确记录。遇到分叉、相互矛盾的记录或桥隧边界会转用路型估值。高速公路根据车道用途、道路等级和可用速度信息选择宽度。工程会记录哪些数值来自同路参照。沿路查询会缓存。 [交通运输部《公路工程技术标准》](https://xxgk.mot.gov.cn/2020/jigou/glj/202006/P020230628577830212881.pdf)

默认在本机已配置的 AC 赛道中寻找可用的路面与树木。硬核模式可以指定素材赛道，工程记录实际选用的材质与模型。选择「内置可分发素材」可在没有游戏素材的电脑上使用随程序提供的摄影纹理。所选本机赛道素材沿用其原有授权。

自动标线会随路面生成并写入赛道模型。缺乏现场标线资料时会按道路类型和可用的车道信息推定，实际路口的交通组织仍需现场核实。生成结果可查每段路的宽度来源、基础宽度和补偿系数。选择关闭标线，可以单独导出无标线的路面。内置的细粒沥青、粗粒沥青、修补沥青、混凝土和碎石路各有独立的摄影色图、法线与位移图。草地、树皮和枝叶也提供可随程序离线使用的摄影素材。[素材清单](../trackbench/studio/data/SCENERY-CREDITS.md)

范围内的名称优先从 OSM 数据查找。可显式配置自建或获准使用的 Nominatim 兼容服务，例如 `--geocoder http://127.0.0.1:8080/search`。每次由用户提交搜索，重复查询优先读缓存。公共 Nominatim 对整体流量、署名和预填建议均有使用要求。 [Nominatim 使用规则](https://operations.osmfoundation.org/policies/nominatim/)

## 打包与二次转换

- AC ZIP 内为 `content/tracks/<ID>`，可在游戏目录解压后用单车 Practice 验证。原生 KN5 由程序直接写出。
- `.twproj` 是带清单及 SHA-256 的独立工程，保存全量网格、路线、来源和双向布局。下次转换可以完全离线。OBJ 和 FBX 坐标均以米计。
- 编辑原 FBX 时保留对象名称、材质分类、尺寸和坐标原点。使用本机 Blender 导入修改后的 FBX，附带原工程保留路线、来源和出生点。任意第三方 FBX 与改变赛道中心线的重建属于另一个工作流。

~~~powershell
.\run-core.cmd convert out\wutong\tw_wutong.twproj --id tw_wutong --output out\rebuild
.\run-core.cmd convert edited.fbx --template out\wutong\tw_wutong.twproj --blender 'C:\Program Files\Blender Foundation\Blender 4.5\blender.exe' --id tw_wutong_edit --output out\edited
.\run-core.cmd import-route own-route.gpx --output out\gpx
~~~

## 本机地图接口

~~~powershell
.\run-core.cmd serve --output out\jobs
~~~

服务监听 `http://127.0.0.1:8765`。`GET /health` 查看版本。以下接口接收 UTF-8 JSON。

| 接口 | 请求示例 | 返回 |
| --- | --- | --- |
| `POST /api/search` | `{"query":"莲馨家园总站","bounds":[22.5605,114.1708,22.5745,114.1932]}` | 地名候选和坐标 |
| `POST /api/route` | `{"start":[22.5682958,114.1773556],"end":[22.5650853,114.1709102],"roundtrip":true}` | 路线 GeoJSON、场景范围和里程 |
| `POST /api/build` | `{"mode":"area","bounds":[22.568,114.188,22.5735,114.192],"road_scope":"all","formats":["project","ac"]}` | 工程统计、署名与生成文件路径 |

`mode` 还可为 `route`、`roundtrip` 或 `terrain`。地图坐标顺序为纬度、经度，矩形为南、西、北、东。GeoJSON 坐标按规范使用经度、纬度。请求可传 `settings` 对象指定网格参数。数据服务地址和本地输入路径由启动参数指定，构建产物写入指定目录下的独立任务文件夹。

## 完整源码与许可

原创应用代码及原创样例采用 **PolyForm Noncommercial 1.0.0**。这是一种限制商业用途的源码可用许可。分发时保留 `LICENSE` 和 `NOTICE`。依赖及输入数据沿用各自的许可。 [PolyForm 许可全文](https://polyformproject.org/licenses/noncommercial/1.0.0) · [OSI 开源定义](https://opensource.org/osd)

OSM 数据按 ODbL 授权。导出附 OSM 和 DEM 来源记录，地图数据的授权沿用各自提供方的条件。 [OpenStreetMap 许可与署名](https://www.openstreetmap.org/copyright)
