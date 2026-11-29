"""WGS 84 regions and a local metric frame shared by every output."""

from dataclasses import dataclass
from math import cos, isfinite, radians, sin, sqrt

from ..route import GeoPoint


@dataclass(frozen=True)
class Bounds:
    south: float
    west: float
    north: float
    east: float

    def __post_init__(self):
        if not all(isfinite(value) for value in self.as_tuple()):
            raise ValueError("矩形范围的坐标必须是有限值。")
        if not (-85 < self.south < self.north < 85 and -180 <= self.west < self.east <= 180):
            raise ValueError("范围须为 WGS 84 南、西、北、东，且不跨越国际日期变更线。")

    def as_tuple(self):
        return self.south, self.west, self.north, self.east

    def frame(self):
        return LocalFrame((self.south + self.north) / 2, (self.west + self.east) / 2)

    def padded(self, metres):
        frame = self.frame()
        lat = metres / frame.north_scale
        lon = metres / frame.east_scale
        return Bounds(self.south - lat, max(-180.0, self.west - lon),
                      self.north + lat, min(180.0, self.east + lon))

    @classmethod
    def around(cls, points, padding):
        if not points or padding <= 0:
            raise ValueError("计算路线范围需要路线点和正数留边。")
        latitudes = [p.lat for p in points]
        longitudes = [p.lon for p in points]
        frame = LocalFrame((min(latitudes) + max(latitudes)) / 2,
                           (min(longitudes) + max(longitudes)) / 2)
        if max(longitudes) - min(longitudes) > 180:
            raise ValueError("目前的路线范围须位于日期变更线的一侧。")
        lat_padding = padding / frame.north_scale
        lon_padding = padding / frame.east_scale
        return cls(min(latitudes) - lat_padding, max(-180.0, min(longitudes) - lon_padding),
                   max(latitudes) + lat_padding, min(180.0, max(longitudes) + lon_padding))


@dataclass(frozen=True)
class LocalFrame:
    lat: float
    lon: float

    @property
    def east_scale(self):
        phi = radians(self.lat)
        return 6378137.0 / sqrt(1 - 0.00669437999014 * sin(phi) ** 2) * cos(phi) * radians(1.0)

    @property
    def north_scale(self):
        phi = radians(self.lat)
        e2 = 0.00669437999014
        return 6378137.0 * (1 - e2) / (1 - e2 * sin(phi) ** 2) ** 1.5 * radians(1.0)

    def to_xz(self, point: GeoPoint):
        return (point.lon - self.lon) * self.east_scale, (self.lat - point.lat) * self.north_scale

    def to_wgs84(self, x, z):
        return GeoPoint(self.lat - z / self.north_scale, self.lon + x / self.east_scale)
