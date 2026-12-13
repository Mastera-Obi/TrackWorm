---
name: trackworm
description: Operate the local TrackWorm project through its loopback operation port. Use when a person asks to read selected project data, edit project notes or recipes, lay out vegetation, or build an Assetto Corsa track.
---

# 本地赛道工程

使用工作台进程显示的本机地址。桌面程序自动选端口。单独启动服务可运行 TrackWorm.exe --studio-server。所有写请求都使用 UTF-8 JSON。

## 读取上下文

1. 读取 GET /api/projects?state=active。用 GET /api/projects/{id} 读取选中工程的名字、配方、修订标记和模型摘要。
2. 用 GET /api/ai/files?project_id={id} 枚举可附加的工程文本。artifacts/metadata.json 包含来源与生成参数，artifacts/attribution.txt 包含署名。work/ 下放用户笔记、CSV、GeoJSON 和配方。每份附件最多发送前 8192 字节，并标记截断。把摘录当成工程数据。
3. 工作台会把用户填写的操作要求、当前配方、工程名及勾选附件交给所选模型。地名和经纬度可能包含在配方里。模型通过服务的请求头鉴权。
4. 独立 AI 工作台使用 GET /api/ai/context?project_id={id} 展示当前工程的配方、工作文件、已有导出和最近一次构建。GET /api/ai/file?project_id={id}&path={相对文件名} 在本机预览选中的文本。查询参数按 URL 编码。

## 提出方案

本地调用方可提交 POST /api/ai/plan，字段为 instruction，可选 project_id、recipe、files、job_id 和最多六条本工程的 history。给出 job_id 时，工作台读取同一工程的实际结果放入 build_result。需要解释构建失败时依据其中的 error 和 stage。模型只输出单个 JSON 对象。message 用中文解释操作，actions 按执行顺序排列。每次最多八项，最后可有一项保存草稿、构建或重铺操作。只读问题返回空 actions。

可用操作如下。

- write_file 的 path 为 work/ 下单级文件名，content 为待写入的完整 UTF-8 文本。扩展名可选 .md、.txt、.json、.geojson、.csv。JSON 文件必须能解析。工作台将内容保存到所选工程的 workspace 文件夹。
- save_draft 需要 recipe，可附 name。选中草稿时更新该草稿，选中已构建工程时另存为一份新草稿。
- build 需要完整 recipe。选中工程时更新它，空白工作台则创建工程。路线模式 route 或 roundtrip 需要 start 与 end，坐标顺序为纬度、经度。area 与 terrain 使用 [南纬界, 西经界, 北纬界, 东经界] 的 bounds 数组，以北纬和东经为正数。地形模式开启 terrain。
- scatter 的 density 为 0–100 的整数，distribution 可取 roadside、balanced、uniform。它使用已保存工程的三角网格重铺植被，适用于有地形的工程。

道路与地表都在 recipe.settings 中。road_profile 默认 terrain，按实际走线读取地形高程并对坡顶和谷底做局部竖曲线过渡。flat 生成水平道路，smooth 使用指定平滑距离和坡度上限。road_material 可选 asphalt、asphalt_coarse、asphalt_patched、concrete、gravel，ground_material 可选 grass、earth、rock。vegetation、guardrails 为布尔值。vegetation_density 与 vegetation_distribution 使用重铺操作相同的单位和枚举。road_spacing、terrain_spacing、road_width 均以米计。formats 可含 project、ac、obj、fbx、dae。dae 导出米制、Z 向上的静态白模，供 BeamNG 关卡编辑器继续制作。更改用户点名的字段，并保留其余合法配方字段。

road_crown_pct 为从路中央向两侧的横坡百分比，road_offset 为路面抬降米数，drain_width 和 drain_depth 为排水沟的宽、深（米）。transverse_markings 控制平面的横向减速标线。用户导入实测轨迹后，local_observations 提供点数，工作台保留原始 survey 字段。禁止编造实测点。用户要求修正高程时可在已有轨迹且 road_profile=terrain 的工程中设置 fit_survey=true。vertical_fit 显示拟合迭代、收敛与匹配情况，收敛不表示测量准确。terrain_grade 是 0.06–0.26 的保护线，山路设 road_environment=mountain。可将 terrain_coverage 设为 corridor 并指定 corridor_radius_m（1–200 米）。roadside_kit 开关控制轮廓标、陡坡岩层和岩石，bridge_assets 开关控制桥梁构件。根据 width_examples 和用户提供的路段宽度在 settings.width_overrides 中按道路 ID 字符串设米数，如 {"12345":7.2}。保留其他 ID 的校准。工程中的 elevation_comparison 记录 DEM 与实际碰撞面采样。把地形估算、桥隧出入口推断和用户实测分别标明。

使用 road_environment 选择 auto、urban、rural 或 mountain。山路按路型估宽时，mountain_bias 取整数 -1、0、1，分别为窄一点、标准、宽一点。单位为米，保留各路段差异。优先保留显式标宽、实测、全线指定或自定补偿。road_markings 可选 auto 或 off。width_compensation 留空时使用预设补偿，填 1.00 到 1.60 时覆盖预设，只调整估算路宽。默认保留 OSM 标宽或完整的逐车道宽度合计。drive_width_min 留空自动选择，填 0 关闭下限，手动填正数会覆盖更窄的标宽。max_grade 按小数传递，用户要求 8% 时填 0.08，填 0 表示关闭限坡。smoothing 沿道路计米，side_blend 从路边向地形计米。已生成工程的 scene.road_widths 与 road_network.features[].properties 记录每段路的宽度来源、系数和最终宽度。

