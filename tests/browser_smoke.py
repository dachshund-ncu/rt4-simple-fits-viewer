"""Run the viewer in headless Firefox with a disposable, offline profile."""

import argparse
import base64
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from urllib.request import urlopen


SAMPLES = sorted((Path(__file__).resolve().parents[1] / "sample_data").glob("*.fits"))
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
# Slow validation in the smoke server so loading states can be observed reliably.
SERVER = """
from flask import request
from pathlib import Path
from sys import argv
from time import sleep
from waitress import serve
from rt4_simple_fits_viewer import create_app

app = create_app([Path(path) for path in argv[2:]])

@app.before_request
def observe_upload():
    if request.endpoint == "main.load_fits_file":
        request.files
        sleep(0.7)

serve(app, listen=f"127.0.0.1:{argv[1]}")
"""


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(predicate, description, timeout=15):
    end = monotonic() + timeout
    while monotonic() < end:
        if result := predicate():
            return result
        sleep(0.08)
    raise AssertionError(description)


@contextmanager
def process(args, log, cwd):
    with log.open("wb") as stream:
        child = subprocess.Popen(args, stdout=stream, stderr=subprocess.STDOUT, cwd=cwd)
        try:
            yield
        except Exception:
            print(log.read_text(errors="replace")[-2000:], file=sys.stderr)
            raise
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


class Browser:
    """Small client for Firefox's built-in Marionette browser automation."""

    def __init__(self, channel):
        self.channel = channel
        self.stream = channel.makefile("rb")
        self.sequence = 0
        self.receive()
        self.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})

    def receive(self):
        size = b""
        while (byte := self.stream.read(1)) != b":":
            if not byte:
                raise ConnectionError("Firefox closed its automation socket")
            size += byte
        return json.loads(self.stream.read(int(size)))

    def command(self, name, **parameters):
        self.sequence += 1
        data = json.dumps([0, self.sequence, name, parameters]).encode()
        self.channel.sendall(str(len(data)).encode() + b":" + data)
        _, number, error, response = self.receive()
        assert number == self.sequence
        if error:
            raise RuntimeError(error)
        return response

    def js(self, script, *args):
        return self.command("WebDriver:ExecuteScript", script=script, args=args, sandbox=None)["value"]

    def until(self, script, description):
        return wait_for(lambda: self.js(script), description)

    def element(self, selector):
        return self.command("WebDriver:FindElement", using="css selector", value=selector)["value"][ELEMENT]

    def click(self, selector):
        self.command("WebDriver:ElementClick", id=self.element(selector))

    def files(self, *paths):
        self.command("WebDriver:ElementSendKeys", id=self.element("#fits-input"), text="\n".join(map(str, paths)))

    def theme(self, value):
        self.js("""
            const select = document.querySelector('#theme-select');
            select.value = arguments[0];
            select.dispatchEvent(new Event('change'));
        """, value)
        assert self.js("return document.documentElement.dataset.theme") == value

    def screenshot(self, path):
        if path is not None:
            data = self.command("WebDriver:TakeScreenshot", full=False, hash=False, scroll=False)["value"]
            path.write_bytes(base64.b64decode(data))

    def drop(self, path):
        # Dispatch a browser drop event containing the real FITS bytes.
        self.js("""
            const [name, encoded] = arguments;
            const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
            const transfer = new DataTransfer();
            transfer.items.add(new File([bytes], name, {type: 'application/fits'}));
            document.querySelector('#drop-zone').dispatchEvent(
                new DragEvent('drop', {bubbles: true, cancelable: true, dataTransfer: transfer})
            );
        """, path.name, base64.b64encode(path.read_bytes()).decode())

    def pointer(self, actions):
        self.command("WebDriver:PerformActions", actions=[{
            "type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"},
            "actions": actions,
        }])

    def heatmap_click(self, column=1, channel=1245, button=0):
        point = self.js("""
            const [column, channel] = arguments;
            const chart = document.querySelector('#dynamic-spectrum-chart');
            chart.scrollIntoView({block: 'center'});
            const r = chart.getBoundingClientRect();
            const x = chart._fullLayout.xaxis, y = chart._fullLayout.yaxis;
            return [Math.round(r.x + x._offset + x.d2p(chart.data[0].x[column])),
                    Math.round(r.y + y._offset + y.d2p(chart.data[0].y[channel]))];
        """, column, channel)
        self.pointer([{"type": "pointerMove", "duration": 100, "x": point[0], "y": point[1], "origin": "viewport"}])
        if button == 0:
            self.until(f"return document.querySelector('#dynamic-spectrum-chart')._hoverdata?.[0]?.pointNumber?.[1] === {column}",
                       "Heatmap hover did not reach the requested observation")
        self.pointer([{"type": "pointerDown", "button": button}, {"type": "pointerUp", "button": button}])
        return point


