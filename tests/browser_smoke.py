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

    def heatmap_click(self):
        point = self.js("""
            const chart = document.querySelector('#dynamic-spectrum-chart');
            chart.scrollIntoView({block: 'center'});
            const r = chart.getBoundingClientRect();
            const x = chart._fullLayout.xaxis, y = chart._fullLayout.yaxis;
            return [Math.round(r.x + x._offset + x.d2p(chart.data[0].x[1])),
                    Math.round(r.y + y._offset + y.d2p(chart.data[0].y[1245]))];
        """)
        def pointer(actions):
            self.command("WebDriver:PerformActions", actions=[{
                "type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"},
                "actions": actions,
            }])

        pointer([{"type": "pointerMove", "duration": 100, "x": point[0], "y": point[1], "origin": "viewport"}])
        self.until("return document.querySelector('#dynamic-spectrum-chart')._hoverdata?.[0]?.pointNumber?.[1] === 1",
                   "Heatmap hover did not reach the second observation")
        pointer([{"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}])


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

    browser.heatmap_click()
    browser.until(f"return document.querySelector('#active-filename-badge').textContent === {json.dumps(SAMPLES[1].name)}",
                  "Heatmap observation did not update the linked spectrum")
    browser.until("""
        const map = document.querySelector('#dynamic-spectrum-chart');
        const curve = document.querySelector('#light-curve-chart');
        return map.layout.shapes[0].x0 === curve.layout.shapes[0].x0 &&
               document.querySelector('#channel-readout').textContent.startsWith('Channel ');
    """, "Shared epoch crosshair and channel readout did not update")
    browser.js("void Plotly.relayout(document.querySelector('#dynamic-spectrum-chart'), {'yaxis.range': [-4, 0]})")
    browser.until("return document.querySelector('#spectrum-chart').layout.xaxis.range.join() === '-4,0'", "Zoom was not coordinated")
    browser.js("""
        const pol = document.querySelector('#polarization');
        pol.value = 'V';
        pol.dispatchEvent(new Event('change'));
    """)
    browser.until("return performance.getEntriesByType('resource').some(e => e.name.includes('pol=V')) && !document.querySelector('#dynamic-status').textContent.startsWith('Loading')",
                  "Changing polarization did not complete")
    browser.theme("light")
    browser.until("return document.querySelector('#light-curve-chart').layout.paper_bgcolor === '#fff'", "Plots did not adopt light theme")
    assert browser.js("return document.querySelector('#spectrum-chart').layout.xaxis.range.join()") == "-4,0"
    assert browser.js("return document.querySelector('#dynamic-spectrum-chart').layout.yaxis.range.join()") == "-4,0"
    assert browser.js("return document.querySelector('#active-filename-badge').textContent") == SAMPLES[1].name
    calls = browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length")
    browser.click("#tab-properties")
    assert browser.js("return document.querySelector('#header-table-container').textContent.includes('Source name')")
    browser.click("#tab-spectrum")
    browser.until("""
        const g = document.querySelector('#spectrum-chart');
        return Math.abs(g._fullLayout.width - g.clientWidth) <= 2 && g.clientWidth > 900;
    """, "Single spectrum did not resize to its tab")
    browser.click("#tab-dynamic")
    assert browser.js("return performance.getEntriesByType('resource').filter(e => e.name.includes('/api/')).length") == calls
    browser.click("#reset-zoom")
    browser.until("return document.querySelector('#spectrum-chart').layout.xaxis.autorange", "Reset zoom did not restore the full range")
    screenshot("workspace-light")

    browser.command("WebDriver:SetWindowRect", width=760, height=900)
    browser.until("""
        const g = document.querySelector('#dynamic-spectrum-chart');
        return document.documentElement.scrollWidth <= window.innerWidth &&
               Math.abs(g._fullLayout.width - g.clientWidth) <= 2;
    """, "Narrow viewport overflowed or did not resize chart")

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
    browser.click("form[action$='/close_dataset'] button")
    assert browser.js("return !!document.querySelector('.welcome')")
    assert browser.js("return document.documentElement.dataset.theme") == "light"
    print("Firefox passed upload, drop, validation, replacement, themes, plot interactions, responsive layout and offline assets")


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
