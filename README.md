# TrackWorm 0.8.0-beta.2

在地图上搜索地点、点选 A/B 或框选一片区域，一键生成 Assetto Corsa 赛道、可编辑的道路和山体。可选择是否生成植被、路侧护栏、步道和地形。

本版修复了高密度赛道进入游戏后车辆穿过路面的问题。旧赛道如有同样症状，可在「导入文件」中打开原来的 `.twproj`，重新导出并安装到 AC。原工程中保存的道路和高程可以直接复用。

## Windows 程序与安装

- **在另一台电脑安装。** 在 Windows 10 / 11 x64 双击文件名以 `-Setup.exe` 结尾的安装包，安装到当前用户，从开始菜单打开或卸载。它会识别已有的 WebView2、Microsoft Edge 或 Google Chrome。如果三者都缺少，就自动运行随包的微软联网安装引导程序下载 WebView2。
- **离线安装。** 有上述任意一种窗口组件即可直接安装。全新离线电脑可在另一台机器下载 **Evergreen Standalone Installer → x64**，把 `MicrosoftEdgeWebView2RuntimeInstallerX64.exe` 与 TrackWorm 安装包放在同一文件夹。Setup 会校验微软安装包并优先使用它；安装失败时可修复网络或手动安装运行时，然后在原窗口重试。[微软 WebView2 下载页](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section)
- **直接运行。** 便携版 EXE 使用电脑已有的 WebView2、Edge 或 Chrome。两个版本都内置 Python、几何和图像处理库、地图前端和梧桐山离线样区。首次进入可选「简明模式」或「硬核模式」，外观可随时切换。
- **建模和开车。** 建模和导出 KN5 / AC 安装包可直接运行。实际驾驶和读取游戏本地赛道素材需要 Assetto Corsa；「在 CM 打开练习」还需要 Content Manager。再次导入外部修改的 FBX 时才需要自备 Blender。在线地图和高程取数需要网络，本地样区可离线构建。
- `--core --help` 查看地图后端命令，`--classic` 打开旧版离线路线编辑器，`--licenses` 查看许可。

新安装的默认工程库在「文档/TrackWorm/Projects」。曾使用 TrackWorkbench 的电脑会继续在已有工程库和缓存的位置读写，原有归档、AI 设置、AC 目录和已安装赛道仍可使用。若两个名称的目录均已有数据，默认选择 TrackWorm。可用环境变量 `TRACKWORM_OUTPUT` 指定工程库、`TRACKWORM_STUDIO_DATA` 指定设置与缓存、`TRACKWORM_AC_ROOT` 指定游戏。旧版的环境变量仍可识别。

重建可执行程序使用 Python 3.12 x64、Windows .NET Framework 编译器与固定版本的 WebView2 SDK。安装 `requirements-build.txt` 后执行 `scripts/build-windows.ps1 -Python .\.venv\Scripts\python.exe`。脚本自动下载并校验窗口 SDK。追加 `-InstallerCompiler <ISCC.exe 路径>` 可用 Inno Setup 6.7.0 同时构建安装程序，并校验随包微软引导程序的 SHA-256 和发行者签名。`scripts/package-source.py` 可重建完整源码 ZIP，分发包已含 GEOS 和 Leaflet 上游源码。

## 从地图直接生成

1. **选路线。** 在地图上依次点击起点和终点，也可在左侧输入地名或 WGS 84 纬度、经度。点选候选后可拖动 A/B 标记微调。选择「独立计算返程」可生成双布局。
2. **选择玩法。** A/B 导航生成一条行驶路线，可另算返程。A/B 自定义按你放置的途经点沿本地 OSM 路网连接。区域路网默认自由漫游，点击地图逐点绘制自定义多边形，也可拖矩形。移动顶点可调整边界。在选区内再设 A/B 和途经点后，规划走线与其他可通行支路一起保留。
3. **选材质与精度。** 新工程默认沿道路中心线读取地形高程。坡顶、坡底有局部竖曲线过渡，也可主动选择水平道路或平顺限坡。路宽优先使用地图标注，缺失时参考相邻道路、车道数、道路等级和城乡类型估算。普通、粗粒和修补沥青、混凝土、碎石都支持材质预览。道路、标线和实体护栏共用弯道走向。精度滑块提供快速到超精细四档。
4. **生成与导出。** 点击「生成赛道」或「生成地形」。构建视图按实际任务显示路线、选区、高程和模型的生成进度，可以取消或返回地图。默认保存工程和可驾驶赛道的 AC 安装包，OBJ 和 FBX 可按需勾选。结果页可旋转缩放 3D 模型、查看道路纵剖面并下载文件。默认输出位于「文档」下的 `TrackWorm/Projects`。
5. **继续编辑。** 在本地植被编辑器拖动密度滑块即可整片重铺，也可点选植被、近看、删除或撤销。保存更新当前工程，勾选「另存」可建立副本。工程库支持搜索、归档、移入回收站、恢复与永久删除。旧版连续植被修订可在历史版本中展开。
6. **进入游戏。** 确认模型后点击「安装到 AC」，安装完成即可在 Content Manager 打开当前赛道练习。没有 CM 时可通过 Steam 打开游戏。游戏设置提供 Steam 游戏库识别、所有已挂载本机磁盘检索与手动选目录。再次安装时校验已安装的生成文件，保留用户自有赛道和修改。

