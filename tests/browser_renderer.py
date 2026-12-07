"""Verify scientific canvas pixels and WebGL lifecycle in offline Firefox."""

import argparse
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory

from ncu_salsa_rt4 import FitsSpectrum

from browser_smoke import Browser, SAMPLES, SERVER, free_port, process, wait_for


ROOT = Path(__file__).resolve().parents[1]


def verify(browser, url, screenshots, expected_ratio=None, require_webgl=True):
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    browser.until("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return plot?.data && plot.selectionGeometry() && !plot.frame.node.hidden;
    """, "Dynamic spectrum did not render")
    active = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const {x, y} = plot.selectionGeometry();
        return {hit: plot.hit({x, y}), selected: plot.selection, graphics: plot.frame.node.dataset.graphics,
            fallback: plot.fallbackReason, types: [plot.data.amplitude, plot.data.mjd, plot.data.velocity]
                .map(array => array.constructor.name), ratio: devicePixelRatio,
            cssWidth: plot.frame.width, storedWidth: plot.frame.pixelWidth};
    """)
    assert active["hit"] == active["selected"] and active["selected"]["column"] == 0, active
    assert active["types"] == ["Float32Array", "Float64Array", "Float64Array"], active
    assert active["graphics"] == ("webgl2" if require_webgl else "canvas2d"), active
    if expected_ratio is not None:
        assert active["ratio"] == expected_ratio, active
        assert abs(active["storedWidth"] - expected_ratio * active["cssWidth"]) <= 1, active
    browser.until("""
        return ['spectrum-chart', 'light-curve-chart'].every(id =>
            document.getElementById(id).scientificPlot?.marker?.y !== null &&
            document.getElementById(id).scientificPlot?.traces?.length === 1);
    """, "Linked Canvas 2D previews did not render")
    previews = browser.js("""
        const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const spectrum = document.querySelector('#spectrum-chart').scientificPlot;
        const light = document.querySelector('#light-curve-chart').scientificPlot;
        const selected = map.selection;
        const value = map.sample(selected);
        const spectra = spectrum.traces[0], flux = light.traces[0];
        function marker(plot) {
            const {frame:f} = plot;
            f.draw();
            return [...f.overlayInk.getImageData(
                Math.floor(f.x.toPixel(plot.marker.x) * f.scaleX),
                Math.floor(f.y.toPixel(plot.marker.y) * f.scaleY), 1, 1).data];
        }
        return {names: [spectra.name, flux.name], spectrum: marker(spectrum), light: marker(light),
            exact: spectrum.marker.x === spectra.x[selected.channel] && light.marker.x === flux.x[selected.column] &&
                spectrum.marker.y === value && light.marker.y === value && Number.isFinite(flux.error[selected.column]),
            pointsOnly: flux.points && !flux.connected};
    """)
    assert previews["exact"] and previews["pointsOnly"], previews
    assert previews["names"][0].startswith("[0] ") and previews["names"][0].endswith(" · I"), previews
    assert previews["names"][1].startswith("Channel 1025 · "), previews
    assert previews["spectrum"] == previews["light"] == [255, 83, 172, 255], previews
    browser.click("#connect-preview")
    assert browser.js("return document.querySelector('#light-curve-chart').scientificPlot.traces[0].connected")
    if screenshots:
        browser.screenshot(screenshots / "dynamic-webgl2.png")

    if not require_webgl:
        assert browser.js("""
            const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
            return plot.image?.data.some((value, i) => i % 4 === 3 && value === 255) && !plot.gpu;
        """)
        print("Canvas fallback and linked previews passed with WebGL disabled.")
        return

    outcome = browser.js("""
        const node = document.createElement('div');
        node.className = 'scientific-plot';
        node.style.cssText = 'position:fixed;top:0;left:0;width:800px;height:420px;z-index:90';
        document.body.append(node);
        const live = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const plot = new live.constructor(node, {tileLimit:2, amplitudeLabel:() => 'Amplitude (Jy)'});
        const Type = live.data.mjd.constructor;
        const mjd = new Type([59555, 59556, 59562, 59590]);
        const velocity = new Type([-2, -1, 0, 1, 2]);
        const amplitude = live.data.amplitude.constructor.from({length:20}, (_, i) => i);
        amplitude[0] = -2;
        amplitude[6] = NaN;
        plot.setData({amplitude, mjd, velocity}, mjd, {});
        plot.color = {palette: [[0, 0, 0, 0], [1, 255, 255, 255]], logarithmic:false, bounds:[0, 20]};
        plot.frame.draw();
        const gpu = plot.gpu;
        const before = gpu?.tiles.map(tile => tile.texture);
        function pixel(column, channel) {
            const frame = plot.frame;
            const x = frame.x.toPixel(mjd[column]);
            const y = frame.y.toPixel(velocity[channel]);
            const rgba = new Uint8Array(4);
            gpu.gl.readPixels(Math.floor(x * frame.scaleX),
                frame.pixelHeight - 1 - Math.floor(y * frame.scaleY),
                1, 1, gpu.gl.RGBA, gpu.gl.UNSIGNED_BYTE, rgba);
            const hit = plot.hit({x, y});
            return {rgba:[...rgba], hit};
        }
        const linear = gpu && [pixel(0, 0), pixel(1, 1), pixel(2, 1), pixel(2, 2), pixel(3, 4)];
        plot.color = {palette: [[0, 0, 0, 50], [1, 255, 255, 255]], logarithmic:true, bounds:[1, 20]};
        plot.frame.full = true;
        plot.frame.draw();
        const log = gpu && [pixel(0, 0), pixel(2, 1)];
        const probe = document.createElement('script');
        probe.textContent = 'document.body.dataset.paletteProbe = JSON.stringify(dynamicColorScale.palettes)';
        document.head.append(probe);
        const palettes = JSON.parse(document.body.dataset.paletteProbe);
        delete document.body.dataset.paletteProbe;
        probe.remove();
        const colors = {};
        for (const [name, palette] of Object.entries(palettes)) {
            plot.color = {palette, logarithmic:false, bounds:[0, 20]};
            plot.frame.full = true;
            plot.frame.draw();
            colors[name] = {stops:palette, low:pixel(0, 0).rgba, midpoint:pixel(2, 2).rgba};
        }
        const result = {
            linear, log, colors, tiles:before?.length, renderer:gpu?.renderer, fallback:plot.fallbackReason,
            sameTextures:gpu?.tiles.every((tile, i) => tile.texture === before[i]),
        };
        const precise = new Type(amplitude);
        precise[10] += 2 ** -36;
        plot.setData({amplitude:precise, mjd, velocity}, mjd, {});
        plot.frame.draw();
        result.float64 = {native:plot.sample({column:2, channel:2}), error:gpu.conversionError};
        plot.dispose();
        node.remove();
        return result;
    """)
    assert outcome["tiles"] == 6 and outcome["sameTextures"], outcome
    for cell, (column, channel, value) in zip(outcome["linear"], [
        (0, 0, 0), (1, 1, 5), (2, 1, None), (2, 2, 10), (3, 4, 19),
    ]):
        assert cell["hit"] == {"column": column, "channel": channel}, outcome
        if value is None:
            assert cell["rgba"] == [0, 0, 0, 0], outcome
        else:
            assert all(abs(component - value * 255 / 20) <= 1 for component in cell["rgba"][:3]), outcome
            assert cell["rgba"][3] == 255, outcome
    assert [cell["rgba"] for cell in outcome["log"]] == [[0, 0, 50, 255], [0, 0, 0, 0]], outcome
    assert set(outcome["colors"]) == {"Jet", "Grayscale", "Thermal", "Polar", "Hot", "Cold"}
    for data in outcome["colors"].values():
        stops = data["stops"]
        end = next(i for i, stop in enumerate(stops) if stop[0] >= 0.5)
        lower, upper = stops[end - 1], stops[end]
        fraction = (0.5 - lower[0]) / (upper[0] - lower[0])
        assert data["low"] == [*stops[0][1:], 255]
        for i, value in enumerate(data["midpoint"][:3], 1):
            assert abs(value - (lower[i] + fraction * (upper[i] - lower[i]))) <= 1, data
    assert outcome["float64"] == {"native": 10 + 2 ** -36, "error": 2 ** -36}, outcome
    print(f"WebGL2 pixels, both tiling axes, native hit testing and linked Canvas previews passed ({outcome['renderer']}).")
    verify_line_gaps(browser)

    browser.click("#tab-spectrum")
    assert browser.js("return document.querySelector('#spectrum-workspace-chart').scientificPlot.traces.length") == 0
    browser.click("#tab-light")
    assert browser.js("return document.querySelector('#light-workspace-chart').scientificPlot.traces.length") == 0
    browser.click("#tab-dynamic")
    selected = browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.selection")
    for kind in ("spectrum", "light"):
        x, y = browser.js("""
            const node = document.querySelector('#dynamic-spectrum-chart');
            const plot = node.scientificPlot;
            const frame = plot.frame;
            frame.setRange({y:[plot.y[1200], plot.y[1280]]}, true);
            frame.draw();
            const rect = node.getBoundingClientRect();
            return [Math.round(rect.left + frame.x.toPixel(plot.x[2])),
                    Math.round(rect.top + frame.y.toPixel(plot.y[1245]))];
        """)
        browser.pointer([{"type": "pointerMove", "x": x, "y": y},
                         {"type": "pointerDown", "button": 2}, {"type": "pointerUp", "button": 2}])
        browser.click(f"#dynamic-menu [data-add={kind}]")
        browser.until("return document.querySelector('#workspace-action').textContent.startsWith('Curve added')",
                      "Context menu did not add the binary curve")
        assert browser.js("return document.querySelector('#dynamic-spectrum-chart').scientificPlot.selection") == selected
        browser.click(f"#tab-{kind}")
        details = browser.js("""
            const plot = document.getElementById(arguments[0]).scientificPlot;
            const [trace] = plot.traces;
            return {name: trace.name, legend: plot.showLegend, count: plot.traces.length,
                error: Boolean(trace.error), first: trace.x[0], last: trace.x.at(-1)};
        """, f"{kind}-workspace-chart")
        assert details["count"] == 1 and details["legend"] and details["first"] < details["last"], details
        assert details["error"] == (kind == "light"), details
        expected = (f"{SAMPLES[2].name} · I" if kind == "spectrum" else
                    f"Channel 1246 · {FitsSpectrum(str(SAMPLES[0])).velocity_table[1245]:.4f} km/s · I")
        assert details["name"] == expected, details
        browser.click(f"#{kind}-workspace-tools [data-legend]")
        assert not browser.js("return document.getElementById(arguments[0]).scientificPlot.showLegend",
                              f"{kind}-workspace-chart")
        browser.click(f"#{kind}-workspace-tools [data-remove]")
        assert browser.js("return document.getElementById(arguments[0]).scientificPlot.traces.length",
                          f"{kind}-workspace-chart") == 0
        browser.click("#tab-dynamic")
    print("Both Canvas workspaces passed empty-view, context addition, legend and removal checks.")
    verify_lifecycle(browser)


