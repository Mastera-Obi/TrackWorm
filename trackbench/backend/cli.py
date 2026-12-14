"""Command-line access to the OSM and DEM backend."""

import argparse
import json
from pathlib import Path
import sys

from .. import VERSION
from ..geometry import Settings
from ..materials import GROUND_MATERIALS, ROAD_MATERIALS
from ..project import Project
from ..route import load_route
from .api import make_service
from .pipeline import MapBackend, convert, default_cache
from .products import FORMATS, SUPPORTED_FORMATS, export_products
from .scene import SceneSettings


def parser():
    root = argparse.ArgumentParser(description="TrackWorm 地图后端")
    root.add_argument("--version", action="version", version=VERSION)
    sub = root.add_subparsers(dest="command", required=True)

    def sources(command, elevation=False):
        command.add_argument("--osm", type=Path, help="本地 OSM XML 或 Overpass JSON")
        command.add_argument("--overpass", help="可选 Overpass 端点")
        command.add_argument("--geocoder", help="可选 Nominatim 兼容搜索端点")
        command.add_argument("--cache", type=Path, default=default_cache(), help="地图与高程缓存目录")
        if elevation:
            command.add_argument("--ac-root", type=Path, help="本机 Assetto Corsa 安装目录，用于读取已有赛道素材")
            command.add_argument("--dem", type=Path, action="append", default=[], help="本地 HGT，可重复")
            command.add_argument("--terrain-endpoint", help="可选 Terrarium 地址模板")
            command.add_argument("--dem-tiles", type=int, default=24, help="一次读取的瓦片预算")
            command.add_argument("--dem-zoom", type=int, default=15, help="在线高程最高缩放级别")

    def export_options(command, has_name=True):
        command.add_argument("--output", type=Path, required=True, help="输出目录")
        command.add_argument("--id", dest="track_id", help="赛道目录名，使用小写英文字母、数字、连字符和下划线")
        command.add_argument("--formats", nargs="+", choices=SUPPORTED_FORMATS, default=FORMATS)
        if has_name:
            command.add_argument("--name", default="OSM Road Scene")

    def scene_options(command, roads=True):
        command.add_argument("--scenery-assets", choices=("auto", "bundled"), default="auto", help="素材来源")
        command.add_argument("--asset-track", default="", help="指定已安装的素材赛道目录名，留空自动挑选")
        command.add_argument("--terrain-step", type=float, default=24, help="地形目标采样间距（米）")
        command.add_argument("--vegetation", action="store_true", help="按地形与道路净空布置树木")
        command.add_argument("--vegetation-density", type=int, default=65, help="植被密度（0–100）")
        command.add_argument("--vegetation-distribution", choices=("balanced","roadside","uniform"), default="balanced")
        command.add_argument("--ground-material", choices=tuple(GROUND_MATERIALS), default="grass", help="地表材质")
        if roads:
            command.add_argument("--road-profile", choices=("terrain","flat","smooth","legacy"), default="terrain",
                                 help="水平道路、平顺纵坡或旧版地形跟随")
            command.add_argument("--road-material", choices=tuple(ROAD_MATERIALS), default="asphalt", help="路面材质")
            command.add_argument("--guardrails", action="store_true", help="在机动车道路两侧生成护栏")
            command.add_argument("--roads-only", action="store_true", help="输出道路，省略地形网格")
            command.add_argument("--road-step", type=float, default=3, help="道路目标采样间距（米）")
            command.add_argument("--road-width", type=float, help="统一道路宽度（米）")
            command.add_argument("--road-environment", choices=("auto","urban","rural","mountain"), default="auto",
                                 help="选择估算路宽的道路预设")
            command.add_argument("--mountain-bias", type=int, choices=(-1,0,1), default=0, help="山路缺少标宽时各段加减一米")
            command.add_argument("--width-compensation", type=float, help="估算路宽的倍率，1–1.6，留空按路型")
            command.add_argument("--road-markings", choices=("auto","off"), default="auto", help="自动生成练习标线或关闭")
            command.add_argument("--drive-width-min", type=float, help="机动车道最小通行宽度（米）。留空自动保留地图标宽，0 关闭下限")
            command.add_argument("--terrain-coverage", choices=("auto","full","corridor"), default="auto")
            command.add_argument("--corridor-threshold-km", type=float, default=10.)
            command.add_argument("--corridor-radius-m", type=float, default=150., help="长路线每侧地形覆盖距离（1–200 米，自动保留完整路面和路肩）")
            command.add_argument("--max-grade", type=float, default=.08, help="A/B 路线限制纵坡，0.08 为 8%%")
            command.add_argument("--smoothing", type=float, default=42, help="A/B 路线平滑距离（米）")
            command.add_argument("--side-blend", type=float, default=32, help="路侧接地混合距离（米）")

    def route_options(command):
        command.add_argument("--start", required=True, help="起点名称或纬度,经度")
        command.add_argument("--end", required=True, help="终点名称或纬度,经度")
        command.add_argument("--start-match", type=int, help="取第几个起点搜索结果（从 1 开始）")
        command.add_argument("--end-match", type=int, help="取第几个终点搜索结果（从 1 开始）")
        command.add_argument("--return", dest="roundtrip", action="store_true", help="独立计算 B 到 A")
        command.add_argument("--scene-padding", type=float, default=100, help="路线两侧地形留边（米）")
        command.add_argument("--network-padding", type=float, default=700, help="未指定矩形时的路网留边（米）")
        command.add_argument("--bounds", help="指定搜索和规划范围，南,西,北,东")
        command.add_argument("--polygon", type=json.loads, help="选区 JSON，如 [[纬度,经度],…]")
        command.add_argument("--route-mode", choices=("navigation","manual"), default="navigation")
        command.add_argument("--via", dest="waypoints", action="append", default=[], help="按途经顺序重复提供纬度,经度")

    search = sub.add_parser("search", help="按地名搜索起终点")
    search.add_argument("query")
    search.add_argument("--bounds", help="限定本地地名搜索矩形，南,西,北,东")
    search.add_argument("--limit", type=int, default=5)
    sources(search)

    route = sub.add_parser("route", help="从 A 到 B，或独立生成去程和返程")
    route_options(route)
    scene_options(route)
    export_options(route)
    sources(route, elevation=True)

    plan = sub.add_parser("plan", help="只查路线并输出地图 GeoJSON")
    route_options(plan)
    sources(plan)

    area = sub.add_parser("area", help="在自选区域生成完整路网和地形")
    area.add_argument("--bounds", help="南,西,北,东")
    area.add_argument("--polygon", type=json.loads, help="选区 JSON，如 [[纬度,经度],…]")
    area.add_argument("--start", help="区域走线的起点名称或纬度,经度")
    area.add_argument("--end", help="区域走线的终点名称或纬度,经度")
    area.add_argument("--via", dest="waypoints", action="append", default=[], help="按序添加途经点")
    area.add_argument("--all-ways", action="store_true", help="包括步道、自行车道和小径等已标注道路")
    scene_options(area)
    export_options(area)
    sources(area, elevation=True)

    terrain = sub.add_parser("terrain", help="仅生成所选区域的地形")
    terrain.add_argument("--bounds", help="南,西,北,东")
    terrain.add_argument("--polygon", type=json.loads, help="选区 JSON，如 [[纬度,经度],…]")
    scene_options(terrain, roads=False)
    export_options(terrain)
    sources(terrain, elevation=True)

    conversion = sub.add_parser("convert", help="从已有 .twproj 或编辑后的 FBX 离线导出")
    conversion.add_argument("project_file", type=Path, help=".twproj 或TrackWorm 导出的 .fbx")
    conversion.add_argument("--template", type=Path, help="FBX 对应的原 .twproj 工程")
    conversion.add_argument("--blender", type=Path, help="本机 Blender 可执行文件，FBX 导入时使用")
    export_options(conversion, has_name=False)

    file_import = sub.add_parser("import-route", help="将现有 GPS 路线导入新版工程")
    file_import.add_argument("file", type=Path, help="GPX、KML、GeoJSON 或 CSV")
    file_import.add_argument("--width", type=float, default=8.0)
    file_import.add_argument("--spacing", type=float, default=3.0)
    file_import.add_argument("--closed", action="store_true")
    file_import.add_argument("--dem", type=Path, action="append", default=[])
    export_options(file_import, has_name=False)

    serve = sub.add_parser("serve", help="启动仅本机可用的地图后端 JSON 接口")
    serve.add_argument("--output", type=Path, required=True)
    serve.add_argument("--port", type=int, default=8765)
    sources(serve, elevation=True)
    return root