山路建好后，可在结果页的纵剖面逐点查看里程、输入 DEM、实际路面及分段坡度。有带海拔的 GPX 或 CSV 时，在构建前载入，即可叠加沿线观测点。高程取自地形栅格，桥隧按出入口和道路层级估算。硬核模式的道路剖面可调路拱、路面抬降、排水沟宽深及边坡衔接，并可在地图放置起点、维修区和关注点。已导出的工程保存原模型，需要在地图中重建、重新安装到 AC 才会应用新线形。

## 硬核工具和 AI

打开「硬核工具」可以编辑 JSON 配方，或用代码调整当前地图参数、验证并提交真实构建。代码支持变量、运算、列表、字典、字段赋值和最终的 build()。Skill 中附有能直接使用的示例。

硬核模式的「AI 工作台」单独打开。选中工程，在「连接设置」选服务并填写自己的 API Key，然后点「保存并测试」。预设包含国内的 DeepSeek、通义千问、智谱，以及 OpenAI、Claude 和 Gemini。可切换本机 Ollama 或自定义兼容接口，在高级设置改地址、换模型或读取所选服务的模型列表。通义千问可填写百炼工作空间专属地址。默认本次打开期间使用密钥，勾选加密保存后可在当前 Windows 账户继续使用。各服务保留各自的设置。费用随服务商账户而定。[DeepSeek](https://api-docs.deepseek.com/) · [通义千问](https://www.alibabacloud.com/help/zh/model-studio/compatibility-of-openai-with-dashscope) · [智谱](https://docs.bigmodel.cn/cn/guide/start/quick-start) · [OpenAI](https://developers.openai.com/api/docs/models/gpt-5-mini) · [Claude](https://platform.claude.com/docs/en/api/messages/create) · [Gemini](https://ai.google.dev/gemini-api/docs/openai)

模型收到当前配方、操作要求、本工程最近六条对话、手动勾选的文件摘录，以及本机返回的构建摘要。点文件名可在本机预览。请求修改后，工作台列出文件和参数的前后值；点「确认应用到本机」后执行，可在对话下方跟踪进度、取消构建、打开结果，再询问具体报错。Windows 工作文件位于「文档/TrackWorm/Projects/工程编号/workspace」。使用 `--studio-server` 可查看本次服务地址。源码和程序均包含[操作 Skill](trackbench/studio/data/skills/trackworm/SKILL.md) 和[系统提示词](trackbench/studio/data/skills/trackworm/system-prompt.md)。

深圳梧桐山随包内置 232 条 OSM 道路、同区高程格网和地形晕渲，可断网试跑。平移到其他地区会按视口请求在线底图。地名搜索先查本地数据，再调用 Photon。在线点到点驾驶路线可用 FOSSGIS 的 OSRM 汽车路由，支持独立返程，记录实际服务、吸附偏移和几何出处。框选路网读取带节点引用的 Overpass 数据；服务遇到超时或 502 会尝试覆盖该地区的独立服务器。之前成功读取的路网范围可服务其内的小选框。Mapzen Terrain Tiles 提供高程。新的联网区域需要相应服务可用，较大范围可导入本地 OSM 和高程。地图提供地形晕渲和 OSM 标准底图。

打开「导入文件」可导入自己的 GPX、KML、GeoJSON、CSV、旧工程或 `.twproj`。局部 OSM 和 HGT 可用于本次地图会话。独立高程文件名保留标准经纬度名称，例如 `N22E114.hgt`。服务高级设置支持通过 `TRACKWORM_TILE_URL`、`TRACKWORM_PHOTON`、`TRACKWORM_OVERPASS` 指定兼容服务；前两项填 `off` 可分别关闭外部底图和地点查询。对交互界面开发可用 `python launch.py --studio-server` 并打开终端显示的本机网址。

在线汽车路由可以通过 `TRACKWORM_OSRM` 指向自己的 OSRM 服务，填 `off` 可改走 OSM 路网。公共驾驶路由返回中心线，路面的宽度和缺失的桥隧标签需要建模估算。默认 Mapzen 高程在插值前检查狭窄的异常负高程深坑，周围像素从至少两个方向支持插补时才局部修复。工程的高程来源记录保存处理方式、修复像素数和原始瓦片校验值。

导入的临时副本随会话回收，原文件和「文档」中的生成工程由用户管理。可以在队列中自由切换任务。取消会停止所选工作进程并回收本次临时输出，队列可继续执行。

## 路线覆盖与 CM 封面

独立路线的地形覆盖默认为自动。实际最长单程达到 10 公里时，沿各行驶路线每侧 150 米生成地形与植被。可把带宽调到每侧 1–200 米，也可更改长度阈值或手动选全地形。过窄的设置自动扩到足以容纳实际道路、路肩和排水沟。独立计算的返程与去程取覆盖并集。较短路线保留路线范围内的完整地形。区域漫游始终保留所选边界与路网。植被密度从 0 到 100%，布局可选靠近道路、近远均衡或均匀分散。

选区或路线确定时，工作台记录当前已加载且覆盖该范围的地图画面和地理边界。封面以这张图为底，仅高亮真正生成的道路。没有可用画面时，会用工程保存的当地 OSM 路网与实测地形绘图。每个可驾驶安装包均含带坐标标定和深色描边的游戏小地图、CM 轮廓和地形俯视封面。自由漫游按完整道路网制图，封面列出路网总长。区域指定走线会另外标明 A 和 B。单独 A/B 只展示该行驶路线。旧工程可在新版查看自动生成的封面和小地图；从原选区重新构建即可更新其实际道路、地形和碰撞网格，再安装到 AC。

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

在线模式通过 Overpass 读取道路，通过 Mapzen Terrain Tiles 读取区域高程。高程覆盖地形表面，桥面与路面的实际高程需要额外测量。工作台的「水平」保持普通地面道路平坦，「平顺纵坡」可以控制坡度上限、沿路的平滑距离和路侧过渡距离。工作台显示的 8% 对应配方中的 `max_grade=0.08`，填 0 会关闭限坡。 [Overpass](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html) · [DEM 来源和署名](https://github.com/tilezen/joerd/blob/master/docs/data-sources.md)

### 路宽和标线

默认采用 OSM 登记的行车道宽度，其次采用完整的逐车道标宽合计。对缺少宽度标记的路段，程序沿同一路幅和连通节点查找标宽。两端都有合适的标宽时，按沿路距离插值。只有一端有标宽时最多延用 120 米。道路等级、行车方向、已知车道数或桥隧层级发生变化会中止推算。地图直接提供的估宽会保留。以上资料均缺失时，才根据车道数、道路等级、城区环境和单向性自动补偿。工程记录每段路用到的依据及相邻参照的 OSM 道路编号。 [OSM 道路宽度](https://wiki.openstreetmap.org/wiki/Key:width) · [OSM 车道数](https://wiki.openstreetmap.org/wiki/Key:lanes)

补偿按路段自动计算。以缺少标宽的典型路段为例，城市双向四车道次干道生成 15 米，城市双向六车道主干道 22 米，乡村普通双车道 7 米。分开绘制的单向车行道按本幅计算，道路宽度不含人行道。以上是模拟驾驶预设，现场标宽优先。硬核模式可调整估宽倍率和最小通行宽度。留空使用自动规则，明确指定总宽可以统一路幅。

城市预设参考深圳 SJG 69-2024 表 3.0.7 中不同设计速度和车型对应的单车道最小宽度。建德路公开设计的四车道机动车部分为 15 米，深圳规划说明也给出了双车道支路车行道为 7 米的断面。道路红线还包括人行道等设施。缺少实测时生成器采用的车道数和边缘余量都属于估值。 [深圳《城市道路设计标准》](https://zjj.sz.gov.cn/attachment/1/1470/1470344/11405027.pdf#page=10) · [建德路横断面设计](https://qh.sz.gov.cn/attachment/1/1645/1645487/12482090.pdf) · [深圳市规划说明](https://pnr.sz.gov.cn/attachment/1/1133/1133902/9950746.pdf)

使用在线导航时，构建器会用 OSRM 返回的连续两个 OSM 节点编号及坐标核对原始道路，再读该路幅的车道和宽度。缺少车道数时，可以沿同名或同编号、同层且行向一致的道路查找相邻的明确记录。遇到分叉、相互矛盾的记录或桥隧边界会转用路型估值。高速公路根据车道用途、道路等级和可用速度信息选择宽度。工程会记录哪些数值来自同路参照。沿路查询会缓存。 [交通运输部《公路工程技术标准》](https://xxgk.mot.gov.cn/2020/jigou/glj/202006/P020230628577830212881.pdf)

默认在本机已配置的 AC 赛道中寻找可用的路面与树木。硬核模式可以指定素材赛道，工程记录实际选用的材质与模型。选择「内置可分发素材」可在没有游戏素材的电脑上使用随程序提供的摄影纹理。所选本机赛道素材沿用其原有授权。

自动标线会随路面生成并写入赛道模型。缺乏现场标线资料时会按道路类型和可用的车道信息推定，实际路口的交通组织仍需现场核实。生成结果可查每段路的宽度来源、基础宽度和补偿系数。选择关闭标线，可以单独导出无标线的路面。内置的细粒沥青、粗粒沥青、修补沥青、混凝土和碎石路各有独立的摄影色图、法线与位移图。草地、树皮和枝叶也提供可随程序离线使用的摄影素材。[素材清单](trackbench/studio/data/SCENERY-CREDITS.md)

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
