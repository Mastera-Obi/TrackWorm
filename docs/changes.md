# 0.14.0-beta.1 · 从选一条路到搭一片街区
[Release](https://github.com/Poon-KK/TrackWorm/releases/tag/v0.14.0-beta.1) · [Compare v0.8.0-beta.2…v0.14.0-beta.1](https://github.com/Poon-KK/TrackWorm/compare/v0.8.0-beta.2...v0.14.0-beta.1) · [首页 / Home](../README.md)

以下按上一个公开发行版 **0.8.0-beta.2** 到本次测试版的可见变化整理。部分功能沿用旧版，表里写的是本轮改动。
These notes cover the cumulative changes since the previous public release. Existing tools are listed where their behavior changed.

| 范围 | 这次可以怎么用 | What changed |
|---|---|---|
| 我的项目 | 启动时新建、继续或打开工程，空格速览。任务队列和项目分开管理。 | Project-first workflow, quick previews, independent queue and library controls. |
| 地图与工作台 | 在选线、道路、环境、导出之间切换，用三维样段直接判断路宽。 | Reworked workspace with an interactive road sample and visual controls. |
| 山路 | 纵坡拟合按距离处理急弯、孤立尖峰与短坑。用输入和成品剖面对照爬升。 | Distance-aware smoothing and profile comparison preserve the broader climb. |
| 轮胎接触面 | 同层共享边做折角修整，桥头对接地面。通过 deck_audit 定位仍需复核的位置。 | Layer-local deck fairing, bridge transitions and mesh diagnostics. |
| 宽度与横断面 | 检查地图、邻段和车道信息，按 ID 校正单段。路拱、排水沟和标线联动检查。 | Inspect segment evidence, override local widths and review the cross-section. |
| 实测轨迹 | 将 RoadLog、GPX、CSV 或 LOG 先用于对照，再选择是否参与高程拟合。 | Compare measured traces before using them to constrain the profile. |
| 材质与植被 | 更新摄影材质、路侧种植与手动编辑。按名称、尺寸、树冠和贴图筛查本机候选。 | Revised photo materials, roadside placement and ranked local tree candidates. |
| 桥梁与景物 | 按桥梁和层级标签布置桥面、梁和桥墩，加入山路沿线构件。 | Tag-driven bridge components and roadside assets. |
| 环境与分区 | 读取地图轮廓或手绘区域，按种子布置山村、住宅、商务区、厂区，留出水面和空地。 | Footprints, reproducible zoning, water and exclusion areas. |
| AI 工作台 | 在方案里查看构建摘要、路面诊断和分区统计。确认参数变化后再应用、重建。 | Review build diagnostics and district data in the agent workflow. |
| 导出 | 继续支持 AC、OBJ 与 FBX。新增 BeamNG DAE 静态白模测试出口。 | Beta DAE export for BeamNG level work alongside the AC and DCC formats. |

## 旧工程如何比较 / Upgrade check

保留上一版工程和导出包。从相同地图、起终点、路宽和高程重新生成。先检查纵剖面，再沿同一线路试跑。导入已有网格不会自动重算路面。
Keep your previous project and export. Rebuild from identical input data, endpoints, width and elevation. Compare profiles first, then drive the same line. Importing an existing mesh preserves that mesh.

## 验证范围 / Verification

- Windows、Python 3.12.11、Blender 4.5 环境下，200 项测试通过，含真实 FBX 编辑与回打包。 / 200 tests passed with Blender enabled, including the FBX edit and repackage path.
- 离线 Sample Hills 由源码和便携 EXE 各生成一次。AC ZIP 内 19 个文件、OBJ ZIP 内 8 个文件逐项相同。去程 304.56 m，返程 612.11 m。 / The portable EXE and source produced identical contents for both sample archives.
- 生成和几何验证不覆盖每条路线的实机驾驶。请重点复查跨层路口、出生点、急弯内侧和素材来源。 / Check spawn points, bridge transitions, wheel paths and asset rights for your own build. The sample comparison measures generated files.

## 分阶段设计笔记 / Earlier design notes in Chinese

[0.10 实测与白模](trackworm-0.10-zh.md) · [0.11 工作台](trackworm-0.11-zh.md) · [0.12 山路](trackworm-0.12-zh.md) · [0.13 项目流程](trackworm-0.13-zh.md) · [0.14 分区与弯心](trackworm-0.14-zh.md)

旧笔记保留当时的选项名称，当前操作以[使用指南](guide.zh-CN.md)为准。
