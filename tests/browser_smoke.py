"""Run the viewer in headless Firefox with a disposable, offline profile."""

import argparse
import base64
from contextlib import contextmanager
from csv import reader
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from urllib.request import urlopen
from zipfile import ZipFile


SAMPLES = sorted((Path(__file__).resolve().parents[1] / "sample_data").glob("*.fits"))
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
# Slow validation in the smoke server so loading states can be observed reliably.
SERVER = """
from flask import g, request
from pathlib import Path
from sys import argv
from time import sleep
from waitress import serve
from rt4_simple_fits_viewer import create_app
from rt4_simple_fits_viewer.main import routes

constrained = argv[2:3] == ["--constrained"]
config = {"RESOURCE_MEMORY_BUDGET": 1750 * 1024, "RESOURCE_TEMP_BUDGET": 1024 * 1024} if constrained else {}
app = create_app([Path(path) for path in argv[2:] if path != "--constrained"], config)

load_dataset = routes.load_dataset

def observe_upload(*args, **kwargs):
    if request.endpoint == "main.load_fits_file":
        sleep(0.7)
    return load_dataset(*args, **kwargs)

routes.load_dataset = observe_upload

if constrained:
    @app.before_request
    def compete_for_matrix_memory():
        if request.endpoint == "api.dynamic_spectrum" and len(routes.current_revision().dataset.observation_ids) > 1:
            g.competing_science = app.extensions["resources"].begin("science", memory=930 * 1024)

    @app.teardown_request
    def release_competing_memory(_error):
        if reservation := g.pop("competing_science", None):
            reservation.close()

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

    def key(self, key, *, modifiers=(), repeat=1):
        codes = {"Control": "\ue009", "Shift": "\ue008", "Alt": "\ue00a", "Escape": "\ue00c",
                 "Left": "\ue012", "Up": "\ue013", "Right": "\ue014", "Down": "\ue015"}
        pressed = [codes[modifier] for modifier in modifiers]
        value = codes.get(key, key)
        actions = [("keyDown", mod) for mod in pressed] + [("keyDown", value)] * repeat
        actions += [("keyUp", value)] + [("keyUp", mod) for mod in reversed(pressed)]
        self.command("WebDriver:PerformActions", actions=[{
            "type": "key", "id": "keyboard",
            "actions": [{"type": action, "value": key} for action, key in actions],
        }])

    def heatmap_click(self, column=1, channel=1245, button=0, exact=False):
        point = self.js("""
            const [column, channel] = arguments;
            const chart = document.querySelector('#dynamic-spectrum-chart');
            chart.scrollIntoView({block: 'center'});
            const r = chart.getBoundingClientRect();
            const plot = chart.scientificPlot;
            return [Math.round(r.x + plot.frame.x.toPixel(plot.x[column])),
                    Math.round(r.y + plot.frame.y.toPixel(plot.y[channel]))];
        """, column, channel)
        self.pointer([{"type": "pointerMove", "duration": 100, "x": point[0], "y": point[1], "origin": "viewport"}])
        if button == 0:
            self.until(f"""
                const node = document.querySelector('#dynamic-spectrum-chart');
                const plot = node.scientificPlot;
                const rect = node.getBoundingClientRect();
                const cell = plot.hit({{x: {point[0]} - rect.left, y: {point[1]} - rect.top}});
                return !plot.frame.tooltip.hidden && cell?.column === {column} &&
                    (!{json.dumps(exact)} || cell.channel === {channel});
            """, "Heatmap hover did not reach the requested bin")
        self.pointer([{"type": "pointerDown", "button": button}, {"type": "pointerUp", "button": button}])
        return point

    def zoom_channel(self, channel=1245, half_width=20):
        bounds = self.js("""
            const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
            const {y} = p;
            const [channel, halfWidth] = arguments;
            const delta = halfWidth * (y[1] - y[0]);
            const bounds = [y[channel] - delta, y[channel] + delta];
            p.frame.setRange({y: bounds}, true);
            p.frame.draw();
            const limits = p.frame.limits.y;
            const span = bounds[1] - bounds[0];
            if (!limits) return bounds;
            if (span >= limits[1] - limits[0]) return limits;
            if (bounds[0] < limits[0]) return [limits[0], limits[0] + span];
            if (bounds[1] > limits[1]) return [limits[1] - span, limits[1]];
            return bounds;
        """, channel, half_width)
        self.until(f"""
            const range = document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.range.y;
            return {json.dumps(bounds)}.every((value, i) => value === range[i]);
        """, "Channel zoom did not settle")


PLOTS_READY = """
return ['spectrum-chart','dynamic-spectrum-chart','light-curve-chart']
    .every(id => {
        const node = document.getElementById(id);
        const chart = node?.scientificPlot;
        return chart?.frame.rect && !node.hidden && (chart.data || chart.traces.length);
    });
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
    assert browser.js("return !!document.querySelector('#dynamic-spectrum-chart canvas.plot-graphics')")
    screenshot("workspace-dark")

    for key in ["spectrum", "light"]:
        browser.click(f"#tab-{key}")
        browser.until(f"""
            const canvas = document.querySelector('#{key}-workspace-chart');
            return canvas.scientificPlot?.traces.length === 0 && !!canvas.querySelector('canvas.plot-axes') &&
                   canvas.getClientRects().length > 0;
        """, f"{key} should start as an empty visible canvas")
    browser.click("#tab-dynamic")
    browser.zoom_channel()
    assert_color_range(browser)
    browser.heatmap_click()
    browser.until(f"return document.querySelector('#active-filename-badge').textContent === {json.dumps(SAMPLES[1].name)}",
                  "Heatmap observation did not update the linked spectrum")
    assert_selected_sample(browser, "I", 1)
    browser.js("""
        const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const velocity = map.y[map.selection.channel];
        map.frame.setRange({y:[velocity - 0.4, velocity + 0.4]}, true);
    """)
    browser.until("""
        const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const outline = map.selectionGeometry();
        const {scaleX, scaleY, overlayInk} = map.frame;
        const x = Math.floor((outline.left * .7 + outline.right * .3) * scaleX);
        const y = Math.floor(outline.top * scaleY);
        return outline.bottom - outline.top > 10 && overlayInk.getImageData(x, y, 1, 1).data[0] > 170;
    """, "Zoomed selection outline was not visibly aligned with its bin")
    screenshot("parity-selected-sample")

    # Right-click a different column. The menu uses persistent selection, not the clicked cell.
    browser.heatmap_click(column=2, channel=1246, button=2)
    browser.until("return !document.querySelector('#dynamic-menu').hidden", "Right-click did not open the custom menu")
    assert browser.js("""
        const r = document.querySelector('#dynamic-menu').getBoundingClientRect();
        return r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight;
    """)
    screenshot("parity-context-menu")
    browser.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
    assert browser.js("return document.querySelector('#dynamic-menu').hidden")
    browser.heatmap_click(column=2, channel=1246, button=2)
    browser.click("#tab-dynamic")
    assert browser.js("return document.querySelector('#dynamic-menu').hidden")
    browser.heatmap_click(column=2, channel=1246, button=2)
    browser.click('#dynamic-menu [data-add="spectrum"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Curve added')", "Spectrum add did not finish")
    browser.heatmap_click(column=2, channel=1246, button=2)
    browser.click('#dynamic-menu [data-add="light"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Light Curve View.')", "Light curve add did not finish")
    assert_selected_sample(browser, "I", 1)
    browser.click("#tab-spectrum")
    browser.until(f"""
        const p = document.querySelector('#spectrum-workspace-chart').scientificPlot;
        return p.traces.length === 1 && p.traces[0].name.startsWith("[1] ") &&
               p.traces[0].connected && p.frame.canvas.width > 1;
    """, "Added observation did not render independently")
    screenshot("parity-single-spectrum")
    browser.click("#tab-light")
    browser.until("""
        const p = document.querySelector('#light-workspace-chart').scientificPlot;
        return p.traces.length === 1 && p.traces[0].name.startsWith("Channel 1246 ·") && p.traces[0].points && p.frame.canvas.width > 1;
    """, "Added channel did not render independently")
    screenshot("parity-light-curve")
    browser.click("#tab-dynamic")
    browser.click("#reset-zoom")
    browser.until("return !document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.manual.y",
                  "Reset did not restore the full heatmap")
    browser.heatmap_click(column=3, button=2)
    browser.click('#dynamic-menu [data-add="spectrum"]')
    browser.until("return document.querySelector('#workspace-action').textContent.includes('Single Spectrum View.')",
                  "Second spectrum add did not finish")
    browser.js("document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.setRange({y:[-4,10]}, true)")
    browser.until("return document.querySelector('#spectrum-chart').scientificPlot.frame.range.x.join() === '-4,10'", "Zoom was not coordinated")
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
    browser.until("return document.querySelector('#light-curve-chart').scientificPlot.frame.colors.surface === '#fff'", "Plots did not adopt light theme")
    assert browser.js("return document.querySelector('#spectrum-chart').scientificPlot.frame.range.x.join()") == "-4,10"
    assert browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.range.y.join()") == "-4,10"
    assert browser.js("return document.querySelector('#active-filename-badge').textContent") == SAMPLES[1].name
    calls = browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length")
    browser.click("#tab-properties")
    assert browser.js("return document.querySelector('#header-table-container').textContent.includes('Source name')")
    browser.click("#tab-spectrum")
    browser.until("""
        const g = document.querySelector('#spectrum-workspace-chart');
        return Math.abs(g.scientificPlot.frame.width - g.clientWidth) <= 2 && g.clientWidth > 900;
    """, "Single spectrum did not resize to its tab")
    assert browser.js("return document.querySelector('#spectrum-workspace-chart').scientificPlot.traces.map(trace => trace.name.split(' · ').at(-1)).join()") == "I,I,V"
    browser.js("document.querySelector('#spectrum-workspace-chart .plot-legend button').focus()")
    browser.key(" ")
    browser.until("""
        const button = document.activeElement;
        const plot = document.querySelector('#spectrum-workspace-chart').scientificPlot;
        return button.matches('.plot-legend button[aria-pressed=false]') && plot.hidden.has(button.dataset.traceId);
    """, "Keyboard activation did not hide the focused curve")
    browser.key(" ")
    browser.until("return document.activeElement.matches('.plot-legend button[aria-pressed=true]')",
                  "Keyboard activation did not restore the focused curve")
    browser.click("#spectrum-workspace-tools [data-legend]")
    browser.until("return document.querySelector('#spectrum-workspace-chart').scientificPlot.legend.length === 0", "Legend toggle did not hide the legend")
    browser.click("#spectrum-workspace-tools [data-remove]")
    browser.until("return document.querySelector('#spectrum-workspace-chart').scientificPlot.traces.length === 2", "Remove Last did not remove the last trace")
    browser.click("#spectrum-workspace-tools [data-clear]")
    browser.until("return document.querySelector('#spectrum-workspace-chart').scientificPlot.traces.length === 0", "Clear did not empty the canvas")
    browser.click("#tab-dynamic")
    assert browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length") == calls
    browser.click("#reset-zoom")
    browser.until("return !document.querySelector('#spectrum-chart').scientificPlot.frame.manual.x", "Reset zoom did not restore the full range")
    screenshot("workspace-light")

    before = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        plot.frame.zoom(.75, null, ['x']);
        plot.frame.setMode('pan');
        return plot.frame.range.x[0];
    """)
    x, y = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart');
        const r = plot.getBoundingClientRect();
        const {left, top, right, bottom} = plot.scientificPlot.frame.rect;
        return [Math.round(r.left + (left + right) / 2), Math.round(r.top + (top + bottom) / 2)];
    """)
    browser.pointer([
        {"type": "pointerMove", "x": x, "y": y, "origin": "viewport"},
        {"type": "pointerDown", "button": 0},
        {"type": "pointerMove", "x": x + 24, "y": y, "duration": 200, "origin": "viewport"},
        {"type": "pointerUp", "button": 0},
    ])
    browser.until(f"return document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.range.x[0] !== {before}",
                  "A pointer drag in pan mode did not move the time axis")
    assert_color_range(browser)
    assert_selected_sample(browser, "V", 1)

    browser.command("WebDriver:SetWindowRect", width=2560, height=920)
    browser.until("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return plot.frame.width > 1250 && plot.frame.pixelWidth * plot.frame.pixelHeight <= 8_008_192;
    """, "Ultrawide viewport did not resize the chart")
    browser.command("WebDriver:SetWindowRect", width=760, height=900)
    browser.until("""
        const g = document.querySelector('#dynamic-spectrum-chart');
        return document.documentElement.scrollWidth <= window.innerWidth &&
               Math.abs(g.scientificPlot.frame.width - g.clientWidth) <= 2;
    """, "Narrow viewport overflowed or did not resize chart")
    assert_selected_sample(browser, "V", 1)
    browser.command("WebDriver:SetWindowRect", width=500, height=900)
    browser.until("""
        const node = document.getElementById('dynamic-spectrum-chart');
        return innerWidth <= 500 && document.documentElement.scrollWidth <= innerWidth &&
            node.scientificPlot.frame.width === node.clientWidth;
    """, "Phone-width layout overflowed or did not resize the heatmap")
    browser.click("#range-menu summary")
    browser.until("""
        const menu = document.getElementById('range-menu');
        const items = menu.querySelector('div');
        const rect = items.getBoundingClientRect();
        return menu.open && items.style.left && rect.left >= 0 && rect.right <= innerWidth &&
            rect.top >= 0 && rect.bottom <= innerHeight;
    """, "The analysis bounds menu did not fit the narrow viewport")
    screenshot("narrow-analysis-bounds")
    browser.key("Escape")
    assert browser.js("return document.activeElement.matches('#range-menu summary')")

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
    browser.until("return document.querySelector('#light-workspace-chart').scientificPlot?.traces.length === 0",
                  "Dataset replacement must clear added curves")
    browser.click("form[action$='/close_dataset'] button")
    assert browser.js("return !!document.querySelector('.welcome')")
    assert browser.js("return document.documentElement.dataset.theme") == "light"
    print("Firefox passed upload, drop, validation, replacement, themes, plot interactions, responsive layout and offline assets")


def assert_selected_sample(browser, polarization, column):
    browser.until("""
        const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const spectrum = document.querySelector('#spectrum-chart').scientificPlot;
        const light = document.querySelector('#light-curve-chart').scientificPlot;
        const outline = map.selectionGeometry();
        if (!outline || map.selection.column !== COLUMN || map.data.polarization !== 'POLARIZATION') return false;
        const {channel} = map.selection;
        const intensity = map.sample({column:COLUMN, channel});
        const v = map.y[channel];
        const epoch = map.x[COLUMN];
        const pink = plot => {
            const {frame:f, marker} = plot;
            const x = f.x.toPixel(marker.x), y = f.y.toPixel(marker.y);
            if (!f.inside({x, y})) return true;
            const rgb = f.overlayInk.getImageData(Math.floor(x * f.scaleX), Math.floor(y * f.scaleY), 1, 1).data;
            return rgb[0] > 170 && rgb[2] > 100 && rgb[3] > 0;
        };
        return spectrum?.traces.length === 1 && light?.traces.length === 1 &&
               spectrum.traces[0].name.endsWith(' · POLARIZATION') &&
               light.traces[0].name === `Channel ${channel + 1} · ${v.toFixed(3)} km/s` &&
               spectrum.marker?.x === spectrum.traces[0].x[channel] && light.marker?.x === epoch &&
               spectrum.marker.y === intensity && light.marker.y === intensity &&
               spectrum.traces[0].y[channel] === intensity && light.traces[0].y[COLUMN] === intensity &&
               outline.left === map.frame.x.toPixel(map.xEdges[COLUMN]) &&
               outline.right === map.frame.x.toPixel(map.xEdges[COLUMN + 1]) &&
               outline.top === map.frame.y.toPixel(map.yEdges[channel + 1]) &&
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
            return plot.getClientRects().length > 0 && (plot.scientificPlot.data ? plot.scientificPlot.x : plot.scientificPlot.traces[0].x).length === 2 &&
                   warning.getClientRects().length > 0 &&
                   warning.textContent.includes('FITS OBJECT labels differ');
        });
    """, "Both joint plots must render with a visible OBJECT warning")
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    for column, channel in [(0, 0), (1, 2047)]:
        browser.zoom_channel(channel, half_width=3)
        assert_color_range(browser)
        browser.heatmap_click(column=column, channel=channel, exact=True)
        browser.until(f"return document.querySelector('#channel-readout').textContent.startsWith('Channel {channel + 1} ·')",
                      "Clicked edge channel was not selected")
        assert_selected_sample(browser, "I", column)
        assert browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.x.join()") == "1,2"
    browser.click("#connect-preview")
    browser.until("""
        const plot = document.querySelector('#light-curve-chart');
        const line = plot.scientificPlot.traces[0];
        return line.connected && line.points && line.x.join() === '1,2';
    """, "Equal epochs should keep their stable order when connected")
    browser.click("form[action$='/close_dataset'] button")
    print("Firefox rendered the dynamic spectrum and light curve with different OBJECT labels and a visible warning")


def assert_color_range(browser, logarithmic=False):
    browser.until("""
        const logarithmic = arguments[0];
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        if (p.color?.logarithmic !== logarithmic || !p.frame.rect) return false;
        const matrix = p.data.amplitude;
        const stride = p.x.length;
        const intersects = (axis, range) => Array.from(axis.slice(0, -1), (_, index) => index)
            .filter(index => axis[index + 1] > Math.min(...range) && axis[index] < Math.max(...range));
        const columns = intersects(p.xEdges, p.frame.range.x);
        const rows = intersects(p.yEdges, p.frame.range.y);
        const visible = rows.flatMap(row => columns.map(column => matrix[row * stride + column])).filter(Number.isFinite);
        const windows = [...Array.from({length:301}, (_, i) => i + 99),
                         ...Array.from({length:301}, (_, i) => i + 1647)];
        const noises = columns.map(column => Math.sqrt(windows.reduce((sum, row) =>
            sum + matrix[row * stride + column] ** 2, 0) / (windows.length - 1)));
        let lower = logarithmic ? 0.1 : 0;
        let upper = 1;
        if (visible.length) {
            visible.sort((a, b) => a - b);
            lower = 2 * noises.reduce((a, b) => a + b, 0) / columns.length;
            upper = visible[visible.length - 1 - Math.floor(visible.length / 1000)];
            if (logarithmic && lower === 0) lower = upper > 0 ? Math.max(upper / 1000, 1e-280) : 0.1;
            if (upper <= lower) upper = lower + Math.max(lower / 10, 1e-12);
        }
        const {right, top, bottom} = p.frame.rect;
        const colorbar = p.frame.ink.getImageData(Math.floor((right + 12) * p.frame.scaleX),
            Math.floor((top + bottom) / 2 * p.frame.scaleY), 1, 1).data;
        return colorbar[3] === 255 &&
               p.color.bounds.every((value, i) => Math.abs(value - [lower, upper][i]) < 1e-10);
    """.replace("arguments[0]", json.dumps(logarithmic)), "The rendered color range did not match the visible cells")


def download(browser, folder, kind, extension, *, separator=",", include_iso=False):
    before = set(folder.iterdir())
    browser.click(f'[data-export="{kind}"]')
    browser.js("""
        const [extension, separator, includeIso] = arguments;
        const fields = document.querySelector('#export-form').elements;
        fields.format.value = extension;
        fields.format.dispatchEvent(new Event('change'));
        fields.separator.value = separator;
        fields.include_iso.checked = includeIso;
    """, extension, separator, include_iso)
    browser.click("#export-form [type=submit]")
    return wait_for(lambda: next((path for path in set(folder.iterdir()) - before
                                  if path.suffix != ".part" and path.stat().st_size), None),
                    f"{kind} {extension} did not download")


def smoke_phase_1d(browser, downloads, screenshots):
    def screenshot(name):
        browser.screenshot(screenshots / f"{name}.png" if screenshots else None)

    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.files(*SAMPLES)
    browser.click("#submit-files")
    browser.until(PLOTS_READY, "Phase 1D plots did not load")
    edge_cases = browser.js("""
        const probe = document.createElement('script');
        probe.textContent = `
            {
                const row = Array(1000).fill(0);
                row[40] = 9;
                row[67] = 1e5;
                const region = (last) => ({columns: [0, last], channels: [0, 0]});
                const stats = (row, rms) => dynamicColorScale.statistics(
                    Float64Array.from(row, value => value ?? NaN),
                    rms.length ? Float64Array.from(rms) : new Float64Array(row.length), region(row.length - 1));
                document.body.dataset.colorProbe = JSON.stringify([
                    dynamicColorScale.bounds(stats(row, []), false),
                    dynamicColorScale.bounds(stats([null, NaN, Infinity], [1, 2, 3]), true),
                    dynamicColorScale.bounds(stats([0, -4], [0, 0]), true),
                    dynamicColorScale.bounds(stats([2, 2], [1, 1]), false),
                ]);
            }`;
        document.head.append(probe);
        const cases = JSON.parse(document.body.dataset.colorProbe);
        probe.remove();
        return cases;
    """)
    assert edge_cases == [[0, 9], [0.1, 1], [0.1, 0.11000000000000001], [2, 2.2]]
    assert_color_range(browser)
    browser.zoom_channel()
    assert_color_range(browser)
    browser.heatmap_click()
    assert_selected_sample(browser, "I", 1)
    browser.until("""
        const legend = id => document.getElementById(id).scientificPlot.legend.map(item => item.trace.name);
        return legend('spectrum-chart').join() === '[1] 2021-05-07T21:21:02 · I' &&
               legend('light-curve-chart').join() === 'Channel 1246 · 6.729 km/s';
    """, "Compact legends with a single entry were not drawn")
    assert_color_range(browser)

    browser.click('[data-export="light-preview"]')
    browser.key("f", modifiers=["Alt", "Shift"])
    assert browser.js("return document.activeElement.name") == "format"
    browser.js("""
        const format = document.activeElement;
        format.value = 'csv';
        format.dispatchEvent(new Event('change'));
    """)
    browser.key("s", modifiers=["Alt", "Shift"])
    assert browser.js("return document.activeElement.name") == "separator"
    browser.key("i", modifiers=["Alt", "Shift"])
    assert browser.js("return document.querySelector('#export-iso input').checked")
    browser.key("Escape")
    assert browser.js("return !document.querySelector('#export-dialog').open")

    raw_spectrum = download(browser, downloads, "spectrum-preview", "txt")
    assert raw_spectrum.name == "cepa_averaged_over_time_from_2_to_2.txt"
    assert len(raw_spectrum.read_text().splitlines()) == 2055
    raw_light = download(browser, downloads, "light-preview", "csv", separator=";", include_iso=True)
    assert raw_light.name == "cepa_lc_over_channel_1246.csv"
    with raw_light.open() as stream:
        rows = list(reader(stream, delimiter=";"))
    assert rows[0] == ["time_in_isoformat", "MJD", "year", "I", "I_error", "V", "V_error",
                       "LHC", "LHC_error", "RHC", "RHC_error"]
    assert rows[2] == ["2021-05-07T21:21:02", "59341.8896065", "2021.3501427", "-0.0727500", "0.2172871",
                       "0.1733500", "0.2235451", "-0.2461000", "0.2594278", "0.1006000", "0.3564679"]
    api_calls = "return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length"
    calls = browser.js(api_calls)
    browser.js("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const {x, y} = p;
        p.frame.setRange({x:[x[0], x[2]], y:[y[1210], y[1280]]}, true);
    """)
    assert_color_range(browser)
    previous_light = browser.js("""
        const p = document.querySelector('#light-curve-chart').scientificPlot;
        return [[...p.traces[0].x], [...p.traces[0].y], p.frame.range.x];
    """)
    map_zoom = browser.js("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return [p.frame.range.x, p.frame.range.y];
    """)
    browser.click("#connect-preview")
    browser.until("""
        const p = document.querySelector('#light-curve-chart').scientificPlot;
        const [trace] = p.traces;
        return trace.connected && trace.points && trace.error && p.frame.canvas.width > 1;
    """, "Connected preview should draw line segments and markers")
    assert_rms_style(browser)
    assert browser.js("""
        const p = document.querySelector('#light-curve-chart').scientificPlot;
        return [[...p.traces[0].x], [...p.traces[0].y], p.frame.range.x];
    """) == previous_light
    browser.click("#log-colors")
    assert_color_range(browser, True)
    assert browser.js("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return [p.frame.range.x, p.frame.range.y];
    """) == map_zoom
    assert_selected_sample(browser, "I", 1)
    assert browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return plot.color.logarithmic && plot.sample({column:0, channel:0}) === 0 &&
            plot.sample({column:1, channel:1245}) < 0 && plot.color.bounds[0] > 0;
    """)
    point = browser.heatmap_click()
    browser.pointer([{"type": "pointerMove", "x": point[0] + 8, "y": point[1], "origin": "viewport"},
                     {"type": "pointerMove", "x": point[0], "y": point[1], "origin": "viewport"}])
    browser.until("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return !p.frame.tooltip.hidden && p.frame.tooltip.textContent.includes('Intensity: -0.07275');
    """, "Log heatmap hover did not show the native negative sample")
    screenshot("log-connected-previews")
    browser.click('#dynamic-spectrum-chart [data-plot-action="out"]')
    browser.until(f"""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return p.frame.range.x[1] - p.frame.range.x[0] > {map_zoom[0][1] - map_zoom[0][0]};
    """, "The zoom-out control did not expand the viewport")
    assert_color_range(browser, True)
    original_theme = browser.js("return document.documentElement.dataset.theme")
    browser.theme("light" if original_theme == "dark" else "dark")
    preview_background = "#fff" if original_theme == "dark" else "#1c1c1c"
    browser.until(f"""
        return document.querySelector('#light-curve-chart').scientificPlot.frame.colors.surface === '{preview_background}'
    """, "The connected preview did not adopt the theme")
    assert_rms_style(browser)
    assert browser.js(api_calls) == calls
    after_spectrum = download(browser, downloads, "spectrum-preview", "txt")
    after_light = download(browser, downloads, "light-preview", "csv", separator=";", include_iso=True)
    assert after_spectrum.read_bytes() == raw_spectrum.read_bytes()
    assert after_light.read_bytes() == raw_light.read_bytes()
    browser.click("#connect-preview")
    browser.until("""
        const p = document.querySelector('#light-curve-chart').scientificPlot;
        return !p.traces[0].connected && p.traces[0].points && p.traces[0].error;
    """, "Disconnecting the preview should keep the markers")

    browser.js("""
        const select = document.querySelector('#polarization');
        select.value = 'V';
        select.dispatchEvent(new Event('change'));
    """)
    assert_selected_sample(browser, "V", 1)
    assert_color_range(browser, True)
    browser.click("#log-colors")
    assert_color_range(browser)
    browser.js("""
        const palette = document.querySelector('#color-palette');
        palette.value = 'Thermal';
        palette.dispatchEvent(new Event('change'));
    """)
    browser.until("""
        return document.querySelector('#dynamic-spectrum-chart').scientificPlot.color.palette[0].join() === '0,0,0,50';
    """, "The Thermal palette did not change the renderer")
    browser.js("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const x = p.x.at(-1);
        p.frame.setRange({x:[x+100, x+120]}, true);
    """)
    assert browser.js("""
        const {frame} = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return frame.range.x[1] === frame.defaults.x[1] && frame.range.x[0] >= frame.defaults.x[0];
    """)
    assert_color_range(browser)
    browser.click("#log-colors")
    assert_color_range(browser, True)
    browser.click("#log-colors")
    browser.click("#reset-zoom")
    assert_color_range(browser)
    screenshot("linear-thermal")

    browser.heatmap_click(column=0, button=2)
    browser.key("Right")
    assert_selected_sample(browser, "V", 1)
    browser.key("Escape")
    assert browser.js("return document.querySelector('#dynamic-menu').hidden")
    browser.key("Right")
    assert_selected_sample(browser, "V", 2)
    browser.key("Right", repeat=2)
    assert_selected_sample(browser, "V", 4)
    browser.key("Right")
    assert_selected_sample(browser, "V", 0)
    browser.key("Right", modifiers=["Shift"])
    assert_selected_sample(browser, "V", 0)
    browser.key("Up")
    browser.until("return document.querySelector('#channel-readout').textContent.startsWith('Channel 1247 ·')",
                  "Arrow Up should advance one channel")
    browser.key("d")
    browser.key("g")
    browser.key("l")
    browser.key("p")
    browser.until("""
        const p = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return p.frame.range.x.join() === [p.xEdges[0], p.xEdges[1]].join() &&
               p.frame.range.y.join() === [p.yEdges[1246], p.yEdges[1247]].join();
    """, "Range shortcuts did not zoom to the selected cell")
    assert_scientific_bounds(browser)
    browser.key("Down")
    assert_selected_sample(browser, "V", 0)
    assert browser.js("return document.querySelector('#channel-readout').textContent.startsWith('Channel 1247 ·')")
    browser.key("b")
    browser.until("return !document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.manual.y",
                  "B did not restore the full heat map range")
    assert_color_range(browser)
    browser.click("#open-help")
    browser.until("return document.querySelector('#shortcut-help[open]').textContent.includes('Ctrl+Alt+H')",
                  "Shortcut reference is missing the welcome mapping")
    screenshot("keyboard-shortcuts")
    browser.key("Right")
    browser.key("h", modifiers=["Control", "Alt"])
    assert browser.js("return !document.querySelector('#workspace').hidden")
    assert_selected_sample(browser, "V", 0)
    browser.key("Escape")
    browser.js("""
        const field = document.createElement('input');
        field.id = 'typing-test';
        document.querySelector('#workspace').prepend(field);
        field.focus();
    """)
    browser.key("b")
    browser.key("l")
    browser.key("Right")
    assert browser.js("return document.querySelector('#typing-test').value") == "bl"
    assert_selected_sample(browser, "V", 0)
    browser.js("document.querySelector('#typing-test').remove()")
    browser.key("h", modifiers=["Control", "Alt"])
    browser.until("return !document.querySelector('#welcome').hidden", "Welcome shortcut did not switch screens")
    browser.click("#resume-workspace")
    assert_selected_sample(browser, "V", 0)

    browser.zoom_channel()
    assert_color_range(browser)
    channel_zoom = browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.range.y")
    for column, channel in [(1, 1245), (2, 1246)]:
        browser.heatmap_click(column, channel)
        for kind in ("spectrum", "light"):
            browser.heatmap_click(column, channel, button=2)
            browser.click(f'#dynamic-menu [data-add="{kind}"]')
            name = "Single Spectrum View" if kind == "spectrum" else "Light Curve View"
            browser.until(f"return document.querySelector('#workspace-action').textContent.includes('Curve added to {name}.')",
                          f"{name} did not receive the selected curve")
    assert browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame.range.y") == channel_zoom
    browser.click("#tab-spectrum")
    spectra = browser.js("return document.querySelector('#spectrum-workspace-chart').scientificPlot.traces.map(trace => trace.name)")
    assert [name.split(" ")[0] for name in spectra] == ["[1]", "[2]"], spectra
    files = download(browser, downloads, "spectrum", "csv")
    assert files.name == "spectra.zip", files.name
    with ZipFile(files) as bundle:
        assert bundle.namelist() == [f"{SAMPLES[i].stem}_ascii.csv" for i in (1, 2)]
        assert bundle.read(bundle.namelist()[0]).splitlines()[0].startswith(b"channel,V_lsr (km/s),I,")
    assert_cancel_zoom(browser)
    browser.js("document.querySelector('#tab-spectrum').focus()")
    browser.key("Right")
    browser.until("return document.querySelector('#tab-light').getAttribute('aria-selected') === 'true'",
                  "A focused tab should handle horizontal arrows")
    browser.key("Up")
    assert browser.js("return document.activeElement.id") == "tab-spectrum"
    browser.key("Down")
    assert browser.js("return document.activeElement.id") == "tab-light"
    browser.js("""
        const p = document.querySelector('#light-workspace-chart').scientificPlot;
        const {x} = p.traces[0];
        p.frame.setRange({x:[x[0], x[3]]});
    """)
    light_zoom = browser.js("return document.querySelector('#light-workspace-chart').scientificPlot.frame.range.x")
    browser.click("#light-workspace-tools [data-connect]")
    browser.until("""
        const p = document.querySelector('#light-workspace-chart').scientificPlot;
        return p.traces.length === 2 && p.traces.every(trace => trace.connected && trace.points && trace.error);
    """, "Connected workspace should draw both curves")
    assert browser.js("return document.querySelector('#light-workspace-chart').scientificPlot.frame.range.x") == light_zoom
    browser.theme("dark")
    screenshot("light-curve-workspace")
    files = download(browser, downloads, "light", "txt")
    assert files.name == "light-curves.zip", files.name
    with ZipFile(files) as bundle:
        assert bundle.namelist() == ["cepa_lc_over_channel_1246.txt", "cepa_lc_over_channel_1247.txt"]
        assert len(bundle.read(bundle.namelist()[0]).splitlines()) == 12
    browser.click("#tab-dynamic")
    assert_selected_sample(browser, "V", 2)
    assert not browser.js("return document.querySelector('#connect-preview').checked")
    browser.click("#tab-properties")
    browser.js("""
        document.activeElement.blur();
        const row = document.querySelector('#header-table-container tr');
        const range = document.createRange();
        range.selectNodeContents(row);
        getSelection().removeAllRanges();
        getSelection().addRange(range);
    """)
    browser.key("c", modifiers=["Control"])
    browser.js("""
        const field = document.createElement('textarea');
        field.id = 'paste-test';
        document.querySelector('#header-table-container').prepend(field);
        field.focus();
    """)
    browser.key("v", modifiers=["Control"])
    assert "\t" in browser.js("return document.querySelector('#paste-test').value")
    browser.js("document.querySelector('#paste-test').remove()")
    browser.key("Right")
    assert browser.js("return document.querySelector('#active-filename-badge').textContent") == SAMPLES[2].name
    browser.click("form[action$='/close_dataset'] button")
    print("Firefox passed Phase 1D legends, viewport colors, connected curves, shortcuts and native file downloads")


def assert_rms_style(browser):
    assert browser.js("""
        const plot = document.getElementById('light-curve-chart').scientificPlot;
        const {frame} = plot;
        const {ink} = frame;
        const strokes = [];
        ink.stroke = function () {
            strokes.push(this.globalAlpha);
            return CanvasRenderingContext2D.prototype.stroke.call(this);
        };
        try {
            plot.drawTrace(frame, plot.traces[0]);
        } finally {
            delete ink.stroke;
        }
        return strokes.length === 2 && strokes[0] === 1 && strokes[1] > .4 && strokes[1] < .65 &&
            ink.globalAlpha === 1;
    """), "Connected light curves should draw subdued RMS bars independently of the trace"


def assert_scientific_bounds(browser):
    bounds = "return document.getElementById('scientific-range').textContent"
    selected = browser.js(bounds)
    assert selected == "Epochs 1–1 · Channels 1247–1247"
    assert browser.js("""
        const chart = id => document.getElementById(id).scientificPlot;
        const map = chart('dynamic-spectrum-chart').frame;
        const light = chart('light-curve-chart');
        const scope = light.selection.indices;
        return light.frame.range.x.join() === map.range.x.join() &&
            chart('spectrum-chart').frame.range.x.join() === map.range.y.join() &&
            scope.join() === '0,4' && light.traces[0].x.length === 5 &&
            document.getElementById('average-channels').disabled;
    """)
    browser.js("""
        const node = document.getElementById('dynamic-spectrum-chart');
        const bounds = node.getBoundingClientRect();
        const {left, top, right, bottom} = node.scientificPlot.frame.rect;
        const options = {clientX: bounds.left + (left + right) / 2,
            clientY: bounds.top + (top + bottom) / 2, deltaY: -120, cancelable: true};
        if (!node.dispatchEvent(new WheelEvent('wheel', {...options, ctrlKey: true}))) {
            throw new Error('The plot intercepted browser zoom');
        }
        if (node.dispatchEvent(new WheelEvent('wheel', options))) {
            throw new Error('The plot did not handle wheel zoom');
        }
    """)
    assert browser.js("""
        const map = document.getElementById('dynamic-spectrum-chart').scientificPlot.frame;
        return ['x', 'y'].every(axis => map.range[axis][0] > map.defaults[axis][0] &&
            map.range[axis][1] < map.defaults[axis][1]);
    """)
    assert browser.js(bounds) == selected
    browser.click('#dynamic-spectrum-chart [data-plot-action="reset"]')
    assert browser.js("""
        const chart = id => document.getElementById(id).scientificPlot.frame;
        const map = chart('dynamic-spectrum-chart');
        return ['x', 'y'].every(axis => map.range[axis].join() === map.defaults[axis].join()) &&
            chart('light-curve-chart').range.x.join() === map.range.x.join() &&
            chart('spectrum-chart').range.x.join() === map.range.y.join();
    """)
    assert browser.js(bounds) == "Epochs 1–5 · Channels 1–2048"
    browser.click('#dynamic-spectrum-chart [data-plot-action="zoom"]')
    start, finish = browser.js("""
        const node = document.getElementById('dynamic-spectrum-chart');
        const bounds = node.getBoundingClientRect();
        const {left, top, right, bottom} = node.scientificPlot.frame.rect;
        return [.25, .75].map(fraction => [Math.round(bounds.left + left + fraction * (right - left)),
            Math.round(bounds.top + top + fraction * (bottom - top))]);
    """)
    browser.pointer([
        {"type": "pointerMove", "x": start[0], "y": start[1], "origin": "viewport"},
        {"type": "pointerDown", "button": 0},
        {"type": "pointerMove", "duration": 120, "x": finish[0], "y": finish[1], "origin": "viewport"},
        {"type": "pointerUp", "button": 0},
    ])
    assert browser.js("""
        const chart = id => document.getElementById(id).scientificPlot.frame;
        const map = chart('dynamic-spectrum-chart');
        return ['x', 'y'].every(axis => map.range[axis][0] > map.defaults[axis][0] &&
            map.range[axis][1] < map.defaults[axis][1]) &&
            chart('light-curve-chart').range.x.join() === map.range.x.join() &&
            chart('spectrum-chart').range.x.join() === map.range.y.join();
    """)
    browser.click("#reset-zoom")
    assert browser.js(bounds) == "Epochs 1–5 · Channels 1–2048"
    # Reapply the selected cell bounds for the following keyboard wrap check.
    browser.js("document.getElementById('dynamic-spectrum-chart').focus()")
    for key in ("d", "g", "l", "p"):
        browser.key(key)
    assert browser.js(bounds) == selected


def assert_cancel_zoom(browser):
    p = "document.querySelector('#spectrum-workspace-chart')"
    x, y = browser.js(f"""
        const plot = {p};
        const bounds = plot.getBoundingClientRect();
        const rect = plot.scientificPlot.frame.rect;
        return [Math.round(bounds.left + rect.left + (rect.right - rect.left) / 4),
            Math.round(bounds.top + rect.top + (rect.bottom - rect.top) / 4)];
    """)
    initial = browser.js(f"return {p}.scientificPlot.frame.range.x")
    browser.pointer([
        {"type": "pointerMove", "x": x, "y": y, "origin": "viewport"},
        {"type": "pointerDown", "button": 0},
        {"type": "pointerMove", "x": x + 120, "y": y + 100, "duration": 200, "origin": "viewport"},
    ])
    browser.until(f"return !!{p}.scientificPlot.frame.drag?.moved", "The pointer did not draw a box zoom")
    browser.key("Escape")
    browser.until(f"return !{p}.scientificPlot.frame.drag", "Escape did not cancel the box zoom")
    browser.pointer([{"type": "pointerUp", "button": 0}])
    assert browser.js(f"return {p}.scientificPlot.frame.range.x") == initial


def smoke_resource_errors(browser, url, oversized):
    browser.command("WebDriver:Navigate", url=url)
    browser.files(SAMPLES[0])
    browser.click("#submit-files")
    browser.until(PLOTS_READY, "An admitted initial observation did not render")
    revision = browser.js("return document.getElementById('viewer').dataset.datasetUrl")
    browser.click("#open-loader")
    browser.files(oversized)
    browser.click("#submit-files")
    browser.until("""
        const error = document.querySelector('#upload-error');
        return !error.hidden && error.textContent.includes('temporary storage') &&
            error.textContent.includes('Estimated requirement') &&
            document.querySelector('#upload-status').textContent === '';
    """, "Replacement did not report storage rejection or kept showing validation")
    assert browser.js("return document.getElementById('viewer').dataset.datasetUrl") == revision
    assert browser.js("return !!document.querySelector('#dynamic-spectrum-chart canvas.plot-graphics')")
    browser.click("[data-close-loader]")
    browser.click("#open-loader")
    browser.js("document.querySelectorAll('#selected-files button').forEach(button => button.click())")
    browser.files(*SAMPLES)
    browser.click("#submit-files")
    browser.until("""
        const status = document.querySelector('#dynamic-status');
        const plot = document.querySelector('#dynamic-spectrum-chart');
        return status.dataset.error !== undefined && status.textContent.includes('memory') &&
            status.textContent.includes('Estimated requirement') && plot.hidden &&
            !document.querySelector('#spectrum-chart').hidden && !document.querySelector('#light-curve-chart').hidden;
    """, "Matrix rejection did not settle with a visible resource error and independent previews")
    assert browser.js("return document.getElementById('viewer').dataset.datasetUrl") != revision
    print("Firefox passed resource error feedback and preserved the rendered revision after a rejected replacement")


def smoke_polish(browser, url, root, screenshots):
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    browser.theme("light")
    flag = root / "flagged_obs.dat"
    flag.write_text(SAMPLES[0].name + "\n")
    other = root / "manual.list"
    other.write_text(SAMPLES[1].name + "\n")
    browser.files(*SAMPLES, flag, other)
    assert browser.js("return document.querySelector('#flag-choice').selectedOptions[0].textContent").startswith(flag.name)
    if screenshots:
        browser.screenshot(screenshots / "flag-dialog-light.png")
    browser.click("#flag-cancel")
    assert browser.js("return document.querySelector('#selected-files').children.length") == 0
    browser.files(*SAMPLES, flag, other)
    browser.click("#flag-confirm")
    browser.until("return document.querySelector('#flag-summary').textContent.includes('1 matched/excluded · 4 remaining')",
                  "Flag count did not settle")
    if screenshots:
        browser.screenshot(screenshots / "flags-light.png")
    browser.click("#submit-files")
    browser.until(PLOTS_READY, "Flagged dataset did not open")
    assert browser.js("return document.querySelectorAll('#file-selector-list button').length") == 4
    revision = browser.js("return document.getElementById('viewer').dataset.datasetUrl")
    browser.click("#open-loader")
    browser.files(*SAMPLES, other)
    browser.js("document.querySelector('#flag-choice').value = '0'")
    browser.click("#flag-confirm")
    browser.until("return !document.querySelector('#submit-files').disabled", "Manual flag not ready")
    browser.click("#submit-files")
    browser.until(f"return document.getElementById('viewer').dataset.datasetUrl !== {json.dumps(revision)}", "Replacement did not navigate")
    browser.until(PLOTS_READY, "Manual exclusion did not open")
    assert browser.js("return document.querySelectorAll('#file-selector-list button').length") == 4

    # Real pointer wheel and middle-button drag, starting with Box Zoom.
    map_frame = "document.querySelector('#dynamic-spectrum-chart').scientificPlot.frame"
    for axis in ("x", "y", "both"):
        before = browser.js(f"return {map_frame}.range")
        x, y = browser.js(f"""
            const f = {map_frame}, r = f.node.getBoundingClientRect(), a = f.rect;
            return [Math.round(r.left + ({'"y"' if axis == "y" else '"x"'} === 'y' ? a.left - 10 : (a.left+a.right)/2)),
                    Math.round(r.top + ({'"x"' if axis == "x" else '"y"'} === 'x' ? a.bottom + 10 : (a.top+a.bottom)/2))];
        """)
        browser.command("WebDriver:PerformActions", actions=[{"type": "wheel", "id": "wheel",
            "actions": [{"type": "scroll", "x": x, "y": y, "deltaX": 0, "deltaY": -100, "duration": 100, "origin": "viewport"}]}])
        browser.until(f"return JSON.stringify({map_frame}.range) !== JSON.stringify(arguments[0])".replace("arguments[0]", json.dumps(before)),
                      "Wheel did not zoom")
        after = browser.js(f"return {map_frame}.range")
        for key in ("x", "y"):
            assert (after[key] != before[key]) == (axis in (key, "both")), (axis, before, after)
    browser.click("#reset-zoom")
    browser.zoom_channel()
    point = browser.heatmap_click(1)
    browser.until("return document.querySelector('#active-filename-badge').textContent.length > 0", "Selection missing")
    before = browser.js(f"return {map_frame}.range")
    selection = browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.selection")
    browser.pointer([{"type": "pointerDown", "button": 1}])
    assert browser.js(f"return {map_frame}.node.style.cursor") == "grabbing"
    browser.pointer([{"type": "pointerMove", "x": point[0]+20, "y": point[1]+20, "duration": 100},
                     {"type": "pointerUp", "button": 1}])
    assert browser.js(f"return {map_frame}.range") != before
    assert browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.selection") == selection
    assert browser.js(f"return {map_frame}.node.style.cursor") == "crosshair"
    browser.click("#reset-zoom")
    browser.zoom_channel()
    browser.heatmap_click(1)
    browser.until("return document.querySelector('#spectrum-chart').scientificPlot.marker && document.querySelector('#light-curve-chart').scientificPlot.marker", "Previews missing")
    browser.js("""
        for (const id of ['spectrum-chart','light-curve-chart']) {
            const {frame} = document.getElementById(id).scientificPlot;
            frame.setRange({y: [0, 1]});
        }
    """)
    before = browser.js(f"return {map_frame}.range")
    browser.pointer([{"type": "pointerMove", "x": 10, "y": 10}])
    browser.heatmap_click(1)
    assert browser.js("""
        return ['spectrum-chart','light-curve-chart'].every(id => !document.getElementById(id).scientificPlot.frame.manual.y)
    """)
    assert browser.js(f"return {map_frame}.range") == before
    browser.click("#tab-properties")
    browser.click("#header-table-container td")
    value = browser.js("return document.activeElement.textContent")
    assert browser.js("return document.activeElement.getAttribute('aria-selected')") == "true"
    browser.key("c", modifiers=["Control"])
    browser.js("""
        const field = document.createElement('textarea');
        field.id = 'paste-test'; document.querySelector('#header-table-container').prepend(field); field.focus();
    """)
    browser.key("v", modifiers=["Control"])
    assert browser.js("return document.querySelector('#paste-test').value") == value
    browser.js("document.querySelector('#paste-test').remove()")
    browser.theme("dark")
    if screenshots:
        browser.screenshot(screenshots / "properties-dark.png")
    browser.click("#open-loader")
    browser.files(*SAMPLES)
    browser.drop(flag)
    assert browser.js("return document.querySelector('#flag-choice').value") == "0"
    if screenshots:
        browser.screenshot(screenshots / "flag-dialog-dark.png")
    browser.click("#flag-cancel")
    assert browser.js("return document.querySelector('#selected-files').children.length") == 5
    duplicate = root / "duplicate"
    duplicate.mkdir()
    second = duplicate / flag.name
    second.write_text(SAMPLES[-1].name)
    browser.files(flag, second)
    assert browser.js("return document.querySelector('#flag-choice').value") == ""
    assert "Multiple" in browser.js("return document.querySelector('#flag-note').textContent")
    browser.click("#flag-confirm")
    assert "no exclusions" in browser.js("return document.querySelector('#flag-summary').textContent")
    revision = browser.js("return document.getElementById('viewer').dataset.datasetUrl")
    browser.click("#submit-files")
    browser.until(f"return document.getElementById('viewer').dataset.datasetUrl !== {json.dumps(revision)}", "No-flags replacement did not navigate")
    browser.until(PLOTS_READY, "No-flags replacement did not open")
    assert browser.js("return document.querySelectorAll('#file-selector-list button').length") == 5
    print("Firefox passed flag picker, exclusion counts, replacement, axis wheel, middle pan, repeated-click refit and cell clipboard.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable, help="Python with the viewer installed")
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--polish-only", action="store_true")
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
        downloads = root / "downloads"
        downloads.mkdir()
        (profile / "user.js").write_text(f"""
user_pref("marionette.port", {browser_port});
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "127.0.0.1");
user_pref("network.proxy.http_port", 1);
user_pref("network.proxy.ssl", "127.0.0.1");
user_pref("network.proxy.ssl_port", 1);
user_pref("network.proxy.no_proxies_on", "localhost, 127.0.0.1");
user_pref("network.trr.mode", 5);
user_pref("browser.download.folderList", 2);
user_pref("browser.download.dir", {json.dumps(str(downloads))});
user_pref("browser.download.useDownloadDir", true);
user_pref("browser.helperApps.neverAsk.saveToDisk", "text/plain,text/csv,application/zip");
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
                    if args.polish_only:
                        smoke_polish(browser, url, root, screenshots)
                        browser.command("WebDriver:DeleteSession")
                        return
                    smoke(browser, url, screenshots, bad)
                    smoke_object_labels(browser, alias)
                    smoke_phase_1d(browser, downloads, screenshots)
                    constrained_port = free_port()
                    oversized = root / "oversized.fits"
                    with oversized.open("wb") as file:
                        file.truncate(2 * 1024 * 1024)
                    with process([args.python, "-c", SERVER, str(constrained_port), "--constrained"],
                                 root / "constrained.log", root):
                        constrained_url = f"http://127.0.0.1:{constrained_port}/"
                        def server_ready():
                            try:
                                with urlopen(constrained_url, timeout=.5):
                                    return True
                            except OSError:
                                return False
                        wait_for(server_ready, "Constrained Waitress failed to start")
                        smoke_resource_errors(browser, constrained_url, oversized)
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
            assert b'id="welcome" hidden' in page


if __name__ == "__main__":
    main()
