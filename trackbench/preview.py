"""Orthographic and oblique track views drawn with the bundled Tk canvas."""

import math
import tkinter as tk

from .materials import MATERIALS, is_ground


BACKGROUND = "#f2f5f7"
GRID = "#d9e3e7"
LABEL = "#445661"
ACCENT = "#18bca9"
COLORS = {
    "terrain": MATERIALS["terrain"][1],
    "vegetation": (61, 125, 84), "bark": (129, 93, 65),
    "road": MATERIALS["road"][1],
    "paint": MATERIALS["paint"][1],
    "paint_yellow": MATERIALS.get("paint_yellow",(None,(218,183,76)))[1],
    "leaf_cards": MATERIALS["leaf_cards"][1],
    "rail": MATERIALS["rail"][1],
    **{key: MATERIALS[key][1] for key in ("road_coarse","road_patched","road_concrete","road_gravel",
                                          "ground_earth","ground_rock")},
}


class TrackPreview(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, background=BACKGROUND, highlightthickness=0, height=360)
        self.model = None
        self.oblique = True
        self.azimuth = math.radians(-29)
        self.pitch = math.radians(47)
        self.playhead = None
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self._anchor = None
        self._paint_job = None
        self.bind("<Configure>", self._defer)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonPress-3>", self._press)
        self.bind("<B3-Motion>", self._pan)
        self.bind("<Double-Button-1>", lambda event: self.reset())

    def set_model(self, model):
        self.model = model
        self.playhead = None
        self.reset()

    def view(self, oblique):
        self.oblique = oblique
        self.reset()

    def reset(self):
        self.zoom = 1.0
        self.pan[:] = (0.0, 0.0)
        self._defer()

    def focus_distance(self, index):
        self.playhead = index
        self._defer()

    def _defer(self, event=None):
        if self._paint_job is None:
            self._paint_job = self.after(25, self._draw)

    def _wheel(self, event):
        self.zoom = max(0.35, min(12.0, self.zoom * (1.12 if event.delta > 0 else 1 / 1.12)))
        self._defer()

    def _press(self, event):
        self._anchor = (event.x, event.y)

    def _delta(self, event):
        anchor = self._anchor or (event.x, event.y)
        self._anchor = (event.x, event.y)
        return event.x - anchor[0], event.y - anchor[1]

    def _drag(self, event):
        if not self.oblique:
            self._pan(event)
            return
        dx, dy = self._delta(event)
        self.azimuth += dx * 0.012
        self.pitch = min(1.53, max(0.2, self.pitch + dy * 0.009))
        self._defer()

    def _pan(self, event):
        dx, dy = self._delta(event)
        self.pan[0] += dx
        self.pan[1] += dy
        self._defer()

    def _world_transform(self, width, height):
        centerline = self.model.centerline
        xs, ys, zs = zip(*centerline)
        origin = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
        yaw = self.azimuth if self.oblique else 0.0
        pitch = self.pitch if self.oblique else math.pi / 2
        c, s = math.cos(yaw), math.sin(yaw)
        p, q = math.sin(pitch), math.cos(pitch)

        def rotate(point):
            x, y, z = (point[i] - origin[i] for i in range(3))
            east, south = x * c + z * s, -x * s + z * c
            return east, south * p - y * q, south * q + y * p

        road = [rotate(point) for point in centerline]
        rx, ry, _ = zip(*road)
        fit_x = max(35.0, max(rx) - min(rx) + self.model.width)
        fit_y = max(35.0, max(ry) - min(ry) + self.model.width)
        scale = min(max(80, width - 180) / fit_x, max(80, height - 132) / fit_y) * self.zoom
        mx, my = (min(rx) + max(rx)) / 2, (min(ry) + max(ry)) / 2
        cx, cy = width / 2 + self.pan[0], height / 2 + self.pan[1]

        def project(point):
            x, y, depth = rotate(point)
            return cx + (x - mx) * scale, cy + (y - my) * scale, depth

        return project, scale

    def _draw(self):
        self._paint_job = None
        self.delete("all")
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 10 or height <= 10:
            return
        for x in range(0, width, 37):
            self.create_line(x, 0, x, height, fill=GRID)
        for y in range(0, height, 37):
            self.create_line(0, y, width, y, fill=GRID)
        if self.model is None:
            self.create_text(width / 2, height / 2, text="加载路线中", fill=LABEL,
                             font=("Microsoft YaHei UI", 12))
            return

        project, scale = self._world_transform(width, height)
        surfaces = []
        for mesh in self.model.meshes:
            color = COLORS.get(mesh.material, (128, 128, 128))
            positions = [project(point) for point in mesh.positions]
            for face in mesh.triangles:
                triangle = [positions[index] for index in face]
                coords = [axis for x, y, _ in triangle for axis in (x, y)]
                if (max(coords[0::2]) < 0 or min(coords[0::2]) > width
                        or max(coords[1::2]) < 0 or min(coords[1::2]) > height):
                    continue
                if is_ground(mesh.material):
                    base_y = sum(mesh.positions[index][1] for index in face) / 3
                    light = max(-13, min(29, int(base_y * 0.66)))
                    fill = "#" + "".join(f"{min(255, max(0, rgb + light)):02x}" for rgb in color)
                else:
                    fill = "#" + "".join(f"{rgb:02x}" for rgb in color)
                depth = sum(vertex[2] for vertex in triangle) / 3
                surfaces.append((depth, coords, fill))
        for _, coords, color in sorted(surfaces, key=lambda item: item[0]):
            self.create_polygon(coords, fill=color, outline=color, width=1)

        route = [project(point) for point in self.model.centerline]
        points = [axis for x, y, _ in route for axis in (x, y)]
        self.create_line(points, fill=ACCENT, width=1)
        sx, sy, _ = route[0]
        self.create_oval(sx - 5, sy - 5, sx + 5, sy + 5, fill=ACCENT, outline=BACKGROUND, width=2)
        if self.playhead is not None and self.playhead < len(route):
            px, py, _ = route[self.playhead]
            self.create_oval(px - 5, py - 5, px + 5, py + 5, fill="#404040",
                             outline=BACKGROUND, width=2)

        self.create_text(14, 13, anchor="nw", text="3D 地形" if self.oblique else "N ↑   俯视",
                         fill="#3a3a3a", font=("Microsoft YaHei UI", 10, "bold"))
        bar_m = max(1, round(92 / scale))
        x, y = 17, height - 23
        self.create_line(x, y, x + bar_m * scale, y, fill="#484848", width=2)
        self.create_text(x, y - 5, anchor="sw", text=f"{bar_m} m", fill="#484848",
                         font=("Consolas", 9))
        help_text = "拖动旋转 · 右键平移 · 滚轮缩放" if self.oblique else "拖动平移 · 滚轮缩放"
        self.create_text(width - 14, height - 15, text=help_text, anchor="se", fill=LABEL,
                         font=("Microsoft YaHei UI", 9))


