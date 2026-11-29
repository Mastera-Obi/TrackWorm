"""Desktop controls for the local route-to-track workflow."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
import math
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import VERSION
from .export import export_ac, export_obj
from .geometry import Settings
from .preview import HeightProfile, TrackPreview
from .project import Project, load_project, save_project
from .route import demo_route, load_route, looks_closed


BASE = "#f7f7f7"
PANEL = "#ffffff"
INPUT = "#eeeeee"
TEXT = "#171717"
MUTED = "#595959"
ACCENT = "#202020"
FONT = "Microsoft YaHei UI"


class Workbench(tk.Tk):
    def __init__(self, route_path=None, smoke_dir=None):
        super().__init__()
        self.title("TrackWorm")
        self.configure(background=BASE)
        self.geometry("1280x820")
        self.minsize(955, 695)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="track-build")
        self.future = None
        self.action_done = None
        self.smoke_dir = smoke_dir
        self.route = demo_route()
        self.heights = ()
        self.built_project = None
        self.model = None
        self.model_name = tk.StringVar()
        self.source_name = tk.StringVar()
        self.height_name = tk.StringVar()
        self.status = tk.StringVar(value="正在读入内置样例…")
        self.width_input = tk.StringVar(value="8")
        self.spacing_input = tk.StringVar(value="3")
        self.closed = tk.BooleanVar(value=True)
        self.terrain = tk.BooleanVar(value=True)
        self.rails = tk.BooleanVar(value=False)
        self.view = tk.StringVar(value="three")
        self.metrics = [tk.StringVar(value="—") for _ in range(4)]
        self.buttons = []
        self._style()
        self._layout()
        if route_path:
            try:
                self.route = load_route(route_path)
                self.closed.set(looks_closed(self.route))
            except Exception as error:
                self.after(200, lambda detail=str(error): self._show_error(detail))
        self._source_label()
        self.after(80, self.build_model)

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10), background=BASE, foreground=TEXT)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Panel.TLabel", background=PANEL, foreground=TEXT)
        style.configure("Dim.TLabel", background=PANEL, foreground=MUTED, font=(FONT, 9))
        style.configure("Label.TLabel", background=PANEL, foreground=TEXT, font=(FONT, 10, "bold"))
        style.configure("Section.TLabel", background=PANEL, foreground=ACCENT, font=(FONT, 10, "bold"))
        style.configure("Title.TLabel", background=BASE, foreground=TEXT, font=(FONT, 24, "bold"))
        style.configure("SubTitle.TLabel", background=BASE, foreground=MUTED, font=("Bahnschrift", 10))
        style.configure("Metric.TLabel", background=PANEL, foreground=TEXT, font=("Bahnschrift", 19))
        style.configure("Action.TButton", background=INPUT, foreground=TEXT,
                        bordercolor="#bbbbbb", padding=(11, 8), focusthickness=0)
        style.map("Action.TButton", background=[("active", "#dfdfdf")],
                  foreground=[("disabled", "#666666")])
        style.configure("Main.TButton", background=ACCENT, foreground="#ffffff",
                        bordercolor=ACCENT, padding=(13, 9), focusthickness=0,
                        font=(FONT, 10, "bold"))
        style.map("Main.TButton", background=[("disabled", "#dddddd"), ("active", "#18bca9")],
                  foreground=[("disabled", "#676767")])
        style.configure("Field.TSpinbox", fieldbackground=INPUT, foreground=TEXT,
                        arrowcolor=ACCENT, selectbackground="#d7d7d7", bordercolor="#bbbbbb", padding=5)
        style.configure("Panel.TCheckbutton", background=PANEL, foreground=TEXT,
                        indicatorbackground=INPUT, indicatorcolor=INPUT)
        style.map("Panel.TCheckbutton", background=[("active", PANEL)],
                  indicatorbackground=[("selected", ACCENT)], indicatorcolor=[("selected", ACCENT)])
        style.configure("Toggle.TRadiobutton", background=PANEL, foreground=TEXT)
        style.map("Toggle.TRadiobutton", background=[("active", PANEL)],
                  indicatorcolor=[("selected", ACCENT)])

    def _button(self, parent, text, command, main=False, task=True):
        style = "Main.TButton" if main else "Action.TButton"
        widget = ttk.Button(parent, text=text, command=command, style=style)
        if task:
            self.buttons.append(widget)
        return widget

    def _layout(self):
        header = ttk.Frame(self, padding=(20, 14, 20, 14))
        header.pack(fill="x")
        mark = tk.Canvas(header, width=38, height=38, background=BASE, highlightthickness=0)
        mark.pack(side="left", padx=(0, 12))
        mark.create_polygon(4, 31, 14, 8, 22, 8, 33, 31, fill=INPUT, outline=ACCENT, width=2)
        mark.create_line(19, 12, 19, 27, dash=(4, 3), fill=ACCENT, width=2)
        title = ttk.Frame(header)
        title.pack(side="left")
        ttk.Label(title, text="TrackWorm", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title, text=f"路线编辑器  /  {VERSION}", style="SubTitle.TLabel").pack(anchor="w")
        self._button(header, "导出 AC ZIP", self.export_zip, main=True).pack(side="right")
        self._button(header, "导出 OBJ", self.export_geometry).pack(side="right", padx=(5, 10))
        self._button(header, "保存项目", self.write_project).pack(side="right", padx=5)
        self._button(header, "打开项目", self.read_project).pack(side="right", padx=5)

        workspace = ttk.Frame(self, padding=(20, 0, 20, 7))
        workspace.pack(fill="both", expand=True)
        sidebar = ttk.Frame(workspace, style="Panel.TFrame", padding=16, width=269)
        sidebar.pack(side="left", fill="y", padx=(0, 12))
        sidebar.pack_propagate(False)
        self._build_sidebar(sidebar)

        content = ttk.Frame(workspace, style="Panel.TFrame")
        content.pack(side="left", fill="both", expand=True)
        toolbar = ttk.Frame(content, style="Panel.TFrame", padding=(12, 7))
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="场景预览", style="Label.TLabel").pack(side="left")
        self._button(toolbar, "重置视角", lambda: self.preview.reset(), task=False).pack(side="right")
        for label, mode in (("俯视", "top"), ("3D", "three")):
            toggle = ttk.Radiobutton(toolbar, text=label, value=mode, variable=self.view,
                                     style="Toggle.TRadiobutton", command=self._change_view)
            toggle.pack(side="right", padx=9)
        self.preview = TrackPreview(content)
        self.preview.pack(fill="both", expand=True, padx=1)
        summary = ttk.Frame(content, style="Panel.TFrame", padding=(12, 9, 12, 7))
        summary.pack(fill="x")
        for index, (name, value) in enumerate(zip(
            ("路线里程", "道路宽度", "海拔变化", "几何面数"), self.metrics
        )):
            summary.columnconfigure(index, weight=1, uniform="metric")
            column = ttk.Frame(summary, style="Panel.TFrame")
            column.grid(row=0, column=index, sticky="ew", padx=4)
            ttk.Label(column, text=name, style="Dim.TLabel").pack(anchor="w")
            ttk.Label(column, textvariable=value, style="Metric.TLabel").pack(anchor="w")
        self.profile = HeightProfile(content, self.preview.focus_distance)
        self.profile.pack(fill="x")
        status = ttk.Frame(self, padding=(20, 3, 20, 8))
        status.pack(fill="x")
        ttk.Label(status, textvariable=self.status, foreground=MUTED).pack(side="left")
        ttk.Label(status, text="本地处理 · 非商用许可", foreground=MUTED).pack(side="right")

    def _section(self, sidebar, text):
        ttk.Label(sidebar, text=text, style="Section.TLabel").pack(anchor="w", pady=(12, 7))

    def _build_sidebar(self, sidebar):
        self._section(sidebar, "路线")
        ttk.Label(sidebar, textvariable=self.model_name, style="Label.TLabel",
                  wraplength=224).pack(anchor="w")
        ttk.Label(sidebar, textvariable=self.source_name, style="Dim.TLabel",
                  wraplength=224).pack(anchor="w", pady=(3, 8))
        self._button(sidebar, "导入路线", self.pick_route).pack(fill="x", pady=(0, 5))
        self._button(sidebar, "加载内置样例", self.pick_demo).pack(fill="x")

        self._section(sidebar, "建模参数")
        self._spin(sidebar, "道路宽度 m", self.width_input, 3, 24, 0.5)
        self._spin(sidebar, "采样间距 m", self.spacing_input, 0.5, 20, 0.5)
        for text, variable in (("闭合赛道", self.closed), ("生成地形", self.terrain),
                               ("生成护栏", self.rails)):
            ttk.Checkbutton(sidebar, text=text, variable=variable, style="Panel.TCheckbutton").pack(
                anchor="w", pady=3
            )

        self._section(sidebar, "高程")
        ttk.Label(sidebar, textvariable=self.height_name, style="Dim.TLabel",
                  wraplength=225).pack(anchor="w", pady=(0, 6))
        self._button(sidebar, "选择 HGT 瓦片", self.pick_heights).pack(fill="x", pady=(0, 4))
        self._button(sidebar, "移除瓦片", self.clear_heights).pack(fill="x")
        self._button(sidebar, "生成 / 刷新预览", self.build_model, main=True).pack(fill="x", pady=(14, 0))

    def _spin(self, parent, title, variable, low, high, step):
        line = ttk.Frame(parent, style="Panel.TFrame")
        line.pack(fill="x", pady=3)
        ttk.Label(line, text=title, style="Panel.TLabel").pack(side="left")
        ttk.Spinbox(line, from_=low, to=high, increment=step, width=7, textvariable=variable,
                    style="Field.TSpinbox").pack(side="right")

    def _source_label(self):
        self.model_name.set(self.route.name)
        self.source_name.set(f"{self.route.source} · {len(self.route.points)} 个原始点")
        self.height_name.set(f"{len(self.heights)} 个本地高程瓦片" if self.heights else "使用路线自带海拔")

    def _change_view(self):
        self.preview.view(self.view.get() == "three")

    def _project(self):
        width, spacing = float(self.width_input.get()), float(self.spacing_input.get())
        if not (math.isfinite(width) and math.isfinite(spacing)):
            raise ValueError("路宽和采样间距需要是有限数值。")
        settings = Settings(width=width, spacing=spacing, closed=self.closed.get(),
                            terrain=self.terrain.get(), guardrails=self.rails.get())
        return Project(self.route, settings, self.heights)

    def _show_error(self, detail):
        self.status.set("操作失败")
        if self.smoke_dir:
            self.smoke_dir.mkdir(parents=True, exist_ok=True)
            (self.smoke_dir / "result.json").write_text(
                json.dumps({"passed": False, "error": detail}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self._close()
        else:
            messagebox.showerror("操作失败", detail, parent=self)

    def _run_task(self, label, work, on_success):
        if self.future:
            return
        for button in self.buttons:
            button.state(["disabled"])
        self.status.set(label)
        self.action_done = on_success
        self.future = self.executor.submit(work)
        self.after(60, self._poll)

    def _poll(self):
        if self.future is None:
            return
        if not self.future.done():
            self.after(60, self._poll)
            return
        future, self.future = self.future, None
        for button in self.buttons:
            button.state(["!disabled"])
        try:
            self.action_done(future.result())
        except Exception as error:
            self._show_error(str(error))

    def pick_route(self):
        path = filedialog.askopenfilename(parent=self, title="导入路线",
                                          filetypes=[("地理路线", "*.gpx *.kml *.geojson *.json *.csv"),
                                                     ("所有文件", "*.*")])
        if path:
            self._run_task("正在读取路线…", lambda: load_route(path), self._route_loaded)

    def _route_loaded(self, route):
        self.route = route
        self.heights = ()
        self.closed.set(looks_closed(route))
        self._source_label()
        self.build_model()

    def pick_demo(self):
        self._route_loaded(demo_route())

    def pick_heights(self):
        files = filedialog.askopenfilenames(parent=self, title="选择本地 HGT 高程瓦片",
                                            filetypes=[("SRTM HGT", "*.hgt")])
        if files:
            self.heights = tuple(Path(name) for name in files)
            self._source_label()
            self.build_model()

    def clear_heights(self):
        self.heights = ()
        self._source_label()
        self.build_model()

    def build_model(self):
        try:
            project = self._project()
        except (TypeError, ValueError) as error:
            self._show_error(str(error))
            return
        self._run_task("正在生成道路与地形…", project.build,
                       lambda model: self._model_built(project, model))

    def _model_built(self, project, model):
        self.built_project, self.model = project, model
        self.preview.set_model(model)
        self.profile.set_model(model)
        heights = [point[1] for point in model.centerline]
        triangles = sum(len(mesh.triangles) for mesh in model.meshes)
        values = (f"{model.length / 1000:.2f} km", f"{model.width:g} m",
                  f"{max(heights) - min(heights):.1f} m", f"{triangles:,}")
        for var, value in zip(self.metrics, values):
            var.set(value)
        self.status.set(f"模型就绪 · {model.elevation_source}")
        if self.smoke_dir:
            self.after(250, self._run_smoke)

    def write_project(self):
        path = filedialog.asksaveasfilename(parent=self, title="保存项目", defaultextension=".trackworm.json",
                                            initialfile="赛道.trackworm.json", filetypes=[("TrackWorm 工程", "*.trackworm.json")])
        if path:
            try:
                save_project(self._project(), path)
                self.status.set(f"已保存 · {Path(path).name}")
            except Exception as error:
                self._show_error(str(error))

    def read_project(self):
        path = filedialog.askopenfilename(parent=self, title="打开项目",
                                          filetypes=[("TrackWorm 工程", "*.trackworm.json *.trackbench.json"), ("JSON", "*.json")])
        if path:
            self._run_task("正在读取项目…", lambda: load_project(path), self._project_loaded)

    def _project_loaded(self, project):
        self.route, self.heights = project.route, project.heights
        self.width_input.set(str(project.settings.width))
        self.spacing_input.set(str(project.settings.spacing))
        for var, key in ((self.closed, "closed"), (self.terrain, "terrain"),
                         (self.rails, "guardrails")):
            var.set(getattr(project.settings, key))
        self._source_label()
        self.build_model()

    def export_zip(self):
        self._export_prompt("赛道安装包", ".zip", export_ac)

    def export_geometry(self):
        self._export_prompt("OBJ 模型", ".obj", export_obj)

    def _export_prompt(self, label, extension, exporter):
        path = filedialog.asksaveasfilename(parent=self, title=f"导出{label}", defaultextension=extension,
                                            initialfile=f"{self.route.name}{extension}",
                                            filetypes=[(label, f"*{extension}")])
        if path:
            try:
                project = self._project()
            except (TypeError, ValueError) as error:
                self._show_error(str(error))
                return
            cached = self.model if self.built_project == project else None
            self._run_task(f"正在导出{label}…", lambda: exporter(cached or project.build(), Path(path)),
                           lambda report: self.status.set(f"已导出 · {Path(path).name}"))

    def _run_smoke(self):
        destination = self.smoke_dir
        destination.mkdir(parents=True, exist_ok=True)
        project = self.built_project
        save_project(project, destination / "sample.trackworm.json")
        restored = load_project(destination / "sample.trackworm.json")
        if restored != project:
            self._show_error("Project did not survive round-trip")
            return

        def complete(report):
            result = {
                "passed": True,
                "route": project.route.name,
                "settings": asdict(project.settings),
                "mesh_count": len(self.model.meshes),
                "viewport_items": len(self.preview.find_all()),
                "project_roundtrip": True,
                "exports": report,
            }
            self.status.set("样例生成与导出通过")
            (destination / "result.json").write_text(
                json.dumps(result, ensure_ascii=False, default=str, indent=2), encoding="utf-8"
            )
            self.after(3200, self._close)

        def export_sample():
            archive = export_ac(self.model, destination / "Ridge_Loop_AC.zip", track_id="trackworm_ridge_demo")
            model = export_obj(self.model, destination / "Ridge_Loop.obj")
            return {"ac": archive, "obj": model}

        self._run_task("正在自检项目与导出…", export_sample, complete)

    def _close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.destroy()


def run(route_path=None, smoke_dir=None):
    window = Workbench(route_path=route_path, smoke_dir=smoke_dir)
    window.mainloop()