def verify_line_gaps(browser):
    observed = browser.js("""
        const live = document.querySelector('#light-curve-chart').scientificPlot;
        const node = document.createElement('div');
        node.className = 'scientific-plot';
        node.style.cssText = 'position:fixed;top:0;left:0;width:660px;height:340px;z-index:90';
        document.body.append(node);
        const plot = new live.constructor(node);
        plot.setData([{id:'gap', name:'gap', connected:true, points:true, color:'#ff00aa',
            x:[0,1,2,3,4], y:[0,0,NaN,0,0], error:[0.3,0.3,NaN,0.3,0.3]}], {}, false);
        plot.frame.setRange({x:[-0.5, 4.5], y:[-1, 1]});
        plot.frame.draw();
        const frame = plot.frame;
        frame.ink.clearRect(0, 0, frame.width, frame.height);
        plot.drawTrace(frame, plot.traces[0]);
        const opacity = (x, y) => {
            const pixels = frame.ink.getImageData(Math.floor(frame.x.toPixel(x) * frame.scaleX) - 1,
                Math.floor(frame.y.toPixel(y) * frame.scaleY) - 1, 3, 3).data;
            return Math.max(...pixels.filter((_, i) => i % 4 === 3));
        };
        const result = [opacity(0.5, 0), opacity(2, 0), opacity(4, 0.2), opacity(4, 0.4)];
        plot.dispose();
        node.remove();
        return result;
    """)
    trace, gap, rms, outside = observed
    assert 20 < rms < trace and gap == outside == 0, observed


