from array import array
import io
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zlib

from trackbench.backend.elevation import (
    ATTRIBUTION_URL, DATASET_URL, ElevationError, _mapzen_repairs, fetch_elevation, load_local_elevation,
)


def _chunk(tag, payload):
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))


def _terrarium_png(pixel, *, alpha=False, methods=(0,), width=256, transparency=None):
    channels = 4 if alpha else 3
    color = 6 if alpha else 2
    header = struct.pack(">IIBBBBB", width, 256, 8, color, 0, 0, 0)
    scanlines = bytearray()
    previous = bytes(width * channels)
    for y in range(256):
        row = bytes(value for x in range(width) for value in pixel(x, y))
        method = methods[y % len(methods)]
        scanlines.append(method)
        if method == 0:
            scanlines.extend(row)
        else:
            for index, value in enumerate(row):
                left = row[index - channels] if index >= channels else 0
                above = previous[index]
                corner = previous[index - channels] if index >= channels else 0
                if method == 1:
                    predictor = left
                elif method == 2:
                    predictor = above
                elif method == 3:
                    predictor = (left + above) // 2
                else:
                    estimate = left + above - corner
                    predictor = min((left, above, corner), key=lambda neighbor: abs(estimate - neighbor))
                scanlines.append((value - predictor) % 256)
        previous = row
    data = zlib.compress(scanlines)
    half = len(data) // 2
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
    if transparency is not None:
        png += _chunk(b"tRNS", struct.pack(">3H", *transparency))
    return png + _chunk(b"IDAT", data[:half]) + _chunk(b"IDAT", data[half:]) + _chunk(b"IEND", b"")


def _rgb(value):
    integer = int((value + 32768) * 256)
    return tuple(integer.to_bytes(3, "big"))


def _request_tile(request):
    zoom, x, y_file = request.full_url.rsplit("/", 3)[-3:]
    return int(zoom), int(x), int(y_file.removesuffix(".png"))