PLOTS_READY = """
return ['spectrum-chart','dynamic-spectrum-chart','light-curve-chart']
    .every(id => !!document.getElementById(id)?.data);
"""


def smoke(browser, url, screenshots, bad_file):
    def screenshot(name):
        browser.screenshot(screenshots / f"{name}.png" if screenshots else None)

    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    assert browser.js("return !!document.querySelector('.welcome')")
    browser.files(*SAMPLES[:2])
    browser.drop(SAMPLES[2])
    assert browser.js("return document.querySelectorAll('#selected-files li').length") == 3
    browser.click("#selected-files li:last-child button")
    assert browser.js("return document.querySelectorAll('#selected-files li').length") == 2
    browser.files(*SAMPLES[2:])
    assert browser.js("return document.querySelectorAll('#selected-files li').length") == 5

    browser.theme("light")
    screenshot("welcome-light")
    browser.theme("dark")
    screenshot("welcome-dark")
    browser.js("""
        const status = document.querySelector('#upload-status');
        const progress = document.querySelector('#upload-progress');
        const observed = [];
        new MutationObserver(() => {
            observed.push([status.textContent, progress.hidden]);
            sessionStorage.setItem('test-upload-states', JSON.stringify(observed));
        }).observe(status, {childList: true});
    """)
    browser.click("#submit-files")
    try:
        browser.until(PLOTS_READY, "Three plots did not render after upload")
    except AssertionError:
        print(browser.js("return [sessionStorage.getItem('test-upload-states'), document.body.innerText]"))
        raise
    assert browser.js("""
        const states = JSON.parse(sessionStorage.getItem('test-upload-states') ?? '[]');
        return states.some(([text, hidden]) => text === 'Validating FITS files…' && hidden);
    """), browser.js("return sessionStorage.getItem('test-upload-states')")
    assert browser.js("return document.documentElement.dataset.theme") == "dark"
    assert browser.js("return performance.getEntriesByType('resource').every(e => new URL(e.name).origin === location.origin)")
    assert browser.js("return Plotly.version") == "3.7.0"
    screenshot("workspace-dark")

    for key in ["spectrum", "light"]:
        browser.click(f"#tab-{key}")
        browser.until(f"""
            const canvas = document.querySelector('#{key}-workspace-chart');
            return canvas.data?.length === 0 && !!canvas.querySelector('svg.main-svg') &&
                   canvas.getClientRects().length > 0;
        """, f"{key} should start as an empty visible canvas")
    browser.click("#tab-dynamic")
    browser.heatmap_click()
    browser.until(f"return document.querySelector('#active-filename-badge').textContent === {json.dumps(SAMPLES[1].name)}",
                  "Heatmap observation did not update the linked spectrum")
    assert_selected_sample(browser, "I", 1)
    browser.js("""
        const map = document.querySelector('#dynamic-spectrum-chart');
        const velocity = map.layout.shapes.find(shape => shape.name === 'selection-crosshair' && shape.xref === 'paper').y0;
        void Plotly.relayout(map, {'yaxis.range': [velocity - 0.4, velocity + 0.4]});
    """)
    browser.until("""
        const map = document.querySelector('#dynamic-spectrum-chart');
        const rect = [...map.querySelectorAll('.shapelayer path[style*="255, 255, 255"]')].at(-1);
        return rect && rect.getBoundingClientRect().height > 10;
    """, "Zoomed selection outline was not visibly aligned with its bin")
    screenshot("parity-selected-sample")

    # Right-click a different column. The menu targets that cell without moving persistent selection.
    browser.heatmap_click(column=2, button=2)
    browser.until("return !document.querySelector('#dynamic-menu').hidden", "Right-click did not open the custom menu")
    assert browser.js("""
        const r = document.querySelector('#dynamic-menu').getBoundingClientRect();
        return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
    """)
    screenshot("parity-context-menu")
    browser.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
    assert browser.js("return document.querySelector('#dynamic-menu').hidden")
    browser.heatmap_click(column=2, button=2)
    browser.click("#tab-dynamic")
    assert browser.js("return document.querySelector('#dynamic-menu').hidden")
    browser.heatmap_click(column=2, button=2)
    browser.click('#dynamic-menu [data-add="spectrum"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Curve added')", "Spectrum add did not finish")
    browser.heatmap_click(column=2, button=2)
    browser.click('#dynamic-menu [data-add="light"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Light Curve View.')", "Light curve add did not finish")
    assert_selected_sample(browser, "I", 1)
    browser.click("#tab-spectrum")
    browser.until(f"""
        const p = document.querySelector('#spectrum-workspace-chart');
        return p.data?.length === 1 && p.data[0].name.includes({json.dumps(SAMPLES[2].name)}) &&
               !!p.querySelector('.scatterlayer path.js-line');
    """, "Added observation did not render independently")
    screenshot("parity-single-spectrum")
    browser.click("#tab-light")
    browser.until("""
        const p = document.querySelector('#light-workspace-chart');
        return p.data?.length === 1 && !!p.querySelector('.scatterlayer path.point');
    """, "Added channel did not render independently")
    screenshot("parity-light-curve")
    browser.click("#tab-dynamic")
    browser.click("#reset-zoom")
    browser.until("return document.querySelector('#dynamic-spectrum-chart').layout.yaxis.autorange",
                  "Reset did not restore the full heatmap")
    browser.heatmap_click(column=3, button=2)
    browser.click('#dynamic-menu [data-add="spectrum"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Single Spectrum View.')",
                  "Second spectrum add did not finish")
    browser.js("void Plotly.relayout(document.querySelector('#dynamic-spectrum-chart'), {'yaxis.range': [-4, 10]})")
    browser.until("return document.querySelector('#spectrum-chart').layout.xaxis.range.join() === '-4,10'", "Zoom was not coordinated")
    browser.js("""
        const pol = document.querySelector('#polarization');
        pol.value = 'V';
        pol.dispatchEvent(new Event('change'));
    """)
    browser.until("return performance.getEntriesByType('resource').some(e => e.name.includes('pol=V')) && !document.querySelector('#dynamic-status').textContent.startsWith('Loading')",
                  "Changing polarization did not complete")
    assert_selected_sample(browser, "V", 1)
    browser.heatmap_click(column=3, channel=1245, button=2)
    browser.click('#dynamic-menu [data-add="spectrum"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Single Spectrum View.')",
                  "Adding the active V polarization did not finish")
    browser.theme("light")
    browser.until("return document.querySelector('#light-curve-chart').layout.paper_bgcolor === '#fff'", "Plots did not adopt light theme")
    assert browser.js("return document.querySelector('#spectrum-chart').layout.xaxis.range.join()") == "-4,10"
    assert browser.js("return document.querySelector('#dynamic-spectrum-chart').layout.yaxis.range.join()") == "-4,10"
    assert browser.js("return document.querySelector('#active-filename-badge').textContent") == SAMPLES[1].name
    calls = browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length")
    browser.click("#tab-properties")
    assert browser.js("return document.querySelector('#header-table-container').textContent.includes('Source name')")
    browser.click("#tab-spectrum")
    browser.until("""
        const g = document.querySelector('#spectrum-workspace-chart');
        return Math.abs(g._fullLayout.width - g.clientWidth) <= 2 && g.clientWidth > 900;
    """, "Single spectrum did not resize to its tab")
    assert browser.js("return document.querySelector('#spectrum-workspace-chart').data.map(trace => trace.name.split(' · ').at(-1)).join()") == "I,I,V"
    browser.click("#spectrum-workspace-tools [data-legend]")
    browser.until("return !document.querySelector('#spectrum-workspace-chart .legend')", "Legend toggle did not hide the legend")
    browser.click("#spectrum-workspace-tools [data-remove]")
    browser.until("return document.querySelector('#spectrum-workspace-chart').data.length === 2", "Remove Last did not remove the last trace")
    browser.click("#spectrum-workspace-tools [data-clear]")
    browser.until("return document.querySelector('#spectrum-workspace-chart').data.length === 0", "Clear did not empty the canvas")
    browser.click("#tab-dynamic")
    assert browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length") == calls
    browser.click("#reset-zoom")
    browser.until("return document.querySelector('#spectrum-chart').layout.xaxis.autorange", "Reset zoom did not restore the full range")
    screenshot("workspace-light")

    before = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart');
        void Plotly.relayout(plot, {dragmode: 'pan'});
        return plot._fullLayout.xaxis.range[0];
    """)
    x, y = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart');
        const r = plot.getBoundingClientRect();
        const {xaxis, yaxis} = plot._fullLayout;
        return [Math.round(r.left + xaxis._offset + xaxis._length / 2),
                Math.round(r.top + yaxis._offset + yaxis._length / 2)];
    """)
    browser.pointer([
        {"type": "pointerMove", "x": x, "y": y, "origin": "viewport"},
        {"type": "pointerDown", "button": 0},
        {"type": "pointerMove", "x": x + 24, "y": y, "duration": 200, "origin": "viewport"},
        {"type": "pointerUp", "button": 0},
    ])
    browser.until(f"return document.querySelector('#dynamic-spectrum-chart')._fullLayout.xaxis.range[0] !== {before}",
                  "A pointer drag in pan mode did not move the time axis")
    assert_selected_sample(browser, "V", 1)

    browser.command("WebDriver:SetWindowRect", width=760, height=900)
    browser.until("""
        const g = document.querySelector('#dynamic-spectrum-chart');
        return document.documentElement.scrollWidth <= window.innerWidth &&
               Math.abs(g._fullLayout.width - g.clientWidth) <= 2;
    """, "Narrow viewport overflowed or did not resize chart")
    assert_selected_sample(browser, "V", 1)

    old = browser.js("return document.querySelector('#viewer').dataset.datasetUrl")
    browser.click("#open-loader")
    browser.drop(bad_file)
    browser.click("#submit-files")
    browser.until("return document.querySelector('#upload-error').textContent.includes('invalid.fits')", "Invalid replacement error missing")
    assert browser.js("return document.querySelector('#viewer').dataset.datasetUrl") == old
    assert browser.js("return document.querySelector('#active-filename-badge').textContent") == SAMPLES[1].name
    browser.click("#selected-files button")
    browser.files(*SAMPLES[3:])
    browser.click("#submit-files")
    browser.until("return document.querySelectorAll('.observation-button').length === 2", "Replacement did not load")
    assert browser.js("return document.querySelector('#viewer').dataset.datasetUrl") != old
    assert browser.js("return document.documentElement.dataset.theme") == "light"
    browser.click("#tab-light")
    browser.until("return document.querySelector('#light-workspace-chart').data?.length === 0",
                  "Dataset replacement must clear added curves")
    browser.click("form[action$='/close_dataset'] button")
    assert browser.js("return !!document.querySelector('.welcome')")
    assert browser.js("return document.documentElement.dataset.theme") == "light"
    print("Firefox passed upload, drop, validation, replacement, themes, plot interactions, responsive layout and offline assets")


