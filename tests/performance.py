"""Measure the RT4 viewer over loopback. Run with the locked viewer environment."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps
from hashlib import sha256
from http.client import HTTPConnection
from importlib.metadata import distribution, version
from itertools import chain
import json
from pathlib import Path
import platform
import re
import shutil
import socket
from struct import unpack_from
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
from time import perf_counter
from urllib.parse import urlencode

from astropy.io import fits
import psutil

from browser_smoke import Browser, SAMPLES, free_port, wait_for

ROOT = Path(__file__).resolve().parents[1]
COUNTS = [5, 512, 1000, 3600, 10000]
CLOCK = perf_counter


def measure(action):
    start = CLOCK()
    result = action()
    return result, round((CLOCK() - start) * 1000, 3)


def fixtures(count, folder):
    if count <= len(SAMPLES):
        return SAMPLES[:count]
    folder.mkdir(exist_ok=True)
    epoch = datetime(2014, 1, 1, 12)
    stride = timedelta(days=12 * 365 / count)
    paths = []
    for i in range(count):
        # Five representative intensity profiles. Irregular cadence with a repeated
        # timestamp every 17th observation. Names and upload order differ from time order.
        index = (i * (count - 1)) % count
        path = folder / f"{index:05d}.fits"
        if not path.exists():
            shutil.copyfile(SAMPLES[index % len(SAMPLES)], path)
            date_index = index - (index > 0 and index % 17 == 0)
            date = epoch + date_index * stride + timedelta(minutes=(date_index % 13) * 7)
            with fits.open(path, mode="update", memmap=False) as hdus:
                hdus[1].header["DATE-OBS"] = date.isoformat(timespec="seconds")
        paths.append(path)
    return paths


def configure_server(port, trace_path, budget):
    started = CLOCK()
    from rt4_simple_fits_viewer import create_app
    from rt4_simple_fits_viewer.api import routes as api
    from rt4_simple_fits_viewer import datasets
    from rt4_simple_fits_viewer.main import routes
    from flask import request, g
    from waitress import serve
    from waitress.buffers import ReadOnlyFileBasedBuffer
    from waitress.channel import HTTPChannel
    from waitress.task import WSGITask

    config = {"RESOURCE_MEMORY_BUDGET": budget}
    app = create_app(config=config)
    trace = trace_path.open("a", buffering=1)
    lock = Lock()
    write = lambda fields: trace.write(json.dumps(fields) + "\n")

    def record(name, start, **fields):
        with lock:
            write(dict(event=name, ms=(CLOCK() - start) * 1000, **fields))

    def timed(module, name, label):
        original = getattr(module, name)

        @wraps(original)
        def wrapper(*args, **kwargs):
            now = CLOCK()
            try:
                return original(*args, **kwargs)
            finally:
                record(label, now, workload=request.headers.get("X-RT4-Benchmark"))
        setattr(module, name, wrapper)

    timed(routes, "parse_upload", "multipart_parse")
    timed(routes, "load_dataset", "dataset_build")
    timed(routes, "replace_revision", "revision_mutation")
    timed(api, "matrix_data", "matrix_compute")
    timed(api, "array_packet", "binary_prepare")
    timed(api, "spectrum_data", "spectrum_compute")
    timed(api, "light_curve_data", "light_compute")
    timed(api, "averaged_spectrum", "average_compute")
    timed(api, "diagnostic_data", "diagnostics_compute")
    timed(api, "integrated_light_curve", "integration_compute")
    timed(api, "scientific_export", "export_generate")
    timed(api, "jsonify", "json_serialize")
    admission = app.extensions["resources"]
    original_begin = admission.begin

    def begin(operation, **cost):
        now = CLOCK()
        try:
            ticket = original_begin(operation, **cost)
        except Exception:
            record("admission", now, operation=operation, admitted=False, estimate=cost,
                   workload=request.headers.get("X-RT4-Benchmark"))
            raise
        record("admission", now, operation=operation, admitted=True, estimate=cost,
               reserved_memory=ticket.memory, reserved_temp=ticket.temp,
               workload=request.headers.get("X-RT4-Benchmark"))
        return ticket

    admission.begin = begin
    original_decode = datasets.FitsSpectrum

    @wraps(original_decode)
    def decode(*args, **kwargs):
        now = CLOCK()
        try:
            return original_decode(*args, **kwargs)
        finally:
            g.decode_ms = getattr(g, "decode_ms", 0) + (CLOCK() - now) * 1000
    datasets.FitsSpectrum = decode

    @app.after_request
    def trace_request(response):
        if request.endpoint == "main.load_fits_file":
            with lock:
                write(dict(event="salsa_decode", ms=getattr(g, "decode_ms", 0),
                           workload=request.headers.get("X-RT4-Benchmark")))
        return response

    original_received = HTTPChannel.received
    original_task = WSGITask.execute
    original_write = HTTPChannel.write_soon

    def write_soon(channel, data):
        if not isinstance(data, ReadOnlyFileBasedBuffer):
            return original_write(channel, data)
        start = CLOCK()
        try:
            return original_write(channel, data)
        finally:
            record("socket_buffer_enqueue", start, workload=getattr(channel, "benchmark_tag", None))

    def receive(channel, data):
        if not channel.requests and channel.request is None:
            channel.benchmark_ingress = CLOCK()
        return original_received(channel, data)

    def serve_task(task):
        start = CLOCK()
        task.channel.benchmark_tag = task.request.headers.get("X_RT4_BENCHMARK")
        if task.request.path == "/load_fits_file":
            record("waitress_ingress_and_queue", getattr(task.channel, "benchmark_ingress", start),
                   workload=task.request.headers.get("X_RT4_BENCHMARK"))
        try:
            return original_task(task)
        finally:
            if task.request.path.startswith("/api/"):
                record("wsgi_handoff", start, workload=task.request.headers.get("X_RT4_BENCHMARK"))
    HTTPChannel.received = receive
    HTTPChannel.write_soon = write_soon
    WSGITask.execute = serve_task

    @app.get("/__benchmark.js")
    def browser_instrumentation():
        return app.response_class(Path(__file__).with_name("performance_browser.js").read_text(),
                                  mimetype="text/javascript")

    @app.after_request
    def browser_page(response):
        if request.endpoint == "main.index" and 'data-dataset-url="/api/' in response.get_data(as_text=True):
            markup = response.get_data(as_text=True)
            marker = '<script defer src="/static/scripts/viewer.js">'
            response.set_data(markup.replace(marker, '<script defer src="/__benchmark.js"></script>' + marker))
        scripts = {
            "color_scale.js": [
                ("        let noise = 0;", "        const rmsStart = performance.now();\n        let noise = 0;"),
                ("        const capacity =", "        record('normalization.rms', rmsStart);\n"
                 "        const allocation = performance.now();\n        const capacity ="),
                ("        let size = 0;", "        record('normalization.allocate', allocation, samples.byteLength);\n"
                 "        const copy = performance.now();\n        let size = 0;"),
                ("        if (!size) return null;", "        record('normalization.copy', copy, size);\n"
                 "        if (!size) return null;"),
                ("        return {noise, percentile: nth(samples, size, size - 1 - Math.floor(size / 1000))};",
                 "        const start = performance.now();\n"
                 "        const percentile = nth(samples, size, size - 1 - Math.floor(size / 1000));\n"
                 "        record('normalization.percentile', start, size);\n        return {noise, percentile};"),
            ],
            "science_arrays.js": [
                ("        if (!(buffer instanceof ArrayBuffer)", "        const decodeStart = performance.now();\n"
                 "        if (!(buffer instanceof ArrayBuffer)"),
                ("        for (const {Type, offset, length, group, pol} of plans) {",
                 "        record('binary.directory', decodeStart, expected.kind);\n"
                 "        const arraysStart = performance.now();\n"
                 "        for (const {Type, offset, length, group, pol} of plans) {"),
                ("        return {...data, dataset_id:",
                 "        record('binary.typed_arrays', arraysStart, expected.kind);\n"
                 "        return {...data, dataset_id:"),
            ],
            "heatmap_gl.js": [
                ("        const uniforms = this.uniforms;", "        const shaderStart = performance.now();\n"
                 "        const uniforms = this.uniforms;"),
                ("        gl.uniform1i(uniforms.stops, color.palette.length);",
                 "        gl.uniform1i(uniforms.stops, color.palette.length);\n"
                 "        record('color.shader_state', shaderStart);"),
            ],
        }
        name = request.path.rsplit("/", 1)[-1]
        if request.endpoint == "static" and name in scripts:
            response.direct_passthrough = False
            script = response.get_data(as_text=True)
            for before, after in scripts[name]:
                if before not in script:
                    raise RuntimeError(f"Update benchmark instrumentation for {name}")
                script = script.replace(before, after)
            response.set_data(script)
        return response

    record("startup_import_and_app", started)
    serve(app, listen=f"127.0.0.1:{port}", threads=4, max_request_body_size=2 ** 63)


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""
        self.sequence = 0
        self.workload = "main"

    def request(self, path, *, method="GET", body=None, headers=None, capture=True):
        self.sequence += 1
        connection = HTTPConnection("127.0.0.1", self.port, timeout=180)
        headers = {"Cookie": self.cookie, "Accept-Encoding": "gzip",
                   "X-RT4-Benchmark": f"{self.workload}:{self.sequence}", **(headers or {})}
        start = CLOCK()
        try:
            connection.request(method, path, body=body, headers=headers)
            sent = CLOCK()
            response = connection.getresponse()
            first = CLOCK()
            count, data = 0, []
            while block := response.read(256 * 1024):
                count += len(block)
                if capture or response.status >= 400:
                    data.append(block)
            end = CLOCK()
            if response.getheader("Set-Cookie"):
                self.cookie = response.getheader("Set-Cookie").partition(";")[0]
            stats = dict(status=response.status, ms=(end - start) * 1000, ttfb_ms=(first - start) * 1000,
                         send_ms=(sent - start) * 1000, transfer_ms=(end - first) * 1000,
                         bytes=count, encoding=response.getheader("Content-Encoding"),
                         workload=headers["X-RT4-Benchmark"])
            captured = b"".join(data)
            if response.status >= 400:
                try:
                    stats["error"] = json.loads(captured).get("error")
                except (ValueError, AttributeError):
                    stats["error"] = captured[:2000].decode(errors="replace")
            return captured, stats
        finally:
            connection.close()

    def page(self, expected=True):
        data, _ = self.request("/")
        self.csrf = re.search(rb'name="csrf" value="([^"]*)"', data)[1].decode()
        self.dataset = re.search(rb'data-dataset-url="([^"]*)"', data)[1].decode()
        if not expected:
            assert not self.dataset
        self.revision = self.dataset.rsplit("/", 1)[-1]

    def upload(self, paths):
        boundary = "RT4-fixed-benchmark-boundary"
        marker = f"--{boundary}\r\n"
        parts = [
            f'{marker}Content-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in (("csrf", self.csrf), ("revision", self.revision))
        ]
        headings = [
            (f'{marker}Content-Disposition: form-data; name="fits_spectral_file"; '
             f'filename="{path.name}"\r\nContent-Type: application/fits\r\n\r\n').encode()
            for path in paths
        ]
        end = f"--{boundary}--\r\n".encode()

        def body():
            yield from parts
            for heading, path in zip(headings, paths):
                yield heading
                yield path.read_bytes()
                yield b"\r\n"
            yield end

        length = sum(map(len, chain(parts, headings))) + sum(p.stat().st_size + 2 for p in paths) + len(end)
        _, stats = self.request("/load_fits_file", method="POST", body=body(), headers={
            "Content-Length": str(length), "Accept": "application/json",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        })
        stats["request_bytes"] = length
        return stats

    def close(self):
        return self.request("/close_dataset", method="POST", body=urlencode({
            "csrf": self.csrf, "revision": self.revision,
        }), headers={"Content-Type": "application/x-www-form-urlencoded"})[1]


def open_scratch(pid):
    """Sample allocated blocks in open Waitress and application temporary files on Linux."""
    descriptors = Path(f"/proc/{pid}/fd")
    temp = Path(tempfile.gettempdir()).resolve()
    seen = {}
    try:
        for fd in descriptors.iterdir():
            try:
                if fd.readlink().is_relative_to(temp):
                    stat = fd.stat()
                    seen[stat.st_dev, stat.st_ino] = stat.st_blocks * 512
            except FileNotFoundError:
                continue
        return sum(seen.values())
    except (OSError, AttributeError):
        return None


def memory_point(proc, browser=None):
    main = proc.memory_info().rss
    tree = 0
    if browser:
        for child in [browser, *browser.children(recursive=True)]:
            try:
                tree += child.memory_info().rss
            except psutil.NoSuchProcess:
                pass
    return dict(server_rss=main, browser_tree_rss=tree if browser else None,
                system_available=psutil.virtual_memory().available, server_open_scratch=open_scratch(proc.pid),
                scratch_free=shutil.disk_usage(tempfile.gettempdir()).free)


@contextmanager
def sampling(pid, browser=None):
    stop = Event()
    proc = psutil.Process(pid)
    browser = psutil.Process(browser) if browser else None
    samples = [memory_point(proc, browser)]

    def poll():
        while not stop.wait(.025):
            samples.append(memory_point(proc, browser))

    thread = Thread(target=poll, daemon=True)
    thread.start()
    result = {}
    try:
        yield result
    finally:
        stop.set()
        thread.join()
        samples.append(memory_point(proc, browser))
        result.update(before=samples[0], after=samples[-1],
                      server_peak=max(s["server_rss"] for s in samples),
                      server_scratch_peak=max((s["server_open_scratch"] for s in samples
                                               if s["server_open_scratch"] is not None), default=None),
                      browser_peak=max((s["browser_tree_rss"] or 0) for s in samples) if browser else None,
                      scratch_delta_peak=max(0, samples[0]["scratch_free"] - min(s["scratch_free"] for s in samples)))


def tracked(result, name, pid, action):
    with sampling(pid) as metrics:
        result[name] = action()
    result[name]["memory"] = metrics
    return result[name]


def matrix(client, manifest):
    return client.request(manifest["dynamic_url"] + "?pol=I", capture=False)[1]


def backend(port, pid, paths, count):
    client = Client(port)
    client.page(expected=False)
    result = {}
    upload = tracked(result, "upload", pid, lambda: client.upload(paths))
    if upload["status"] != 200:
        return result
    client.page()
    _, result["manifest"] = client.request(client.dataset)
    manifest = json.loads(client.request(client.dataset)[0])
    observations = manifest["observations"]
    assert len(observations) == count
    spectrum_url = observations[0]["spectrum_url"]
    spectrum, result["spectrum"] = client.request(spectrum_url)
    assert spectrum[:4] == b"RT4B"
    end = 8 + unpack_from("<I", spectrum, 4)[0]
    directory = json.loads(spectrum[8:end])
    axis = next(item for item in directory["arrays"] if item["name"] == "velocity")
    assert axis["dtype"] == "<f8" and axis["shape"][0] > 1245
    velocity = unpack_from("<d", spectrum, (end + 7) // 8 * 8 + axis["offset"] + 1245 * 8)[0]
    _, result["light"] = client.request(manifest["light_curve_url"] + "?" + urlencode({"velocity": velocity}))
    tracked(result, "dynamic", pid, lambda: matrix(client, manifest))
    for label, kind, extension, ids in (
        ("txt", "spectrum-preview", "txt", [observations[0]["id"]]),
        ("csv", "light", "csv", [1246]),
        ("zip", "light", "csv", [1246, 1247, 1248]),
    ):
        tracked(result, label, pid, lambda: client.request(
            manifest["export_urls"][kind], method="POST",
            body=json.dumps(dict(format=extension, selection=ids, include_iso=True)),
            headers={"Content-Type": "application/json"}, capture=False)[1])
    tracked(result, "replacement", pid, lambda: client.upload(paths))
    client.page()
    tracked(result, "close", pid, client.close)
    client.page(expected=False)
    return result


def concurrent(port, pid, paths):
    a, b = Client(port), Client(port)
    a.workload, b.workload = "concurrent-a", "concurrent-b"
    a.page(expected=False)
    b.page(expected=False)
    output = {}

    def pair(name, left, right):
        with sampling(pid) as resource, ThreadPoolExecutor(max_workers=2) as pool:
            start = CLOCK()
            results = [pool.submit(call) for call in (left, right)]
            stats = [future.result() for future in results]
            wall = CLOCK() - start
        output[name] = dict(results=stats, ms=wall * 1000, ops_per_second=2 / wall, memory=resource)

    pair("simultaneous_load", lambda: a.upload(paths), lambda: b.upload(paths))
    if any(item["status"] != 200 for item in output["simultaneous_load"]["results"]):
        for client in (a, b):
            client.page()
            if client.dataset:
                client.close()
        return output
    a.page()
    b.page()
    ma, mb = (json.loads(c.request(c.dataset)[0]) for c in (a, b))
    pair("simultaneous_dynamic", lambda: matrix(a, ma), lambda: matrix(b, mb))
    tracked(output, "dynamic_after_contention", pid, lambda: matrix(a, ma))
    pair("export_and_dynamic", lambda: a.request(ma["export_urls"]["light"], method="POST",
         body=json.dumps({"selection": [1246, 1247, 1248], "format": "csv"}),
         headers={"Content-Type": "application/json"}, capture=False)[1], lambda: matrix(b, mb))
    pair("replace_while_viewing", lambda: a.upload(paths), lambda: matrix(b, mb))
    for client in (a, b):
        client.page()
    pair("simultaneous_close", a.close, b.close)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=int, nargs="+", default=COUNTS)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true", help="Reuse completed cases in the output file")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--concurrency-only", action="store_true", help="Run the independent-workspace cases only")
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--memory-budget-mib", type=int)
    parser.add_argument("--server", nargs=3, metavar=("PORT", "TRACE_PATH", "BUDGET"))
    args = parser.parse_args()
    if args.server:
        port, trace, budget = args.server
        configure_server(int(port), Path(trace), int(budget) or None)
        return
    if args.repeat < 1 or any(n < 1 for n in args.counts):
        parser.error("Counts and repetitions must be positive")
    run_suite(args)



WORKSPACE_READY = """
const map = document.querySelector('#dynamic-spectrum-chart')?.scientificPlot;
const spectrum = document.querySelector('#spectrum-chart')?.scientificPlot;
const light = document.querySelector('#light-curve-chart')?.scientificPlot;
return Boolean(map?.frame.rect && map.selectionGeometry() && map.x.length === arguments[0] &&
    map.y.length === 2048 && rt4Benchmark.frames.get('dynamic-spectrum-chart')?.rendering &&
    spectrum?.traces[0]?.connected && rt4Benchmark.frames.get('spectrum-chart')?.rendering &&
    light?.traces[0]?.points && light.traces[0].error && rt4Benchmark.frames.get('light-curve-chart')?.rendering);
