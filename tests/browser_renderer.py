"""Verify scientific canvas pixels and WebGL lifecycle in offline Firefox."""

import argparse
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory

from ncu_salsa_rt4 import FitsSpectrum

from browser_smoke import (Browser, SAMPLES, SERVER, PLOTS_READY, assert_color_range,
                           assert_selected_sample, free_port, process, wait_for)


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
        expected = (f"[{selected['column']}] {FitsSpectrum(str(SAMPLES[selected['column']])).isotime} · I" if kind == "spectrum" else
                    f"Channel {selected['channel'] + 1} · {FitsSpectrum(str(SAMPLES[0])).velocity_table[selected['channel']]:.4f} km/s · I")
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


def verify_ranges(browser, url, duplicate=False):
    """Check the real shortcut/menu path and instrumentation on the admitted full matrix."""
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    browser.until(PLOTS_READY, "Range fixture did not render")
    browser.zoom_channel(1245)
    browser.heatmap_click(2, 1245, exact=True)
    assert_selected_sample(browser, "I", 2)
    count = len(SAMPLES) + int(duplicate)
    assert browser.js("""
        const p = document.getElementById('dynamic-spectrum-chart').scientificPlot;
        return (new Set(p.data.mjd).size < p.data.mjd.length) === arguments[0] &&
            (arguments[0] ? p.x.every((v,i) => v === i+1) : p.x === p.data.mjd);
    """, duplicate)
    selected = browser.js("return document.getElementById('dynamic-spectrum-chart').scientificPlot.selection")
    channel = selected["channel"]
    browser.js("""
        const p = document.getElementById('dynamic-spectrum-chart').scientificPlot;
        const original = window.rangeOriginal = {
            packet:p.data, samples:p.data.amplitude, bytes:p.data.amplitude.slice(),
            ids:p.data.observation_ids.slice(), x:p.x, y:p.y, xEdges:p.xEdges, yEdges:p.yEdges,
            coordinates:[p.x.slice(),p.y.slice(),p.xEdges.slice(),p.yEdges.slice(),p.data.mjd.slice()],
            resourceCount:performance.getEntriesByType('resource').filter(e => e.name.includes('/dynamic-spectrum')).length,
            gpu:p.gpu, tiles:p.gpu.tiles.map(t => t.texture), uploads:0, requests:0
        };
        const texture = p.gpu.texture.bind(p.gpu);
        p.gpu.texture = (unit,...args) => {
            if (unit === 0) original.uploads++;
            return texture(unit,...args);
        };
        const fetchOriginal = window.fetch;
        window.fetch = (...args) => {
            if (String(args[0]).includes('/dynamic-spectrum')) original.requests++;
            return fetchOriginal(...args);
        };
    """)

    def check(x, y, analysis=None, camera=None):
        if analysis is None:
            analysis = (x, y)
        browser.until(f"""
            const p = document.getElementById('dynamic-spectrum-chart').scientificPlot;
            return p.statistics?.key === '{x[0]},{x[1]}:{y[0]},{y[1]}';
        """, "Visible normalization did not follow configured bounds")
        assert browser.js("""
            const p = document.getElementById('dynamic-spectrum-chart').scientificPlot;
            const o = window.rangeOriginal, [x, y, selected, camera] = arguments;
            const same = (a,b) => a.length === b.length && a.every((v,i) => Object.is(v,b[i]));
            const range = (edges, indices) => [edges[indices[0]], edges[indices[1]+1]];
            const expectedX = camera?.x ?? range(p.xEdges,x), expectedY = camera?.y ?? range(p.yEdges,y);
            const fullX = [p.xEdges[0],p.xEdges.at(-1)], fullY = [p.yEdges[0],p.yEdges.at(-1)];
            const frame = p.frame;
            const checks = {
                matrix: p.data === o.packet && p.data.amplitude === o.samples &&
                    same(p.data.amplitude,o.bytes) && same(p.data.observation_ids,o.ids),
                axes: p.x === o.x && p.y === o.y && p.xEdges === o.xEdges && p.yEdges === o.yEdges &&
                    [p.x,p.y,p.xEdges,p.yEdges,p.data.mjd].every((axis,i) => same(axis,o.coordinates[i])),
                gpu: p.gpu === o.gpu && same(p.gpu.tiles.map(t => t.texture),o.tiles) &&
                    p.gpu.textureBytes === p.data.amplitude.length*4 && !o.uploads && !o.requests &&
                    performance.getEntriesByType('resource').filter(e => e.name.includes('/dynamic-spectrum')).length === o.resourceCount,
                selection: p.selection.column === selected.column && p.selection.channel === selected.channel,
                camera: same(frame.range.x,expectedX) && same(frame.range.y,expectedY) &&
                    ['limits','defaults'].every(key => same(frame[key].x,fullX) && same(frame[key].y,fullY)),
                region: same(p.region().columns,x) && same(p.region().channels,y)
            };
            for (const [id,indices,expected] of [['light-curve-chart',x,expectedX],['spectrum-chart',y,expectedY]]) {
                const plot = document.getElementById(id).scientificPlot;
                const trace = plot.traces[0];
                let low = Infinity, high = -Infinity;
                for (let i=indices[0]; i<=indices[1]; i++) {
                    if (!Number.isFinite(trace.y[i])) continue;
                    const e = Number.isFinite(trace.error?.[i]) ? trace.error[i] : 0;
                    low = Math.min(low,trace.y[i]-e); high = Math.max(high,trace.y[i]+e);
                }
                const pad = low === high ? Math.abs(low)*.05 || .5 : (high-low)*.05;
                const amplitude = Number.isFinite(low) ? [low-pad,high+pad] : [0,1];
                checks[id] = same(plot.frame.range.x,expected) && same(plot.frame.range.y,amplitude) &&
                    trace.x.length === (id === 'light-curve-chart' ? p.x.length : p.y.length);
            }
            return checks;
        """, x, y, selected, camera) == dict.fromkeys(
            ["matrix", "axes", "gpu", "selection", "camera", "region", "light-curve-chart", "spectrum-chart"], True)
        assert_color_range(browser)
        assert browser.js("return document.getElementById('scientific-range').textContent") == (
            f"Epochs {analysis[0][0]+1}–{analysis[0][1]+1} · Channels {analysis[1][0]+1}–{analysis[1][1]+1}")


    full_x, full_y = [0, count-1], [0, 2047]
    map_expr = "document.getElementById('dynamic-spectrum-chart').scientificPlot"

    def camera():
        return browser.js(f"return {map_expr}.frame.range")

    def wheel(delta):
        point = browser.js(f"""
            const f = {map_expr}.frame, r = f.node.getBoundingClientRect(), a = f.rect;
            return [Math.round(r.left+(a.left+a.right)/2),Math.round(r.top+(a.top+a.bottom)/2)];
        """)
        browser.command("WebDriver:PerformActions", actions=[{"type":"wheel","id":"range-wheel",
            "actions":[{"type":"scroll","x":point[0],"y":point[1],"deltaX":0,"deltaY":delta,
                        "duration":100,"origin":"viewport"}]}])

    def check_outside(analysis, directions):
        """Read a native bin newly exposed by the real pointer navigation."""
        region = browser.js(f"return {map_expr}.region()")
        current = camera()
        for axis, side in directions:
            index = 0 if axis == "x" else 1
            visible = region["columns" if axis == "x" else "channels"]
            assert (visible[side] < analysis[index][side] if side == 0 else
                    visible[side] > analysis[index][side]), (axis, side, region, analysis)
            assert browser.js("""
                const p = document.getElementById('dynamic-spectrum-chart').scientificPlot;
                const region = p.region(), [axis,side] = arguments;
                const column = axis === 'x' ? region.columns[side] : region.columns[0];
                const channel = axis === 'y' ? region.channels[side] : region.channels[0];
                const center = (edges,i,range) => (Math.max(edges[i],range[0])+Math.min(edges[i+1],range[1]))/2;
                const point = {x:p.frame.axis('x').toPixel(center(p.xEdges,column,p.frame.range.x)),
                    y:p.frame.axis('y').toPixel(center(p.yEdges,channel,p.frame.range.y))};
                const hit = p.hit(point);
                return hit?.column === column && hit?.channel === channel &&
                    Object.is(p.sample(hit),window.rangeOriginal.bytes[channel*p.x.length+column]);
            """, axis, side)
        check(region["columns"], region["channels"], analysis, current)

    def escape_bounds(analysis, directions):
        before = camera()
        wheel(120)
        browser.until(f"return JSON.stringify({map_expr}.frame.range) !== JSON.stringify({json.dumps(before)})",
                      "Real wheel did not expand the restricted camera")
        check_outside(analysis, directions)
        # Reframe narrowly enough to leave room for a real middle-button pan.
        # The direction of the drag corresponds to the hidden side(s).
        wheel(-120)
        before = camera()
        start, finish = browser.js(f"""
            const f = {map_expr}.frame, r=f.node.getBoundingClientRect(), a=f.rect;
            const start = [Math.round(r.left+(a.left+a.right)/2),Math.round(r.top+(a.top+a.bottom)/2)];
            const end = [...start];
            for (const [axis,side] of arguments[0]) {{
                if (axis === 'x') end[0] += Math.round((a.right-a.left)*.45)*(side===0?1:-1);
                else end[1] += Math.round((a.bottom-a.top)*.45)*(side===0?-1:1);
            }}
            return [start,end];
        """, directions)
        browser.pointer([{"type":"pointerMove","x":start[0],"y":start[1],"origin":"viewport"},
                         {"type":"pointerDown","button":1},
                         {"type":"pointerMove","x":finish[0],"y":finish[1],"duration":150,"origin":"viewport"},
                         {"type":"pointerUp","button":1}])
        assert camera() != before
        check_outside(analysis, directions)

    for key, action, x, y, direction in [
        ("l", "first-epoch", [2,count-1], full_y, ("x",0)),
        ("p", "last-epoch", [0,2], full_y, ("x",1)),
        ("d", "lower-velocity", full_x, [channel,2047], ("y",0)),
        ("g", "upper-velocity", full_x, [0,channel], ("y",1)),
    ]:
        browser.key("b")
        check(full_x, full_y)
        browser.key(key)
        check(x,y)
        escape_bounds((x,y), [direction])
        browser.key("b")
        check(full_x, full_y)
        browser.click("#range-menu summary")
        browser.click(f'#range-menu [data-bound="{action}"]')
        check(x,y)
        browser.click("#reset-zoom")
        check(full_x,full_y)

    browser.key("l")
    browser.key("d")
    check([2,count-1],[channel,2047])
    escape_bounds(([2,count-1],[channel,2047]), [("x",0),("y",0)])
    browser.click('#dynamic-spectrum-chart [data-plot-action="reset"]')
    check(full_x,full_y)
    browser.key("p")
    browser.key("g")
    check([0,2],[0,channel])
    escape_bounds(([0,2],[0,channel]), [("x",1),("y",1)])
    browser.key("b")
    check(full_x,full_y)
    # A shortcut changes one boundary of an already zoomed camera, not the other axis.
    browser.zoom_channel(1245)
    before = camera()
    browser.key("l")
    after = camera()
    assert before["y"] == after["y"] and before["x"][1] == after["x"][1]
    browser.click("#range-menu summary")
    browser.click("#reset-range")
    check(full_x,full_y)
    print(f"Unrestricted wheel/pan after each shortcut, combined restrictions, both resets and full packet/texture reuse passed ({'duplicate' if duplicate else 'irregular'} epochs).")