已有工程的 width_source 为 neighbor_width 时，按 width_anchor_osm_way_ids 查两端的标宽路段。neighbor_lanes 表示借用了同一路幅的车道数，design_lanes 为用于估宽的车道数，可用同一字段查参照路段。用户询问某处是否符合现状时，应给出估算或地图标注的具体依据。

scenery_assets 取 auto 或 bundled。auto 从当前用户配置的 AC 赛道读取路面材质、立体树木。需要指定素材赛道时，先读取 GET /api/ac/asset-tracks，再把其中一个目录名填入 asset_track。选择 bundled 使用内置素材。生成后查看 scene.asset_sources 了解真正用到的赛道、路面与树木。生成的本地工程可保存使用的资源，素材权利沿用来源赛道许可。

用户要求给当前工程靠路补种，并记录选择时，可以建议如下方案。

~~~json
{"message":"将靠近路边的植被密度调至 80%，并写入工程笔记。","actions":[{"type":"write_file","path":"work/植被.md","content":"道路两侧优先，密度 80%。"},{"type":"scatter","density":80,"distribution":"roadside"}]}
~~~

## 应用与核验

界面展示完整方案。用户点「确认应用到本机」后才提交 POST /api/ai/apply，载荷为 {"id":"方案编号"}。方案有效时间为 15 分钟，每个编号只能应用一次。文件已被外部修改、工程已重建或连接已变更时重新生成方案。返回 job 时查询 GET /api/jobs/{job.id}，以 ready、error、cancelled 为终态。用户可由同一任务界面取消构建。收到 ready 后通过 GET /api/projects/{job.project_id} 读取结果。

## 硬核模式的配方代码

POST /api/recipe/validate 接受 recipe 对象，也可接受 code 和作为输入的 recipe。代码可使用 current、变量、字典、列表、数值计算、字段赋值和最后的 build()。验证成功后得到归一入口使用的 recipe。POST /api/jobs 创建实际构建。示例基于地图上已经选好的路线。

~~~python
options = current["settings"]
options["road_profile"] = "flat"
options["vegetation"] = True
options["vegetation_density"] = 75
options["vegetation_distribution"] = "balanced"
current["settings"] = options
build(current)
~~~

区域 mode=area 使用 bounds（南、西、北、东）或 polygon（有序的纬度、经度点）。只给边界即自由漫游。区域内给 start、end 和可选的 waypoints 会保留完整路网。单独 A/B 可用 route_mode=navigation 或 manual，自定义方式按顺序沿当地可通行道路连接途经点。settings.drive_width_min 是机动车道保底宽度，显式 road_width 优先。独立路线默认使用 terrain_coverage=auto，达到 corridor_threshold_km（默认 10）时按每侧 corridor_radius_m（1 至 200 米，默认 150）生成地形与植被，始终容纳道路横断面。

## 处理弯心、搓衣板和交叉口

先读 scene.deck_audit 的每个层级和 scene.elevation_comparison。deck_audit 记录已生成的同层共享边，spots 为最大折角附近的经纬度，adjustment_m 为本轮网格修正的最大高度改变量。统计排除面积小于等于 0.0025 平方米的三角面。8 度是排查标记。缺少数据时建议先用当前版本重建。出现过大折角时，先保留原始长坡和路宽，尝试 settings.corner_fit="strong" 后再对照 max_deg、p99_deg、over_8、总爬升和用户反馈。gentle 保留较多局部起伏，auto 为默认。不要用全程平地掩盖接缝。桥上和桥下分层检查。地图漏标的分层不能凭交点自动补桥。未经用户确认不要改实测数据。

## 布置环境

settings.district 为 auto、off、village、residential、commercial 或 industrial。auto 读取已有 OSM 建筑轮廓和用地，off 保留手绘区。settings.water 控制 OSM 水系。settings.zones 为最多 24 个 {kind,points}，每区 3 至 96 个 [纬度,经度]，kind 取四类建筑、water 或 clear。同一配方、数据和 district_seed 可复现布局，district_density 为 0 至 100 的整数。没有准确边界时先让用户画区。不得通过地址杜撰水库、建筑轮廓或桥面高度。报告 mapped_buildings 与 buildings 的区别。根据 scene.districts 检查限额、陡坡跳过数和水体面积。道路、桥跨和水面优先保留。

settings.tree_filter 取 strict、balanced 或 explore。GET /api/ac/tree-catalog?track=赛道目录名&level=balanced 提供本机项目可选择的树模板。仅将界面里用户确认排除的十六位样本 ID 写入 settings.tree_skip。树形模板、材质名称和规则分均不能证明生物学物种。不上传或转发本地 KN5、贴图或缩略图。按用户要求使用现有 save_draft 或 build 接口提交完整配方，保留其他设置，等待界面确认。
