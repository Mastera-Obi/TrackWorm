# 梧桐山离线样区

范围为北纬 22.5605° 至 22.5745°、东经 114.1708° 至 114.1932°。数据只读，地图上新建的工程会另存。

| 数据 | 来源及处理 |
| --- | --- |
| `wutong.osm.json` | Overpass 返回的原始 OSM 数据，数据时间戳在 `osm3s.timestamp_osm_base`。© OpenStreetMap contributors，按 ODbL 1.0 分发。[版权与许可](https://www.openstreetmap.org/copyright) |
| `wutong.dem.i16` | Mapzen Terrain Tiles 在样区及 680 米留边内的规则采样。行列从西南角开始，单位为分米。原瓦片编号、SHA-256 和采样范围见同名 JSON。[数据与署名](https://registry.opendata.aws/terrain-tiles/) |
| `../web/wutong-relief.webp` | 从同一高程数据计算坡面明暗和 30 米等高线生成的地图图层。[地区数据来源](https://github.com/tilezen/joerd/blob/master/docs/data-sources.md) |

需要再现高程和晕渲时，在源码目录运行 `python scripts/prepare-map-sample.py --cache <瓦片缓存目录>`，生成图像用到 Pillow 和 NumPy。原始 OSM 数据与独立高程数据各自保留上游许可。