def assert_selected_sample(browser, polarization, column):
    browser.until("""
        const map = document.querySelector('#dynamic-spectrum-chart');
        const spectrum = document.querySelector('#spectrum-chart');
        const light = document.querySelector('#light-curve-chart');
        const outline = map.layout.shapes?.find(s => s.name === 'selected-cell');
        if (!outline) return false;
        const edges = map.calcdata[0][0];
        const channel = edges.y.indexOf(outline.y0);
        const intensity = map.data[0].z[channel]?.[COLUMN];
        const v = map.data[0].y[channel];
        const x = map.data[0].x[COLUMN];
        const pink = plot => {
            const marker = plot.querySelector('.scatterlayer path.point[style*="255, 83, 172"]');
            return marker && marker.getBoundingClientRect().width > 0;
        };
        return spectrum.data?.length === 2 && light.data?.length === 2 &&
               spectrum.data[0].name === 'POLARIZATION' && light.data[0].name === 'POLARIZATION' &&
               spectrum.data[1].x[0] === v && light.data[1].x[0] === x &&
               spectrum.data[1].y[0] === intensity && light.data[1].y[0] === intensity &&
               spectrum.data[0].y[channel] === intensity && light.data[0].y[COLUMN] === intensity &&
               outline.x0 === edges.x[COLUMN] && outline.x1 === edges.x[COLUMN + 1] &&
               outline.y1 === edges.y[channel + 1] &&
               map.querySelectorAll('.shapelayer path[style*="255, 255, 255"]').length === 3 &&
               pink(spectrum) && pink(light);
    """.replace("COLUMN", str(column)).replace("POLARIZATION", polarization),
        "Both drawn markers and the drawn cell outline must identify the exact selected sample")


