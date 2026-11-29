# TrackWorm 场景摄影素材

TrackWorm 的透明树冠图集使用 paramecij（para）亲自拍摄、抠像的枝叶照片 10、17、30。开放游戏美术资源库的作品页标示 CC0。程序把照片布置在多层枝干上，生成阔叶、窄冠、松树和灌木图块。原始图有摄影和采样记录。[作品与许可](https://opengameart.org/content/paramecijs-vegetation-base-texture-pack)

松针和树皮来自 Poly Haven 的 Pine Tree 01，由 Rob Tuytel 摄影、Rico Cilliers 建模。TrackWorm 从官方 twig diffuse 和独立 alpha 分离针叶枝，从 bark diffuse 派生树皮贴图。[原作品](https://polyhaven.com/a/pine_tree_01) · [CC0 许可](https://polyhaven.com/license)

所有道路预设均使用 Poly Haven 的摄影材质，引擎读取对应作品原有的颜色、切线空间法线和位移图。TrackWorm 为离线运行做了缩放、色调校正、法线强度调整和压缩。这些作品采用 [CC0 许可](https://polyhaven.com/license)。

| 工作台预设 | 摄影素材与作者 |
| --- | --- |
| 细粒沥青 | Dimitrios Savva 的 [Clean Asphalt](https://polyhaven.com/a/clean_asphalt) |
| 粗粒沥青 | Dimitrios Savva 的 [Tarred Gravel](https://polyhaven.com/a/tarred_gravel) |
| 修补沥青 | Rob Tuytel 的 [Asphalt 02](https://polyhaven.com/a/asphalt_02)，保留原图中的深色接缝 |
| 混凝土 | Matterfield 摄影、Rob Tuytel 处理的 [Concrete Floor 03](https://polyhaven.com/a/concrete_floor_03) |
| 碎石路 | Amal Kumar 的 [Gravel Road](https://polyhaven.com/a/gravel_road) |

草地使用 Charlotte Baglioni 的 [Grass Ground](https://polyhaven.com/a/grass_ground) 摄影色图与法线。

完整源码中的 `scripts/prepare-forest-photos.py` 可重建本地资源。执行 `python scripts/prepare-forest-photos.py cache/foliage --surfaces cache/ground`，或用 `python scripts/prepare-forest-photos.py --surfaces cache/ground` 单独重建地面。脚本逐个核对原始文件的 SHA-256。同目录的 `surface-photo-sources.json` 记录了作品、作者、原始通道地址、源文件大小、官方 MD5 和 SHA-256。
