# TrackWorm 场景摄影素材

TrackWorm 的透明树冠图集使用 paramecij（para）亲自拍摄、抠像的枝叶照片 10、17、30。开放游戏美术资源库的作品页标示 CC0。程序把照片布置在多层枝干上，生成阔叶、窄冠、松树和灌木图块。原始图有摄影和采样记录。[作品与许可](https://opengameart.org/content/paramecijs-vegetation-base-texture-pack)

松针和树皮来自 Poly Haven 的 Pine Tree 01，由 Rob Tuytel 摄影、Rico Cilliers 建模。TrackWorm 从官方 twig diffuse 和独立 alpha 分离针叶枝，从 bark diffuse 派生树皮贴图。[原作品](https://polyhaven.com/a/pine_tree_01) · [CC0 许可](https://polyhaven.com/license)

草地使用 Charlotte Baglioni 的 Grass Ground 摄影扫描色图与切线空间法线。细粒和粗粒沥青使用 Rob Tuytel 的 Asphalt 02。粗粒预设另叠加 TrackWorm 自行生成的骨料细节。程序对扫描照片做了色调、尺寸和压缩处理。[Grass Ground](https://polyhaven.com/a/grass_ground) · [Asphalt 02](https://polyhaven.com/a/asphalt_02) · [CC0 许可](https://polyhaven.com/license)

完整源码中的 `scripts/prepare-forest-photos.py` 可重建本地资源。执行 `python scripts/prepare-forest-photos.py cache/foliage --surfaces cache/ground`。Pillow 和 NumPy 的版本随源码依赖提供。脚本逐个核对原始文件的 SHA-256。地面影像的来源、作者和原始散列详见同目录的 `surface-photo-sources.json`。
