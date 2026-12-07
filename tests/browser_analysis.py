"""Exercise Phase 1G science in offline Firefox."""

import numpy as np
from zipfile import ZipFile

from browser_smoke import PLOTS_READY, download


def verify(browser, url, screenshots, downloads, ratio=None):
    browser.command("WebDriver:SetWindowRect", width=1440, height=920)
    browser.command("WebDriver:Navigate", url=url)
    browser.until(PLOTS_READY, "The seeded plots did not render")
    browser.heatmap_click(column=1)
    browser.key("l")
    browser.key("Right")
    browser.key("p")
    browser.click("#average-epochs")
    browser.until("""
        const plot = document.querySelector('#spectrum-workspace-chart').scientificPlot;
        return plot?.traces.length === 1 && plot.traces[0].name === 'Mean · Epochs 2–3 · I' && plot.frame.rect;
    """, "The restricted mean spectrum did not render")
    result = browser.js("""
        const map = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const plot = document.querySelector('#spectrum-workspace-chart').scientificPlot;
        const trace = plot.traces[0];
        const channel = trace.y.indexOf(Math.max(...trace.y));
        const f = plot.frame;
        const x = Math.floor(f.x.toPixel(trace.x[channel]) * f.scaleX);
        const y = Math.floor(f.y.toPixel(trace.y[channel]) * f.scaleY);
        const pixels = f.ink.getImageData(x - 2, y - 2, 5, 5).data;
        const sample = column => map.sample({channel, column});
        return {
            drawn: pixels.some((v, i) => i % 4 === 2 && v > 135 && pixels[i - 1] > 80),
            expected: (sample(1) + sample(2)) / 2, actual: trace.y[channel],
            selected: map.selection.column, velocity: trace.x[channel], mapVelocity: map.y[channel],
        };
    """)
    assert result["drawn"] and result["selected"] == 2, result
    assert result["velocity"] == result["mapVelocity"], result
    np.testing.assert_allclose(result["actual"], result["expected"], rtol=2e-7)
    if screenshots:
        browser.screenshot(screenshots / "averaged-spectrum.png")
    mean = download(browser, downloads, "spectrum", "csv", separator=";")
    assert mean.name == "cepa_averaged_over_time_from_2_to_3.csv"
    assert len(mean.read_text().splitlines()) == 2049
    print("Firefox passed epoch range averaging, native mean samples and canvas rendering.")

    browser.click("#tab-diagnostics")
    browser.until("""
        return ['rms','tsys'].every(kind => {
            const plot = document.querySelector('#diagnostic-' + kind + '-chart').scientificPlot;
            return plot?.traces[0]?.y.length === 2 && plot.frame.rect;
        });
    """, "RMS and Tsys did not render for the selected epochs")
    browser.js("""
        const select = document.querySelector('#diagnostic-polarization');
        select.value = 'RHC';
        select.dispatchEvent(new Event('change'));
    """)
    browser.until("""
        const rms = document.querySelector('#diagnostic-rms-chart').scientificPlot;
        const tsys = document.querySelector('#diagnostic-tsys-chart').scientificPlot;
        const trace = rms.traces[0];
        return rms.traces[0].name === 'RMS · RHC' && tsys.frame.labels.y.title === 'Tsys (K)' &&
            trace.mjd[0] === tsys.traces[0].mjd[0] && Number.isFinite(tsys.traces[0].y[0]) &&
            rms.frame.inside({x:rms.frame.x.toPixel(trace.x[0]), y:rms.frame.y.toPixel(trace.y[0])});
    """, "The diagnostic plots did not finish drawing the new polarization")
    x, y = browser.js("""
        const node = document.querySelector('#diagnostic-rms-chart');
        node.scrollIntoView({block:'nearest'});
        const {frame:f, traces:[trace]} = node.scientificPlot;
        const rect = node.getBoundingClientRect();
        return [Math.round(rect.left + f.x.toPixel(trace.x[0])), Math.round(rect.top + f.y.toPixel(trace.y[0]))];
    """)
    browser.pointer([{"type": "pointerMove", "x": x, "y": y},
                     {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}])
    browser.until("""
        return document.querySelector('#active-filename-badge').textContent === 'cepa_5934189_AVR.fits' &&
            document.querySelector('#diagnostic-tsys-chart').scientificPlot.marker?.x ===
                document.querySelector('#diagnostic-tsys-chart').scientificPlot.traces[0].x[0];
    """, "Selecting an RMS point did not synchronize the Tsys marker and active FITS")
    if screenshots:
        browser.screenshot(screenshots / "observation-diagnostics.png")
    files = download(browser, downloads, "diagnostics", "csv", include_iso=True)
    with ZipFile(files) as bundle:
        assert bundle.namelist() == ["cepa_rms_vs_time_epochs_2_to_3.csv", "cepa_tsys_vs_time_epochs_2_to_3.csv"]
    print("Firefox passed the RMS and Tsys plots, polarization and observation selection.")

    browser.click("#tab-dynamic")
    browser.zoom_channel()
    browser.heatmap_click(column=1, channel=1237, exact=True)
    browser.key("d")
    browser.zoom_channel(channel=1247, half_width=8)
    browser.heatmap_click(column=2, channel=1252, exact=True)
    browser.key("g")
    browser.click("#integrate-interval")
    browser.until("""
        const node = document.querySelector('#diagnostic-integrated-chart');
        return node.scientificPlot?.frame.rect && node.scientificPlot.traces[0].name === 'Integrated · RHC';
    """, "Integrated light curve did not render")
    integrated = browser.js("""
        const plot = document.querySelector('#diagnostic-integrated-chart').scientificPlot;
        const chart = document.querySelector('#dynamic-spectrum-chart').scientificPlot;
        const data = plot.traces[0];
        const range = document.querySelector('#integration-range').textContent;
        return {points: data.y.length, values: [...data.y], error: [...data.error], range,
            title:plot.frame.labels.y.title, selected:chart.selection.channel};
    """)
    assert integrated["points"] == 2 and integrated["selected"] == 1252, integrated
    assert "Bounds 1238–1253 (exclusive)" in integrated["range"], integrated
    assert "Sampled channels 1239–1252" in integrated["range"], integrated
    assert integrated["title"].endswith("× km/s)") and all(value > 0 for value in integrated["error"]), integrated
    assert all(np.isfinite(integrated["values"]))
    browser.click("#connect-diagnostics")
    assert browser.js("return document.querySelector('#diagnostic-integrated-chart').scientificPlot.traces[0].connected")
    if screenshots:
        browser.screenshot(screenshots / "integrated-light-curve.png")
    file = download(browser, downloads, "integrated", "txt", include_iso=True)
    assert file.name == "cepa_integrated_from_1239_to_1252_epochs_2_to_3.txt"
    assert "# SALSA exclusive channel bounds: 1238 to 1253\n" in file.read_text()
    print("Firefox passed explicit integration bounds, integrated samples, uncertainty and connected points.")
    if ratio is not None:
        assert browser.js("return devicePixelRatio") == ratio
        assert browser.js("""
            const f = document.querySelector('#diagnostic-integrated-chart').scientificPlot.frame;
            return Math.abs(f.pixelWidth - f.width * devicePixelRatio) <= 1;
        """)
    for width in (760, 2560):
        browser.command("WebDriver:SetWindowRect", width=width, height=920)
        browser.until(f"""
            const node = document.querySelector('#diagnostic-integrated-chart');
            return innerWidth >= {width - 10} && document.documentElement.scrollWidth <= innerWidth &&
                Math.abs(node.scientificPlot.frame.width - node.clientWidth) <= 2;
        """, "Diagnostic plots did not fit the resized viewport")
    browser.theme("light")
    browser.until("""
        return document.querySelector('#diagnostic-integrated-chart').scientificPlot.frame.colors.surface === '#fff';
    """, "Diagnostic canvas did not adopt the light theme")
    verify_late_integration(browser)
    browser.click("form[action$='/close_dataset'] button")
    browser.until("return document.querySelector('#viewer')?.dataset.datasetUrl === ''", "Closing did not return to welcome")