def verify_lifecycle(browser):
    def switch(pol):
        browser.js("""
            const input = document.querySelector('#polarization');
            input.value = arguments[0];
            input.dispatchEvent(new Event('change'));
        """, pol)

    def wait_pol(pol):
        browser.until(f"""
            const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
            return map?.data.polarization === '{pol}' &&
                !document.querySelector('#dynamic-status').textContent.startsWith('Loading');
        """, f"The {pol} matrix did not render")

    requests = "return performance.getEntriesByType('resource').filter(e => e.name.includes('dynamic-spectrum')).length"
    initial = browser.js(requests)
    switch("V")
    wait_pol("V")
    assert browser.js(requests) == initial + 1
    switch("I")
    wait_pol("I")
    assert browser.js(requests) == initial + 1
    browser.js("""
        const script = document.createElement('script');
        script.textContent = `
            const requestMatrix = window.fetch.bind(window);
            window.fetch = async (target, options) => {
                if (!String(target).includes('pol=LHC')) return requestMatrix(target, options);
                const response = await requestMatrix(target, {...options, signal:undefined});
                await new Promise(resolve => { window.releaseMatrix = resolve; });
                window.lateMatrixDelivered = true;
                return response;
            };
        `;
        document.head.append(script);
    """)
    switch("LHC")
    browser.until("return !!window.releaseMatrix", "Delayed matrix request did not reach the server")
    switch("RHC")
    wait_pol("RHC")
    browser.js("window.releaseMatrix()")
    browser.until("return window.lateMatrixDelivered", "Delayed response was never delivered")
    wait_pol("RHC")

    before = browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const context = plot.gpu.gl.getExtension('WEBGL_lose_context');
        window.restoreHeatmap = () => context.restoreContext();
        context.loseContext();
        return {revision:plot.data.revision, range:plot.frame.range, selection:plot.selection};
    """)
    browser.until("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return plot.frame.node.dataset.graphics === 'canvas2d' && plot.image?.data.some((value, i) => i % 4 === 3 && value);
    """, "Canvas fallback did not render during context loss")
    browser.js("window.restoreHeatmap()")
    browser.until("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return plot.frame.node.dataset.graphics === 'webgl2' && plot.gpu.tiles.length > 0;
    """, "WebGL did not restore the active matrix")
    assert before == browser.js("""
        const plot = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        return {revision:plot.data.revision, range:plot.frame.range, selection:plot.selection};
    """)
    allocation = browser.js("""
        const current = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const node = document.createElement('div');
        node.className = 'scientific-plot';
        node.style.cssText = 'position:fixed;top:0;left:0;width:400px;height:340px;z-index:90';
        document.body.append(node);
        const plot = new current.constructor(node, {amplitudeLabel:() => 'Amplitude'});
        // Make the next texture allocation fail at the interface that supplies WebGL handles.
        const gl = plot.gpu.gl;
        gl.createTexture = () => null;
        plot.setData(current.data, current.x, current.frame.labels);
        plot.normalize('Jet', false);
        plot.frame.draw();
        const outcome = {mode:node.dataset.graphics, reason:plot.fallbackReason, painted:!!plot.image};
        plot.dispose();
        node.remove();
        return outcome;
    """)
    assert allocation == {"mode": "canvas2d", "reason": "Could not allocate a heatmap texture.", "painted": True}, allocation
    print("Cold and warm polarization, stale delivery, context restoration and allocation fallback passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--device-pixel-ratio", type=float)
    parser.add_argument("--no-webgl", action="store_true")
    parser.add_argument("--analysis", action="store_true", help="Run the scientific workflow checks")
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="rt4-renderer-") as work:
        folder = Path(work)
        profile = folder / "profile"
        profile.mkdir()
        port, marionette = free_port(), free_port()
        preferences = f"""
user_pref("marionette.port", {marionette});
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "127.0.0.1");
user_pref("network.proxy.http_port", 1);
user_pref("network.proxy.ssl", "127.0.0.1");
user_pref("network.proxy.ssl_port", 1);
user_pref("network.proxy.no_proxies_on", "localhost, 127.0.0.1");
user_pref("network.trr.mode", 5);
"""
        if args.device_pixel_ratio is not None:
            preferences += f'user_pref("layout.css.devPixelsPerPx", "{args.device_pixel_ratio}");\n'
        if args.no_webgl:
            preferences += 'user_pref("webgl.disabled", true);\n'
        if args.analysis:
            downloads = folder / "downloads"
            downloads.mkdir()
            preferences += f"""
user_pref("browser.download.folderList", 2);
user_pref("browser.download.dir", "{downloads}");
user_pref("browser.download.useDownloadDir", true);
user_pref("browser.helperApps.neverAsk.saveToDisk", "text/plain,text/csv,application/zip");
"""
        (profile / "user.js").write_text(preferences)
        url = f"http://127.0.0.1:{port}/"

        def connect():
            try:
                return socket.create_connection(("127.0.0.1", marionette), timeout=0.5)
            except OSError:
                return None

        server = [sys.executable, "-c", SERVER, str(port), *map(str, SAMPLES)]
        firefox = [args.firefox, "--headless", "--no-remote", "--profile", str(profile), "--marionette", "about:blank"]
        with process(server, folder / "server.log", ROOT), process(firefox, folder / "firefox.log", folder):
            with wait_for(connect, "Firefox startup", timeout=30) as channel:
                channel.settimeout(30)
                browser = Browser(channel)
                if args.analysis:
                    import browser_analysis
                    browser_analysis.verify(browser, url, args.screenshots, downloads, args.device_pixel_ratio)
                else:
                    verify(browser, url, args.screenshots, args.device_pixel_ratio, not args.no_webgl)


if __name__ == "__main__":
    main()