class ElevationTests(unittest.TestCase):
    def test_full_lower_resolution_cache_recovers_from_tile_outage(self):
        bounds = (22.55,114.23,22.551,114.231)
        png = _terrarium_png(lambda x,y: _rgb(183))
        endpoint = "https://example.invalid/tiles/{z}/{x}/{y}.png"
        with patch("trackbench.backend.elevation.urlopen", side_effect=lambda *a,**k: io.BytesIO(png)):
            coarse = fetch_elevation(bounds,self.path,max_zoom=10,endpoint=endpoint)
        with patch("trackbench.backend.elevation.urlopen",side_effect=HTTPError(endpoint,404,"absent",{},None)):
            fallback = fetch_elevation(bounds,self.path,max_zoom=13,endpoint=endpoint)
        self.assertEqual(fallback.provenance["requested_zoom"],13)
        self.assertEqual(fallback.provenance["resolution_source"],"complete_cached_fallback")
        self.assertEqual(fallback.provenance["tiles"],coarse.provenance["tiles"])
        self.assertEqual(fallback.height(22.5505,114.2305),183)

    def test_gateway_failure_is_retried_before_using_cached_lower_resolution(self):
        png = _terrarium_png(lambda x,y: _rgb(24))
        with patch("trackbench.backend.elevation.urlopen",
                   side_effect=[HTTPError("https://example.invalid",502,"bad gateway",{},None),io.BytesIO(png)]) as fetch:
            source = fetch_elevation((22.55,114.23,22.551,114.231),self.path,max_zoom=0)
        self.assertEqual(fetch.call_count,2)
        self.assertEqual(source.height(22.5505,114.2305),24)

    def test_default_mapzen_repairs_a_narrow_false_depression_and_keeps_raw_png(self):
        zoom, x, y, col, row = 15, 17000, 13000, 128, 128
        width = 2 ** zoom * 256
        lon = 360 * (x * 256 + col + .5) / width - 180
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y * 256 + row + .5) / width))))
        bounds = (lat - .00001, lon - .00001, lat + .00001, lon + .00001)

        def height(i, j):
            return _rgb({(col, row): -3700, (col, row - 1): -2923,
                         (col - 1, row): 82}.get((i, j), 310))

        png = _terrarium_png(height)
        with patch("trackbench.backend.elevation.urlopen", side_effect=lambda *a, **k: io.BytesIO(png)):
            fixed = fetch_elevation(bounds, self.path)
            original = fetch_elevation(bounds, self.path, endpoint="https://example.invalid/{z}/{x}/{y}.png")
        self.assertAlmostEqual(fixed.height(lat, lon), 310, places=5)
        self.assertAlmostEqual(original.height(lat, lon), -3700, places=4)
        self.assertEqual(fixed.provenance["elevation_repair"]["spike_pixels"], 2)
        self.assertEqual(fixed.provenance["elevation_repair"]["fringe_pixels"], 1)
        self.assertNotIn("elevation_repair", original.provenance)
        self.assertTrue(all(path.read_bytes() == png for path in self.path.rglob("*.png")))

    def test_repair_preserves_continuous_lowland_and_deep_sea(self):
        tiles = array("f", [20.0] * 128 + [-425.0] * 32 + [-1600.0] * 96) * 256
        repaired, count = _mapzen_repairs({(15, 0, 0): tiles}, 15)
        self.assertEqual(repaired, {})
        self.assertEqual(count, 0)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)

    def test_local_hgt_and_void(self):
        hgt = self.path / "N22E114.hgt"
        hgt.write_bytes(struct.pack(">h", 173) * 1201 ** 2)
        voids = self.path / "N22E115.hgt"
        voids.write_bytes(struct.pack(">h", -32768) * 1201 ** 2)
        elevation = load_local_elevation([hgt, voids])
        self.assertEqual(elevation.height(22.5, 114.5), 173)
        self.assertIsNone(elevation.height(22.5, 115.5))
        self.assertIsNone(elevation.height(23.5, 114.5))
        self.assertEqual(elevation.provenance["tiles"][0]["name"], hgt.name)
        self.assertNotIn(str(self.path), json.dumps(elevation.provenance))
        with self.assertRaises(ElevationError):
            load_local_elevation([])
        hgt.write_bytes(b"truncated")
        with self.assertRaises(ElevationError):
            load_local_elevation([hgt])

    def test_png_filters_and_fractional_elevation(self):
        def elevation(x, y):
            return x * 3.125 + y * 0.25 - 0.5

        png = _terrarium_png(lambda x, y: _rgb(elevation(x, y)), methods=(0, 1, 2, 3, 4))
        with patch("trackbench.backend.elevation.urlopen", return_value=io.BytesIO(png)):
            source = fetch_elevation((-1, -1, 1, 1), self.path, max_zoom=0)
        expected = sum(elevation(x, y) for x in (127, 128) for y in (127, 128)) / 4
        self.assertEqual(source.height(0, 0), expected)
        self.assertEqual(source.provenance["dataset_url"], DATASET_URL)
        self.assertEqual(source.provenance["attribution_url"], ATTRIBUTION_URL)
        self.assertEqual(source.provenance["zoom"], 0)

    def test_interpolates_across_four_tiles_and_reuses_cache(self):
        heights = {(1, 0, 0): 20, (1, 1, 0): 80, (1, 0, 1): 120, (1, 1, 1): 260}
        png_by_tile = {
            key: _terrarium_png(lambda x, y: _rgb(height))
            for key, height in heights.items()
        }

        def download(request, timeout):
            return io.BytesIO(png_by_tile[_request_tile(request)])

        bounds = (-1, -1, 1, 1)
        with patch("trackbench.backend.elevation.urlopen", side_effect=download) as client:
            source = fetch_elevation(bounds, self.path, max_zoom=1, max_tiles=4)
            self.assertEqual(client.call_count, 4)
        self.assertEqual(source.height(0, 0), 120)
        self.assertEqual(source.height(10, -10), 20)
        self.assertEqual(source.height(-10, 10), 260)
        self.assertEqual(len(source.provenance["tiles"]), 4)
        with patch("trackbench.backend.elevation.urlopen") as client:
            cached = fetch_elevation(bounds, self.path, max_zoom=1, max_tiles=4)
            client.assert_not_called()
        self.assertEqual(cached.provenance, source.provenance)
        self.assertEqual(cached.height(0, 0), source.height(0, 0))

        bad_tile = next(self.path.rglob("0/0.png"))
        bad_tile.write_bytes(b"invalid cache")
        with patch("trackbench.backend.elevation.urlopen", side_effect=download) as client:
            repaired = fetch_elevation(bounds, self.path, max_zoom=1, max_tiles=4)
            self.assertEqual(client.call_count, 1)
        self.assertEqual(repaired.height(0, 0), source.height(0, 0))
        self.assertEqual(len([path for path in self.path.rglob("*") if path.is_file()]), 4)

    def test_antimeridian_and_budget(self):
        png_by_tile = {
            (1, 0, 0): _terrarium_png(lambda x, y: _rgb(40)),
            (1, 1, 0): _terrarium_png(lambda x, y: _rgb(60)),
            (0, 0, 0): _terrarium_png(lambda x, y: _rgb(70)),
        }

        def download(request, timeout):
            return io.BytesIO(png_by_tile[_request_tile(request)])

        bounds = (10, 179.9, 11, -179.9)
        with patch("trackbench.backend.elevation.urlopen", side_effect=download):
            fine = fetch_elevation(bounds, self.path, max_zoom=1, max_tiles=2)
            coarse = fetch_elevation(bounds, self.path, max_zoom=1, max_tiles=1)
        self.assertEqual(fine.provenance["zoom"], 1)
        self.assertEqual(coarse.provenance["zoom"], 0)
        self.assertEqual(fine.height(10.5, 180), 50)
        self.assertEqual(fine.height(10.5, -180), 50)
        self.assertEqual(coarse.height(10.5, 180), 70)
        self.assertIsNone(fine.height(-10, 179.9))

    def test_custom_endpoint_has_separate_cache_namespace(self):
        endpoints = [
            "https://mirror.example/dem/{z}/{x}/{y}.png?token=fixture-a",
            "https://mirror.example/dem/{z}/{x}/{y}.png?token=fixture-b",
        ]
        payloads = [io.BytesIO(_terrarium_png(lambda x, y: _rgb(height))) for height in (40, 50)]
        with patch("trackbench.backend.elevation.urlopen", side_effect=payloads) as client:
            sources = [fetch_elevation((10, 10, 11, 11), self.path, max_zoom=0, endpoint=endpoint)
                       for endpoint in endpoints]
        self.assertEqual(client.call_count, 2)
        self.assertEqual([source.height(10.5, 10.5) for source in sources], [40, 50])
        for source in sources:
            self.assertEqual(source.provenance["endpoint_host"], "mirror.example")
            self.assertNotIn("fixture-", json.dumps(source.provenance))
            self.assertNotIn("attribution_url", source.provenance)

    def test_transparent_png_has_no_height(self):
        bounds = (10, 10, 11, 11)
        rgb = _rgb(173)
        cases = [
            _terrarium_png(lambda x, y: (*rgb, 0), alpha=True),
            _terrarium_png(lambda x, y: rgb, transparency=rgb),
        ]
        for index, png in enumerate(cases):
            with self.subTest(index=index):
                with patch("trackbench.backend.elevation.urlopen", return_value=io.BytesIO(png)):
                    source = fetch_elevation(bounds, self.path / str(index), max_zoom=0)
                self.assertIsNone(source.height(10.5, 10.5))
                self.assertIsNone(source.height(float("nan"), 10.5))

    def test_invalid_network_payloads_are_not_cached(self):
        good = _terrarium_png(lambda x, y: _rgb(50))
        cases = [
            b"not a PNG",
            good[:-1] + bytes([good[-1] ^ 1]),
            good[:-5],
            _terrarium_png(lambda x, y: _rgb(50), width=128),
            good + bytes(1024 * 1024),
        ]
        for index, png in enumerate(cases):
            with self.subTest(index=index):
                with patch("trackbench.backend.elevation.urlopen", return_value=io.BytesIO(png)):
                    with self.assertRaisesRegex(ElevationError, "0/0/0"):
                        fetch_elevation((10, 10, 11, 11), self.path, max_zoom=0)
        failed = HTTPError("https://invalid.example", 404, "missing", {}, None)
        with patch("trackbench.backend.elevation.urlopen", side_effect=failed):
            with self.assertRaisesRegex(ElevationError, "0/0/0"):
                fetch_elevation((10, 10, 11, 11), self.path, max_zoom=0)
        self.assertFalse(list(self.path.rglob("*.png")))

    def test_invalid_requests_fail_without_network(self):
        with patch("trackbench.backend.elevation.urlopen") as client:
            for bounds in [(85, -1, 89, 1), (30, 10, 29, 11), (0, float("nan"), 1, 1)]:
                with self.subTest(bounds=bounds):
                    with self.assertRaises(ElevationError):
                        fetch_elevation(bounds, self.path)
            for settings in [
                {"max_tiles": 0}, {"max_tiles": 129}, {"max_zoom": 16},
                {"endpoint": "file:///{z}/{x}/{y}.png"},
                {"endpoint": "https://example.com/{z}/{x}/{y.__class__}.png"},
            ]:
                with self.subTest(settings=settings):
                    with self.assertRaises(ElevationError):
                        fetch_elevation((10, 10, 11, 11), self.path, **settings)
            client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