def backend(args):
    return MapBackend(args.cache, osm_path=args.osm, local_dem=tuple(getattr(args, "dem", ())),
                      overpass=args.overpass, geocoder=args.geocoder,
                      terrain_endpoint=getattr(args, "terrain_endpoint", None), ac_root=getattr(args, "ac_root", None),
                      dem_tiles=getattr(args, "dem_tiles", 24), dem_zoom=getattr(args, "dem_zoom", 15))


def run(args):
    if args.command == "convert":
        if args.project_file.suffix.casefold() == ".fbx":
            if args.blender is None or args.template is None:
                raise ValueError("FBX 转换需要 --template 原工程和 --blender 本机 Blender 路径。")
            from .mesh_import import convert_fbx

            return convert_fbx(args.project_file, args.template, args.blender, args.output,
                               track_id=args.track_id, formats=args.formats)
        if args.template is not None or args.blender is not None:
            raise ValueError("--template 和 --blender 适用于编辑后的 FBX。")
        return convert(args.project_file, args.output, args.track_id, args.formats)
    if args.command == "import-route":
        project = Project(load_route(args.file), Settings(width=args.width, spacing=args.spacing,
                                                          closed=args.closed), tuple(args.dem))
        model = project.build()
        receipt = {"scene": {"mode": "import-route"}, "attribution": ["User-supplied route file."]}
        return export_products(model, args.output, receipt, track_id=args.track_id, formats=args.formats)
    core = backend(args)
    if args.command == "serve":
        with make_service(core, args.output, args.port) as service:
            print(f"http://127.0.0.1:{service.server_port}/health", flush=True)
            try:
                service.serve_forever()
            except KeyboardInterrupt:
                pass
        return None
    if args.command == "search":
        return core.search(args.query, bounds=args.bounds, limit=args.limit)
    if args.command in ("route", "plan"):
        route = {key: getattr(args, key) for key in
                 ("start", "end", "start_match", "end_match", "scene_padding", "network_padding", "bounds",
                  "polygon", "route_mode", "waypoints")}
    if args.command == "plan":
        _, routes, bounds, preview = core.plan(roundtrip=args.roundtrip, **route)
        return {"map": preview, "bounds": bounds.as_tuple(), "lengths_m": [path.length_m for path in routes]}
    config = SceneSettings(
        terrain_step=args.terrain_step,
        vegetation=args.vegetation, guardrails=getattr(args, "guardrails", False),
        **{key: getattr(args, key) for key in ("road_step", "road_width", "max_grade", "smoothing", "side_blend",
                                               "road_profile", "road_material","ground_material","road_environment",
                                               "width_compensation","mountain_bias","road_markings",
                                               "vegetation_density","vegetation_distribution","drive_width_min","scenery_assets","asset_track",
                                               "terrain_coverage","corridor_threshold_km","corridor_radius_m")
           if hasattr(args, key)},
    )
    export = {"name": args.name, "track_id": args.track_id, "formats": args.formats, "settings": config,
              "terrain": not getattr(args, "roads_only", False)}
    if args.command == "route":
        return core.build("roundtrip" if args.roundtrip else "route", args.output, **route, **export)
    if args.command == "area":
        export.update(start=args.start,end=args.end,waypoints=args.waypoints)
    return core.build(args.command, args.output, bounds=args.bounds,polygon=args.polygon,
                      road_scope="all" if getattr(args, "all_ways", False) else "motor", **export)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1
    if result is not None:
        # ASCII JSON also works for redirected output in legacy Windows consoles.
        print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
