from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from trackbench.backend.products import export_products
from trackbench.backend.progress import BuildCancelled, Progress, network_wait
from trackbench.geometry import Mesh, TrackModel
from trackbench.studio.jobs import JobResult, Jobs, RequestError, _rename_output
from trackbench.studio.server import make_studio


def completed(jobs, identifier, status, timeout=4):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        snapshot = jobs.get(identifier)
        if snapshot["status"] == status:
            return snapshot
        sleep(.02)
    raise AssertionError(f"Expected {status}, got {jobs.get(identifier)}")


class CancellationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "projects"

    def test_cancelling_running_and_queued_jobs_clears_private_files(self):
        jobs = Jobs(self.output)
        self.addCleanup(jobs.close)
        entered, release, cleaned = Event(), Event(), Event()
        self.addCleanup(release.set)

        def run(directory, progress):
            (directory / "incomplete.obj").write_bytes(b"partial")
            progress.update(38, "正在处理三角面")
            progress.geometry({"roads": {"type": "FeatureCollection", "features": []}})
            entered.set()
            if not release.wait(3):
                raise ValueError("Test did not release the worker")
            progress.check()
            raise AssertionError("Cancelled work continued")

        active = jobs.submit("active", run)
        self.assertTrue(entered.wait(2))
        waiting = jobs.submit("queued import", self.fail, cleanup=cleaned.set)
        visible = jobs.get(active["id"])
        self.assertEqual((visible["progress"], visible["stage"]), (38, "正在处理三角面"))
        self.assertTrue(visible["cancellable"])
        self.assertGreaterEqual(visible["elapsed_s"], 0)
        self.assertFalse((self.output / active["id"]).exists())
        try:
            stopped = jobs.cancel(waiting["id"])
            self.assertEqual(stopped["status"], "cancelled")
            self.assertTrue(cleaned.is_set())
            self.assertEqual(jobs.cancel(active["id"])["status"], "cancelling")
        finally:
            release.set()
        final = completed(jobs, active["id"], "cancelled")
        self.assertEqual(final["files"], [])
        self.assertFalse(final["cancellable"])
        self.assertEqual(jobs.geometry(active["id"]), {})
        self.assertGreater(final["geometry_revision"], visible["geometry_revision"])
        self.assertEqual(jobs.cancel(active["id"])["status"], "cancelled")
        self.assertFalse((self.output / active["id"]).exists())
        self.assertFalse(list(self.output.glob(".trackbench-build-*")))

    def test_cancel_of_pending_transport_returns_before_the_socket_work_unblocks(self):
        jobs = Jobs(self.output)
        self.addCleanup(jobs.close)
        entered, release, abandoned = Event(), Event(), Event()
        self.addCleanup(release.set)

        def transport():
            entered.set()
            release.wait(4)
            abandoned.set()

        def run(directory, progress):
            progress.update(8, "正在等待 DEM")
            network_wait(transport, progress)
            self.fail("Cancelled transport returned to the job")

        job = jobs.submit("network", run)
        self.assertTrue(entered.wait(2))
        at = monotonic()
        self.assertEqual(jobs.cancel(job["id"])["status"], "cancelling")
        try:
            completed(jobs, job["id"], "cancelled", timeout=1.0)
            self.assertLess(monotonic() - at, 1.0)
            self.assertFalse(abandoned.is_set())
        finally:
            release.set()

    def test_committing_keeps_cancellation_and_downloads_closed_until_save(self):
        jobs = Jobs(self.output)
        self.addCleanup(jobs.close)
        entered, allow_save = Event(), Event()
        self.addCleanup(allow_save.set)

        def save(identifier, name, directory, result, request):
            self.assertEqual(request, {"mode": "test"})
            self.assertEqual(result.files["obj"].parent, directory)
            self.assertTrue(result.files["obj"].is_file())
            entered.set()
            allow_save.wait(4)

        def run(directory, progress):
            file = directory / "mesh.obj"
            file.write_bytes(b"complete")
            return JobResult({}, {"obj": file}, None)

        with patch.object(jobs.library, "save", side_effect=save):
            job = jobs.submit("commit", run, request={"mode": "test"})
            self.assertTrue(entered.wait(3))
            try:
                snapshot = jobs.get(job["id"])
                self.assertFalse(snapshot["cancellable"])
                self.assertEqual(snapshot["progress"], 99)
                self.assertEqual(snapshot["files"], [])
                self.assertTrue(jobs.library.scan_lock.locked())
                with self.assertRaises(RequestError) as cancelled:
                    jobs.cancel(job["id"])
                self.assertEqual(cancelled.exception.status, 409)
                with self.assertRaises(RequestError):
                    jobs.output_file(job["id"], "obj")
            finally:
                allow_save.set()
            ready = completed(jobs, job["id"], "ready")
        self.assertEqual(ready["progress"], 100)
        self.assertEqual(jobs.output_file(job["id"], "obj").read_bytes(), b"complete")

    def test_job_publishes_all_files_after_two_transient_windows_locks(self):
        jobs = Jobs(self.output)
        self.addCleanup(jobs.close)
        rename = Path.rename
        attempts = []

        def temporary_lock(source, destination):
            attempts.append(source)
            if len(attempts) <= 2:
                self.assertFalse(destination.exists())
                error = PermissionError("Windows sharing lock")
                error.winerror = 5 if len(attempts) == 1 else 32
                raise error
            return rename(source, destination)

        def build(directory, progress):
            mesh = directory / "mesh.obj"
            mesh.write_bytes(b"finished mesh")
            return JobResult({}, {"obj": mesh}, None)

        with patch.object(Path, "rename", new=temporary_lock):
            job = jobs.submit("retry publish", build)
            completed(jobs, job["id"], "ready")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(jobs.output_file(job["id"], "obj").read_bytes(), b"finished mesh")
        self.assertEqual(jobs.library.get(job["id"])["status"], "ready")

    def test_persistent_windows_lock_is_bounded_and_preserves_staging(self):
        source = self.output.parent / "stage"
        source.mkdir()
        destination = self.output.parent / "publication"
        locked = PermissionError("still locked")
        locked.winerror = 33
        with patch.object(Path, "rename", side_effect=locked) as move, patch("trackbench.studio.jobs.sleep"):
            with self.assertRaises(PermissionError):
                _rename_output(source, destination)
        self.assertGreater(move.call_count, 1)
        self.assertLessEqual(move.call_count, 10)
        self.assertTrue(source.is_dir())
        self.assertFalse(destination.exists())

    def test_studio_api_returns_cancel_status_and_preserves_format_opt_in(self):
        with make_studio(self.output.parent / "cache", self.output) as server:
            online = Thread(target=server.serve_forever, kwargs={"poll_interval": .04}, daemon=True)
            online.start()
            release = Event()

            def request(path, body=None, content_type="application/json"):
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                    method = "GET" if body is None else "POST"
                    payload = body if body is None or isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                    client.request(method, path, payload, {"Content-Type": content_type})
                    reply = client.getresponse()
                    return reply.status, json.load(reply)

            def hold(*args):
                release.wait(4)
                return JobResult({}, {}, None)

            try:
                server.studio.jobs.submit("hold", hold)
                box = [22.5680, 114.188, 22.570, 114.190]
                payload = {"mode": "terrain", "bounds": box, "formats": ["project"]}
                status, queued = request("/api/jobs", payload)
                self.assertEqual(status, 202)
                self.assertEqual(queued["progress"], 0)
                endpoint = "/api/jobs/" + queued["id"]
                self.assertEqual(request(endpoint + "/cancel", {"bad": True})[0], 400)
                status, stopped = request(endpoint + "/cancel", {})
                self.assertEqual((status, stopped["status"]), (200, "cancelled"))
                self.assertFalse(request(endpoint)[1]["cancellable"])
                status, imported = request("/api/import?name=route.csv",
                                           b"lat,lon,alt\n22.563,114.180,120\n22.564,114.181,130\n",
                                           "application/octet-stream")
                self.assertEqual(status, 202)
                self.assertTrue(list(server.studio.upload_dir.rglob("source.csv")))
                _, stopped = request(f"/api/jobs/{imported['id']}/cancel", {})
                self.assertEqual(stopped["status"], "cancelled")
                self.assertEqual(list(server.studio.upload_dir.iterdir()), [])
                release.set()
                status, queued = request("/api/jobs", payload)
                self.assertEqual(status, 202)
                ready = completed(server.studio.jobs, queued["id"], "ready")
                self.assertEqual({item["format"] for item in ready["files"]},
                                 {"project", "metadata", "attribution", "minimap", "poster"})
                self.assertEqual(ready["progress"], 100)
            finally:
                release.set()
                server.shutdown()
                online.join(timeout=3)


class CancellingExporterTests(unittest.TestCase):
    def test_cancellation_during_project_compression_preserves_existing_batch(self):
        point = ((0, 0, 0), (6, 0, 0), (0, 2, 30))
        mesh = Mesh("land", "terrain", point, ((0, 2, 1),), ((0, 1, 0),) * 3, ((0, 0), (1, 0), (1, 1)))
        model = TrackModel("small", "DEM", False, 0., (), (0.,), (mesh,), "DEM")
        with TemporaryDirectory() as directory:
            output = Path(directory)
            first = export_products(model, output, {}, formats=("project",), track_id="same")
            saved = Path(first["project"]["path"])
            before = saved.read_bytes()
            stop = Event()

            def report(percent, stage):
                if "压缩工程" in stage:
                    stop.set()

            with self.assertRaises(BuildCancelled):
                export_products(model, output, {"different": True}, formats=("project",),
                                track_id="same", progress=Progress(report, stop))
            self.assertEqual(saved.read_bytes(), before)
            self.assertFalse(list(output.glob(".trackbench-*")))


if __name__ == "__main__":
    unittest.main()