def verify_late_integration(browser):
    browser.js("""
        const script = document.createElement('script');
        script.textContent = `
            const fetchScience = window.fetch.bind(window);
            window.fetch = async (target, options) => {
                const url = new URL(target, location.href);
                if (!url.pathname.endsWith('/integrated-light-curve') || url.searchParams.get('lower') !== '1238') {
                    return fetchScience(target, options);
                }
                const response = await fetchScience(target, {...options, signal: undefined});
                await new Promise(resolve => { window.releaseIntegration = resolve; });
                requestAnimationFrame(() => requestAnimationFrame(() => { window.lateIntegrationDelivered = true; }));
                return response;
            };
        `;
        document.head.append(script);
    """)
    browser.click("#tab-dynamic")
    browser.click("#integrate-interval")
    browser.until("return !!window.releaseIntegration", "The integration result did not reach the browser")
    browser.key("b")
    browser.click("#integrate-interval")
    current = """
        const plot = document.querySelector('#diagnostic-integrated-chart').scientificPlot;
        const range = document.querySelector('#integration-range').textContent;
        return plot?.traces[0]?.y.length === 5 && range.includes('Bounds 1–2048 (exclusive)');
    """
    browser.until(current, "The newer full-range integration did not render")
    browser.js("window.releaseIntegration()")
    browser.until("return window.lateIntegrationDelivered", "The delayed integration was never delivered")
    assert browser.js(current)
    print("Firefox kept the newer integration result when an older response arrived late.")