class HeightProfile(tk.Canvas):
    def __init__(self, parent, on_focus):
        super().__init__(parent, background="#ffffff", highlightthickness=0, height=112)
        self.model = None
        self.on_focus = on_focus
        self.rail = None
        self.bind("<Configure>", lambda event: self.paint())
        self.bind("<Motion>", self._inspect)
        self.bind("<Leave>", self._clear)

    def set_model(self, model):
        self.model = model
        self.rail = None
        self.paint()

    def paint(self):
        self.delete("all")
        width, height = self.winfo_width(), self.winfo_height()
        self.create_text(12, 10, text="纵剖面", fill="#272727", anchor="nw",
                         font=("Microsoft YaHei UI", 10, "bold"))
        if self.model is None or width < 100:
            return
        ys = [p[1] for p in self.model.centerline]
        low, high = min(ys), max(ys)
        left, right, top, bottom = 52, width - 18, 36, height - 22
        length = self.model.length or 1
        change = max(high - low, 1)
        points = [(left + distance / length * (right - left),
                   bottom - (y - low) / change * (bottom - top))
                  for distance, y in zip(self.model.distances, ys)]
        self.create_line(left, bottom, right, bottom, fill="#b8b8b8")
        self.create_text(8, top - 2, text=f"{high:.0f} m", anchor="nw", fill=LABEL,
                         font=("Consolas", 9))
        self.create_text(8, bottom - 8, text=f"{low:.0f} m", anchor="nw", fill=LABEL,
                         font=("Consolas", 9))
        bins = [axis for line in points for axis in line]
        self.create_polygon([left, bottom, *bins, right, bottom], fill="#cdeae7", outline="")
        self.create_line(bins, fill=ACCENT, width=2)
        self.create_text(right, bottom + 8, text=f"{length / 1000:.2f} km", anchor="ne",
                         fill=LABEL, font=("Consolas", 9))
        if self.rail is not None:
            x, y = points[self.rail]
            self.create_line(x, top - 8, x, bottom, fill="#404040", width=1)
            self.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#404040", outline="")
            self.create_text(min(x + 7, right - 102), top - 12, anchor="sw",
                             text=f"{self.model.distances[self.rail]:.0f} m / {ys[self.rail]:.1f} m",
                             fill="#404040", font=("Consolas", 9))

    def _inspect(self, event):
        if self.model is None:
            return
        from bisect import bisect_left

        width = max(53, self.winfo_width() - 18)
        target = max(0, min(1, (event.x - 52) / (width - 52))) * self.model.length
        index = min(len(self.model.distances) - 1, bisect_left(self.model.distances, target))
        if index != self.rail:
            self.rail = index
            self.paint()
            self.on_focus(index)

    def _clear(self, event):
        self.rail = None
        self.paint()
        self.on_focus(None)
