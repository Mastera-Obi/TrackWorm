# 参与开发 · Contributing

[首页 / Home](../README.md) · [模块与原理 / Architecture](inside-a-build.md) · [接口 / API](interfaces.md) · [运行库 / Runtime](runtime.md)

## 从能复现的样例开始 / Start with a fixture

在 Windows PowerShell 中从仓库根目录运行。示例使用随附 OSM 和本机生成的 HGT，无需游戏、外部地图或 API 密钥。
Run from the repository root in Windows PowerShell. The demo uses a bundled OSM fixture and a generated elevation grid.

~~~powershell
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements-core.txt
& $py examples/offline_demo.py
& $py -m unittest discover -s tests -v
& $py launch.py --studio-server
~~~

最后一条命令启动工作台，按终端输出打开本机地址，Ctrl+C 结束。测试中的真实 FBX 往返需要设置 Blender 路径。
The final command starts Studio. Open the printed URL and press Ctrl+C to stop. To exercise the optional Blender integration, set the path for your own installation.

~~~powershell
$env:TRACKBENCH_TEST_BLENDER = "C:\Program Files\Blender Foundation\Blender 4.5\blender.exe"
& $py -m unittest discover -s tests -p test_backend_mesh_import.py -v
~~~

## 构建 Apple Silicon 版本 / macOS build

[安装依赖、打包及离线验证 / Setup, packaging and offline checks](runtime.md#macos-apple-silicon) · [AppKit + WebKit](../macos/StudioHost.m) · [CI](../.github/workflows/macos.yml)

## 构建 Windows 版本 / Windows build

安装 [固定依赖](../requirements-build.txt)，准备 Windows .NET Framework 编译器。打包脚本需要 WebView2 SDK，制作安装程序另需 Inno Setup。首次获取工具和依赖时保持联网。
Install the pinned dependencies. The Windows host uses the .NET Framework compiler and WebView2 SDK. Pass your Inno Setup compiler for Setup, or omit that argument for the portable build.

~~~powershell
& $py -m pip install -r requirements-build.txt
.\scripts\build-windows.ps1 -Python $py -Destination .\dist -BuildCache .\build
& $py scripts/package-source.py --destination dist --cache build/upstream
~~~

如需安装包，给构建命令加 `-InstallerCompiler "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"`，路径按实际安装位置调整。源码脚本核对第三方归档摘要，并校验 ZIP 可读性。
Use the actual ISCC path. The source packager verifies upstream checksums and the archive contents.

## 提交问题 / Report a problem

- 提供版本、模式、复现步骤、预期和实际结果。路面问题请附行驶方向、里程、宽度来源和局部剖面。 / Include version, mode, steps, expected and actual behavior. For road defects add direction, distance, width source and a profile excerpt.
- 尽量提供虚构或脱敏的小样例。位置、日志、密钥、第三方赛道资源先检查再分享。 / Prefer a synthetic fixture. Remove private locations, tokens and assets you cannot redistribute.
- 提交修复时带一个回归测试。UI 改动附前后截图，导出器改动列出受影响的文件、坐标轴和单位。 / Include a regression test. For UI changes show before and after. For exporters document files, axes and units.
- 发送前阅读 [LICENSE](../LICENSE) 和 [NOTICE](../NOTICE)。新素材注明来源、作者和许可。 / Document authorship and licensing for new assets. [Issues](https://github.com/Poon-KK/TrackWorm/issues) · [Pull requests](https://github.com/Poon-KK/TrackWorm/pulls)