def smoke_object_labels(browser, alias):
    browser.files(SAMPLES[0], alias)
    browser.click("#submit-files")
    browser.until(PLOTS_READY, "Plots did not render for the mixed OBJECT series")
    browser.until("""
        return [
            ['dynamic-spectrum-chart', 'dynamic-status'],
            ['light-curve-chart', 'light-status'],
        ].every(([chart, status]) => {
            const plot = document.getElementById(chart);
            const warning = document.getElementById(status);
            return plot.getClientRects().length > 0 && plot.data[0].x.length === 2 &&
                   warning.getClientRects().length > 0 &&
                   warning.textContent.includes('FITS OBJECT labels differ');
        });
    """, "Both joint plots must render with a visible OBJECT warning")
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    for column, channel in [(0, 0), (1, 2047)]:
        browser.js("""
            const plot = document.querySelector('#dynamic-spectrum-chart');
            const channel = arguments[0];
            const y = plot.data[0].y;
            const v = y[channel];
            const dv = y[1] - y[0];
            void Plotly.relayout(plot, {'yaxis.range': [v - 3*dv, v + 3*dv]});
        """, channel)
        browser.until("""
            const p = document.querySelector('#dynamic-spectrum-chart');
            return Math.abs(p.layout.yaxis.range[1] - p.layout.yaxis.range[0]) < 1;
        """, "Edge channel zoom did not settle")
        browser.heatmap_click(column=column, channel=channel)
        browser.until(f"return document.querySelector('#channel-readout').textContent.startsWith('Channel {channel + 1} ·')",
                      "Clicked edge channel was not selected")
        assert_selected_sample(browser, "I", column)
        assert browser.js("return document.querySelector('#dynamic-spectrum-chart').data[0].x.join()") == "1,2"
    browser.click("form[action$='/close_dataset'] button")
    print("Firefox rendered the dynamic spectrum and light curve with different OBJECT labels and a visible warning")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable, help="Python with the viewer installed")
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    screenshots = args.screenshots.resolve() if args.screenshots else None
    if screenshots:
        screenshots.mkdir(parents=True, exist_ok=True)

    http_port, browser_port = free_port(), free_port()
    url = f"http://127.0.0.1:{http_port}/"
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        profile = root / "profile"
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
        bad = root / "invalid.fits"
        bad.write_bytes(b"not FITS")
        alias = root / "historical-alias.fits"
        subprocess.run([args.python, "-c", """
from astropy.io import fits
from sys import argv
with fits.open(argv[1]) as hdus:
    hdus[1].header["OBJECT"] = "historical alias"
    hdus.writeto(argv[2])
""", str(SAMPLES[0]), str(alias)], check=True)
        with process([args.python, "-c", SERVER, str(http_port)], root / "server.log", root):
            with process([args.firefox, "--headless", "--no-remote", "--profile", str(profile), "--marionette", "about:blank"],
                         root / "firefox.log", root):
                def connect():
                    try:
                        with urlopen(url, timeout=0.5):
                            return socket.create_connection(("127.0.0.1", browser_port), timeout=0.5)
                    except OSError:
                        return None

                with wait_for(connect, "Firefox or the viewer failed to start") as channel:
                    channel.settimeout(45)
                    browser = Browser(channel)
                    smoke(browser, url, screenshots, bad)
                    smoke_object_labels(browser, alias)
                    browser.command("WebDriver:DeleteSession")

        # A separate seed server exercises the CLI-equivalent initial FITS path.
        with process([args.python, "-c", SERVER, str(http_port), str(SAMPLES[0])], root / "seed.log", root):
            def seed_page():
                try:
                    with urlopen(url, timeout=0.5) as response:
                        return response.read()
                except OSError:
                    return None

            page = wait_for(seed_page, "CLI seed viewer failed to start")
            assert b"data-dataset-url=\"/api/datasets/" in page
            assert b'class="welcome"' not in page


if __name__ == "__main__":
    main()