"""

def firefox_run(port, server, paths, count, folder, executable, actions=None):
    browser_port = free_port()
    profile = folder / "profile"
    profile.mkdir()
    (profile / "user.js").write_text(f"""
user_pref("marionette.port", {browser_port});
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "127.0.0.1");
user_pref("network.proxy.http_port", 1);
user_pref("network.proxy.ssl", "127.0.0.1");
user_pref("network.proxy.ssl_port", 1);
user_pref("network.proxy.no_proxies_on", "localhost, 127.0.0.1");
user_pref("network.trr.mode", 5);
""")
    # Keep a process handle for independent browser-tree RSS measurements.
    command = [executable, "--headless", "--no-remote", "--profile", str(profile), "--marionette", "about:blank"]
    with (folder / "firefox.log").open("wb") as log, subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as fox:
        try:
            def connect():
                try:
                    return socket.create_connection(("127.0.0.1", browser_port), timeout=.5)
                except OSError:
                    return None

            with wait_for(connect, "Firefox startup", timeout=30) as channel:
                channel.settimeout(180)
                browser = Browser(channel)
                return (actions or browser_actions)(browser, port, server, fox.pid, paths, count)
        finally:
            fox.terminate()
            try:
                fox.wait(timeout=10)
            except subprocess.TimeoutExpired:
                fox.kill()
                fox.wait()


def browser_actions(browser, port, server, fox, paths, count):
    browser.command("WebDriver:Navigate", url=f"http://127.0.0.1:{port}/")
    result = {"actions_ms": {}}
    actions = result["actions_ms"]

    def until(script, label, *args, timeout=90):
        return wait_for(lambda: browser.js(script, *args), label, timeout=timeout)

    # Use the same visual readiness check for initial upload and replacement.
    def upload_ready(paths, label):
        start = CLOCK()
        browser.files(*paths)
        browser.click("#submit-files")
        outcome = until("""
            const error = document.getElementById('upload-error');
            if (error?.textContent && !error.hidden) return {error: error.textContent};
            const plot = document.querySelector('#dynamic-status[data-error], #spectrum-status[data-error], #light-status[data-error]');
            if (plot) return {error: plot.textContent};
            if ((function () { """ + WORKSPACE_READY + """
            }).apply(null, arguments)) return {ok: true};
        """, label, len(paths))
        actions[label] = (CLOCK() - start) * 1000
        if outcome.get("error"):
            raise RuntimeError(outcome["error"])

    def change(selector, value):
        browser.js("""
            const node = document.querySelector(arguments[0]);
            node[node.type === 'checkbox' ? 'checked' : 'value'] = arguments[1];
            node.dispatchEvent(new Event('change', {bubbles: true}));
        """, selector, value)

    def action(label, trigger, check):
        start = CLOCK()
        trigger()
        until(check, label)
        actions[label] = (CLOCK() - start) * 1000

    with sampling(server, fox) as browser_memory:
        try:
            upload_ready(paths, "select_upload_and_render")
            until("return rt4Benchmark.timings.some(x => x.detail === 'dynamic-spectrum-chart' && x.name === 'heatmap.paint')",
                  "initial heatmap paint")
            action("polarization", lambda: change("#polarization", "V"), """
                return rt4Benchmark.frames.get('dynamic-spectrum-chart')?.polarization === 'V' &&
                    rt4Benchmark.frames.get('spectrum-chart')?.name?.endsWith('· V') &&
                    !document.querySelector('#dynamic-status').textContent.includes('Loading');
            """)
            for logarithmic in (True, False):
                action("log" if logarithmic else "linear", lambda: change("#log-colors", logarithmic), """
                    return rt4Benchmark.frames.get('dynamic-spectrum-chart')?.log === """ + str(logarithmic).lower() + """;
                """)
            action("palette", lambda: change("#color-palette", "Thermal"), """
                return rt4Benchmark.frames.get('dynamic-spectrum-chart')?.palette?.join() === '0,0,0,50';
            """)
            result["full_normalization"] = browser.js("""
                const plot = document.getElementById('dynamic-spectrum-chart').scientificPlot;
                const start = rt4Benchmark.timings.length;
                for (let i=0; i<3; i++) rt4Benchmark.stats({columns:[0,plot.x.length-1], channels:[0,2047]});
                return rt4Benchmark.timings.slice(start);
            """)
            action("zoom", lambda: browser.js("""
                const plot = document.getElementById('dynamic-spectrum-chart').scientificPlot;
                const {x,y} = plot;
                const col = Math.min(20, x.length-1);
                window.zoneMark = rt4Benchmark.timings.length;
                plot.frame.setRange({x:[x[0],x[col]], y:[y[1210],y[1280]]}, true);
            """), """
                const marks = rt4Benchmark.timings.slice(window.zoneMark);
                const normalized = marks.findIndex(x => x.name === 'normalization.percentile' && x.detail <= 1600);
                return normalized >= 0 && marks.slice(normalized).some(x => x.name === 'heatmap.paint');
            """)
            result["restricted_normalization"] = browser.js("""
                const plot = document.getElementById('dynamic-spectrum-chart').scientificPlot;
                const region = plot.region();
                const start = rt4Benchmark.timings.length;
                for (let i=0; i<3; i++) rt4Benchmark.stats(region);
                return rt4Benchmark.timings.slice(start);
            """)
            column = min(1, count - 1)
            action("crosshair_and_linked_previews", lambda: browser.heatmap_click(column, 1245, exact=True), """
                const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
                const light = rt4Benchmark.frames.get('light-curve-chart');
                const spectrum = rt4Benchmark.frames.get('spectrum-chart');
                const selected = rt4Benchmark.frames.get('dynamic-spectrum-chart')?.selection;
                const label = document.querySelector('#channel-readout').textContent;
                const shape = map.selectionGeometry();
                return label.startsWith('Channel 1246') && selected?.channel === 1245 &&
                    shape && shape.top < shape.y && shape.bottom > shape.y &&
                    Number.isFinite(light?.marker?.y) && light.marker.y === spectrum?.marker?.y &&
                    map.sample(selected) === light.marker.y &&
                    !['light-status','spectrum-status'].some(id => document.getElementById(id).textContent.includes('Loading'));
            """)
            action("connected", lambda: change("#connect-preview", True), """
                return rt4Benchmark.frames.get('light-curve-chart')?.connected;
            """)
            for kind in ("spectrum", "light"):
                def add():
                    browser.heatmap_click(column, 1245, button=2)
                    browser.click(f"#dynamic-menu [data-add={kind}]")
                    browser.click(f'#viewer [role=tab][data-view="{kind}"]')
                action(kind + "_add", add, f"""
                    return rt4Benchmark.frames.get('{kind}-workspace-chart')?.traces === 1;
                """)
                action(kind + "_remove", lambda: browser.click(f"#{kind}-workspace-tools [data-remove]"), f"""
                    return rt4Benchmark.frames.get('{kind}-workspace-chart')?.traces === 0;
                """)
                browser.click('#viewer [role=tab][data-view="dynamic"]')

            def prepare_pan():
                return browser.command("WebDriver:ExecuteAsyncScript", args=[], sandbox=None, script="""
                    const done = arguments[arguments.length - 1];
                    const p = document.querySelector('#dynamic-spectrum-chart');
                    p.scrollIntoView({block:'center'});
                    p.scientificPlot.frame.setMode('pan');
                    requestAnimationFrame(() => {
                        const frame = p.scientificPlot.frame;
                        window.panRange = frame.range.x[0];
                        const r = p.getBoundingClientRect();
                        const {left, top, right, bottom} = frame.rect;
                        done([Math.round(r.left + (left+right)/2), Math.round(r.top + (top+bottom)/2)]);
                    });
                """)["value"]

            pan_check = """
                return rt4Benchmark.frames.get('dynamic-spectrum-chart')?.x !== window.panRange;
            """
            for attempt in range(2):
                x, y = prepare_pan()
                start = CLOCK()
                browser.pointer([{"type": "pointerMove", "x": x, "y": y},
                                 {"type": "pointerDown", "button": 0},
                                 {"type": "pointerMove", "x": x - 35, "y": y + 15, "duration": 120},
                                 {"type": "pointerUp", "button": 0}])
                try:
                    until(pan_check, "Pointer pan did not move the axis", timeout=5)
                    actions["pan"] = (CLOCK() - start) * 1000
                    break
                except AssertionError as error:
                    result.setdefault("interaction_notes", []).append(str(error))
            if "pan" not in actions:
                action("pan_relayout", lambda: browser.js("""
                    const frame = document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame;
                    const range = frame.range.x;
                    const shift = (range[1] - range[0]) * .1;
                    frame.setRange({x:range.map(x=>x+shift)}, true);
                """), pan_check)
            action("theme", lambda: browser.theme("light"), """
                return document.documentElement.dataset.theme === 'light' &&
                    rt4Benchmark.frames.get('dynamic-spectrum-chart')?.background ===
                        getComputedStyle(document.documentElement).getPropertyValue('--surface').trim();
            """)
            # Verify repeat loading after the comparable actions so a cache miss does not move earlier measurements.
            count_transfers = "return performance.getEntriesByType('resource').filter(e => e.name.includes('dynamic-spectrum')).length"
            transfers = browser.js(count_transfers)
            action("polarization_revisit", lambda: change("#polarization", "I"), """
                return rt4Benchmark.frames.get('dynamic-spectrum-chart')?.polarization === 'I' &&
                    !document.querySelector('#dynamic-status').textContent.includes('Loading');
            """)
            result["polarization_revisit_cached"] = browser.js(count_transfers) == transfers
            result["gpu_fence_ms"] = browser.command("WebDriver:ExecuteAsyncScript", args=[], sandbox=None, script="""
                const done = arguments[arguments.length - 1];
                rt4Benchmark.complete(document.querySelector('#dynamic-spectrum-chart').scientificPlot).then(done);
            """)["value"]
            result["timings"] = browser.js("return rt4Benchmark.timings")
            result["resource_timing"] = browser.js("""
                return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/'))
                    .map(e => ({kind: e.name.split('/').at(-1).split('?')[0], decoded: e.decodedBodySize,
                        encoded: e.encodedBodySize, transfer: e.transferSize, ttfb: e.responseStart-e.requestStart,
                        download: e.responseEnd-e.responseStart}));
            """)
            result["graphics"] = browser.js("""
                const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
                const g = plot.gpu;
                if (!g) return {webgl2:false, renderer:'Canvas 2D', reason:plot.fallbackReason};
                return {webgl2:true, textureSize:g.maxTextureSize, renderer:g.renderer, tiles:g.tiles.length,
                    gpuTimer:!!g.gl.getExtension('EXT_disjoint_timer_query_webgl2'),
                    estimatedWebGLBytes:g.allocatedBytes, intensityTextureBytes:g.textureBytes,
                    float32MaxAbsoluteError:g.conversionError};
            """)
            browser.click("#open-loader")
            replacement = paths[:1] if count > 1 else SAMPLES[:2]
            upload_ready(replacement, "replace_and_render")
            action("close", lambda: browser.js("document.querySelector('form[action=\"/close_dataset\"]').requestSubmit()"), """
                return document.querySelector('#viewer')?.dataset.datasetUrl === '' &&
                    document.querySelector('#welcome')?.hidden === false && !document.querySelector('canvas.plot-graphics');
            """)
        except (AssertionError, ConnectionError, OSError, RuntimeError) as error:
            result["failure"] = str(error)
            if "timings" not in result:
                try:
                    result["timings"] = browser.js("return window.rt4Benchmark?.timings ?? []")
                except (ConnectionError, OSError, RuntimeError):
                    pass
        finally:
            result["memory"] = browser_memory
    return result


@contextmanager
def server_process(port, folder, budget):
    trace = folder / "server.jsonl"
    log_name = folder / "server.log"
    command = [sys.executable, __file__, "--server", str(port), str(trace), str(budget or 0),
               "--output", str(folder / "unused.json")]
    started = CLOCK()
    with log_name.open("wb") as log, subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT) as server:
        try:
            wait_for(lambda: ready(port), "Waitress startup", timeout=30)
            yield server.pid, trace, (CLOCK() - started) * 1000
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def ready(port):
    try:
        return Client(port).request("/")[1]["status"] == 200
    except OSError:
        return False


def environment(args):
    from rt4_simple_fits_viewer import create_app
    from rt4_simple_fits_viewer.resources import hardware_detector
    cpu = platform.processor()
    try:
        cpu = re.search(r"^model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text(), re.M)[1]
    except (OSError, TypeError):
        pass
    sources = [ROOT / "pyproject.toml", ROOT / "uv.lock", Path(__file__),
               Path(__file__).with_name("performance_browser.js"), Path(__file__).with_name("browser_smoke.py")]
    sources.extend(path for path in (ROOT / "src").rglob("*")
                   if path.is_file() and "__pycache__" not in path.parts)
    source_digest = sha256()
    for path in sorted(sources):
        source_digest.update(str(path.relative_to(ROOT)).encode() + b"\0")
        source_digest.update(sha256(path.read_bytes()).digest())
    return dict(
        python=platform.python_version(), os=platform.platform(), cpu_model=cpu,
        os_release=platform.freedesktop_os_release().get("PRETTY_NAME") if sys.platform.startswith("linux") else None,
        hardware=vars(hardware_detector()()), plotly=None, renderer="WebGL2 and Canvas 2D",
        transport="RT4B v1", waitress=version("waitress"),
        firefox=subprocess.check_output([args.firefox, "--version"], text=True).strip() if args.browser else None,
        salsa=json.loads(distribution("ncu-salsa-rt4").read_text("direct_url.json") or "{}"),
        viewer_base=subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        working_tree=subprocess.check_output(["git", "status", "--short"], cwd=ROOT, text=True).splitlines(),
        source_sha256=source_digest.hexdigest(),
        counts=args.counts, browser=args.browser,
        application_config={"waitress_threads": 4, "resource_memory_budget_mib": args.memory_budget_mib,
                            "waitress_max_request_body_size": 2 ** 63,
                            **{key: value for key, value in create_app().config.items()
                               if key.startswith(("RESOURCE_", "FITS_", "WORKSPACE_"))}},
        repetitions=args.repeat, concurrency_only=args.concurrency_only, filesystem="Warm source fixtures and disposable copies. Fresh Waitress per repetition.",
        fixture_names=[p.name for p in SAMPLES],
        fixture_sha256=[sha256(p.read_bytes()).hexdigest() for p in SAMPLES],
    )


def run_suite(args):
    current = environment(args)
    output = {"environment": current, "runs": [], "concurrency": {}}
    if args.resume and args.output.exists():
        output = json.loads(args.output.read_text())
        stable_fields = ("source_sha256", "viewer_base", "fixture_sha256", "python", "os", "cpu_model",
                         "plotly", "waitress", "firefox", "application_config", "counts", "browser",
                         "repetitions", "concurrency_only")
        different = [key for key in stable_fields if current[key] != output["environment"].get(key)]
        if different:
            raise SystemExit("Cannot resume with different benchmark settings: " + ", ".join(different))

    def checkpoint():
        # Replace the output only after the new checkpoint has been written.
        pending = args.output.with_name(args.output.name + ".partial")
        pending.write_text(json.dumps(output, indent=2) + "\n")
        pending.replace(args.output)

    completed = {(run["count"], run["repetition"]) for run in output["runs"]}
    budget = args.memory_budget_mib * 1024 ** 2 if args.memory_budget_mib is not None else None
    with tempfile.TemporaryDirectory(prefix="rt4-performance-") as work:
        root = Path(work)
        for count in (() if args.concurrency_only else args.counts):
            pending = [number for number in range(1, args.repeat + 1) if (count, number) not in completed]
            if not pending:
                continue
            paths = fixtures(count, root / f"fixtures-{count}")
            for repetition in pending:
                print(f"{count} observations, repetition {repetition}", flush=True)
                folder = root / f"{count}-{repetition}"
                folder.mkdir()
                port = free_port()
                with server_process(port, folder, budget) as (pid, trace, startup):
                    run = dict(count=count, repetition=repetition, startup_ms=startup,
                               synthetic=count > len(SAMPLES), channels=2048, source_bytes=sum(p.stat().st_size for p in paths),
                               backend=backend(port, pid, paths, count))
                    if args.browser:
                        run["browser"] = firefox_run(port, pid, paths, count, folder, args.firefox)
                    run["trace"] = [json.loads(line) for line in trace.read_text().splitlines()]
                    output["runs"].append(run)
                    checkpoint()
        if args.concurrency_only or max(args.counts) >= 512:
            pending = [(label, cap) for label, cap in (("normal", budget), ("constrained", 180 * 1024 ** 2))
                       if label not in output["concurrency"]]
            if not pending:
                return
            paths = fixtures(512, root / "fixtures-512")
            for label, cap in pending:
                folder = root / label
                folder.mkdir()
                port = free_port()
                with server_process(port, folder, cap) as (pid, trace, startup):
                    output["concurrency"][label] = concurrent(port, pid, paths)
                    output["concurrency"][label]["trace"] = [json.loads(line) for line in trace.read_text().splitlines()]
                    checkpoint()


if __name__ == "__main__":
    main()