def verify_box_zoom(browser, url, ratio=1):
    """Exercise shared frame gestures in CSS pixels on the actual viewer."""
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    browser.until(PLOTS_READY, "Box zoom fixture did not render")
    assert browser.js("return devicePixelRatio") == ratio
    plot = "document.getElementById('dynamic-spectrum-chart').scientificPlot"
    frame = f"{plot}.frame"
    browser.js(f"""
        const p = {plot}, f = p.frame;
        window.boxTest = {{clicks:[],rectangles:0}};
        const click = f.options.click;
        f.options.click = point => {{
            window.boxTest.clicks.push(point);
            click(point);
        }};
        const fill = f.overlayInk.fillRect.bind(f.overlayInk);
        f.overlayInk.fillRect = (...args) => {{
            window.boxTest.rectangles++;
            fill(...args);
        }};
    """)

    def camera():
        return browser.js(f"return {frame}.range")

    def clicks():
        return browser.js("return window.boxTest.clicks.length")

    def draw_box():
        return browser.js(f"""
            window.boxTest.rectangles = 0;
            {frame}.draw();
            return window.boxTest.rectangles > 0;
        """)

    def start_at(fraction):
        point = browser.js(f"""
            const f = {frame}, r = f.node.getBoundingClientRect(), a = f.rect;
            return [Math.round(r.left+a.left+(a.right-a.left)*arguments[0]),
                    Math.round(r.top+a.top+(a.bottom-a.top)*.45)];
        """, fraction)
        browser.pointer([{"type":"pointerMove","x":point[0],"y":point[1],"origin":"viewport"},
                         {"type":"pointerDown","button":0}])
        assert browser.js(f"return !!{frame}.drag && !{frame}.drag.moved")
        return point

    def move(point, dx, dy):
        browser.pointer([{"type":"pointerMove","x":point[0]+dx,"y":point[1]+dy,
                          "duration":100,"origin":"viewport"}])

    def release():
        browser.pointer([{"type":"pointerUp","button":0}])
        assert browser.js(f"return !{frame}.drag")

    # No movement, a slight wobble, a nearly eight-pixel drag and exactly
    # eight pixels are all clicks, not zoom. Check actual selection at release.
    for fraction, dx, dy in [(0.12,0,0),(0.28,2,1),(0.44,7,0),(0.60,8,0)]:
        before, count = camera(), clicks()
        point = start_at(fraction)
        if dx or dy:
            move(point,dx,dy)
        assert not browser.js(f"return {frame}.drag.moved")
        assert not draw_box()
        expected = browser.js(f"""
            const p = {plot};
            return p.hit(p.frame.drag.point);
        """)
        release()
        assert camera() == before and clicks() == count+1
        assert browser.js(f"return {plot}.selection") == expected

    # Once activated, a thin box or a drag returning to its start is neither
    # one-axis zoom nor click. Both dimensions must qualify after clipping.
    for fraction, dx, dy, retreat in [(0.12,6,6,False),(0.28,40,9,False),
                                      (0.44,9,40,False),(0.60,25,25,True)]:
        before, count = camera(), clicks()
        selected = browser.js(f"return {plot}.selection")
        point = start_at(fraction)
        move(point,dx,dy)
        assert browser.js(f"return {frame}.drag.moved")
        assert draw_box()
        if retreat:
            move(point,2,1)
            assert browser.js(f"return {frame}.drag.moved")
        release()
        assert not draw_box()
        assert camera() == before and clicks() == count
        assert browser.js(f"return {plot}.selection") == selected

    # Escape and pointer cancellation discard the active box without click.
    for fraction, cancel in [(0.18,"escape"),(0.38,"pointercancel"),(0.58,"lostpointercapture")]:
        before, count = camera(), clicks()
        point = start_at(fraction)
        move(point,35,35)
        assert draw_box()
        if cancel == "escape":
            browser.key("Escape")
        elif cancel == "pointercancel":
            browser.js(f"""
                const f = {frame};
                f.node.dispatchEvent(new PointerEvent('pointercancel',{{pointerId:f.drag.id,bubbles:true}}));
            """)
        else:
            browser.js(f"const f = {frame}; f.node.releasePointerCapture(f.drag.id);")
            # The browser dispatches lostpointercapture on the next pointer event.
            move(point,36,36)
        browser.until(f"return !{frame}.drag", "Cancellation did not discard the box")
        release()
        assert camera() == before and clicks() == count and not draw_box()

    # Exactly ten by ten CSS pixels is a valid two-axis zoom.
    before, count = camera(), clicks()
    point = start_at(.75)
    move(point,10,10)
    assert draw_box()
    expected = browser.js(f"""
        const f = {frame}, d = f.drag;
        return Object.fromEntries(['x','y'].map(k => [k,[d.axes[k].fromPixel(d.start[k]),
            d.axes[k].fromPixel(d.point[k])].sort((a,b)=>a-b)]));
    """)
    release()
    assert camera() == expected and camera() != before and clicks() == count
    assert not draw_box()

    # The shared line frame has identical thresholds and preserves the map camera.
    browser.click("#reset-zoom")
    before = camera()
    line = "document.getElementById('spectrum-chart').scientificPlot.frame"
    line_before = browser.js(f"return {line}.range")
    x,y = browser.js(f"""
        const f={line}, r=f.node.getBoundingClientRect(), a=f.rect;
        return [Math.round(r.left+(a.left+a.right)/2),Math.round(r.top+(a.top+a.bottom)/2)];
    """)
    browser.pointer([{"type":"pointerMove","x":x,"y":y,"origin":"viewport"},
                     {"type":"pointerDown","button":0},
                     {"type":"pointerMove","x":x+30,"y":y+9,"duration":100,"origin":"viewport"},
                     {"type":"pointerUp","button":0}])
    assert browser.js(f"return {line}.range") == line_before and camera() == before

    # Middle pan retains its one-pixel activation, even in Box Zoom mode.
    browser.js(f"{frame}.zoom(.6);")
    before, count = camera(), clicks()
    x,y = browser.js(f"""
        const f={frame}, r=f.node.getBoundingClientRect(), a=f.rect;
        return [Math.round(r.left+(a.left+a.right)/2),Math.round(r.top+(a.top+a.bottom)/2)];
    """)
    browser.pointer([{"type":"pointerMove","x":x,"y":y,"origin":"viewport"},
                     {"type":"pointerDown","button":1},
                     {"type":"pointerMove","x":x+2,"y":y+2,"duration":100,"origin":"viewport"}])
    assert browser.js(f"return {frame}.drag.moved && {frame}.drag.mode === 'pan'")
    assert not draw_box()
    browser.pointer([{"type":"pointerUp","button":1}])
    assert camera() != before and clicks() == count
    assert browser.js(f"return !{frame}.drag && {frame}.node.style.cursor === 'crosshair'")
    print(f"Box zoom thresholds, click selection, cancellation, shared line frame and middle pan passed at {ratio}x DPR.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--device-pixel-ratio", type=float)
    parser.add_argument("--no-webgl", action="store_true")
    parser.add_argument("--analysis", action="store_true", help="Run the scientific workflow checks")
    parser.add_argument("--ranges", action="store_true", help="Run the focused range controls regression")
    parser.add_argument("--box-zoom", action="store_true", help="Run the focused box zoom gesture regression")
    parser.add_argument("--duplicate-epochs", action="store_true", help="Include a disposable copy with equal MJD")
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

        samples = list(SAMPLES)
        if args.duplicate_epochs:
            copy = folder / "duplicate.fits"
            copy.write_bytes(SAMPLES[0].read_bytes())
            samples.append(copy)
        server = [sys.executable, "-c", SERVER, str(port), *map(str, samples)]
        firefox = [args.firefox, "--headless", "--no-remote", "--profile", str(profile), "--marionette", "about:blank"]
        with process(server, folder / "server.log", ROOT), process(firefox, folder / "firefox.log", folder):
            with wait_for(connect, "Firefox startup", timeout=30) as channel:
                channel.settimeout(30)
                browser = Browser(channel)
                if args.box_zoom:
                    verify_box_zoom(browser, url, args.device_pixel_ratio or 1)
                elif args.ranges:
                    verify_ranges(browser, url, args.duplicate_epochs)
                elif args.analysis:
                    import browser_analysis
                    browser_analysis.verify(browser, url, args.screenshots, downloads, args.device_pixel_ratio)
                else:
                    verify(browser, url, args.screenshots, args.device_pixel_ratio, not args.no_webgl)


if __name__ == "__main__":
    main()
