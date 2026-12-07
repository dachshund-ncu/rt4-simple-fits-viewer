"""Targeted Phase 1G benchmark for averages, diagnostics and integration."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from performance import (Client, WORKSPACE_READY, environment, firefox_run, fixtures, free_port, measure,
                         sampling, server_process, tracked, wait_for)


def backend(port, pid, paths):
    client = Client(port)
    client.page(expected=False)
    result = {}
    assert tracked(result, "upload", pid, lambda: client.upload(paths))["status"] == 200
    client.page()
    manifest = json.loads(client.request(client.dataset)[0])
    observations = manifest["observations"]
    bounds = {"first": observations[0]["id"], "last": observations[-1]["id"]}
    operations = {
        "dynamic": manifest["dynamic_url"] + "?pol=I",
        "average": manifest["average_url"] + "?" + urlencode(bounds),
        "diagnostics": manifest["diagnostics_url"] + "?" + urlencode(bounds),
        "integrated": manifest["integration_url"] + "?" + urlencode({**bounds, "lower": 1, "upper": 2048}),
    }
    for kind, url in operations.items():
        for repeat in range(1 if kind == "dynamic" else 2):
            name = kind if repeat == 0 else kind + "_repeat"
            response = tracked(result, name, pid, lambda: client.request(url, capture=False)[1])
            assert response["status"] == 200, response
    assert tracked(result, "close", pid, client.close)["status"] == 303
    client.page(expected=False)
    return result


def browser_actions(browser, port, server, firefox, paths, count):
    browser.command("WebDriver:Navigate", url=f"http://127.0.0.1:{port}/")

    def wait(script, label, *args):
        wait_for(lambda: browser.js(script, *args), label, timeout=120)

    def upload():
        browser.files(*paths)
        browser.click("#submit-files")
        wait(WORKSPACE_READY, "initial workspace", count)

    def click(selector, condition):
        browser.click(selector)
        wait(condition, selector)

    def average(wanted):
        click("#average-epochs", f"return window.rt4Benchmark?.frames.get('spectrum-workspace-chart')?.traces === {wanted} && "
              "document.querySelector('#view-panels').dataset.view === 'spectrum'")

    def integrate():
        click("#integrate-interval", """
            return window.rt4Benchmark?.frames.get('diagnostic-integrated-chart')?.traces === 1 &&
                document.querySelector('#view-panels').dataset.view === 'diagnostics';
        """)

    actions = {}
    with sampling(server, firefox) as memory:
        _, actions["select_upload_and_render"] = measure(upload)
        for wanted in (1, 2):
            _, actions[f"average_{wanted}"] = measure(lambda: average(wanted))
            browser.click("#tab-dynamic")
        _, actions["diagnostics"] = measure(lambda: click(
            "#tab-diagnostics", "return window.rt4Benchmark?.frames.get('diagnostic-tsys-chart')?.traces === 1"))

        def polarization():
            browser.js("""
                const select = document.querySelector('#diagnostic-polarization');
                select.value = 'RHC';
                select.dispatchEvent(new Event('change'));
            """)
            wait("return window.rt4Benchmark?.frames.get('diagnostic-rms-chart')?.name === 'RMS · RHC'", "diagnostic polarization")

        _, actions["diagnostic_polarization"] = measure(polarization)
        for repeat in (1, 2):
            browser.click("#tab-dynamic")
            _, actions[f"integrated_{repeat}"] = measure(integrate)
        timings = browser.js("return window.rt4Benchmark.timings")
        browser.click("form[action$='/close_dataset'] button")
        wait("return document.querySelector('#viewer')?.dataset.datasetUrl === ''", "workspace close")
    return {"actions_ms": actions, "memory": memory, "timings": timings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=int, nargs="+", default=[5, 512, 3600, 10000])
    parser.add_argument("--firefox", default="firefox")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if any(count < 1 for count in args.counts):
        parser.error("Observation counts must be positive")
    args.browser, args.repeat, args.concurrency_only, args.memory_budget_mib = True, 1, False, None
    env = environment(args)
    env["analysis_benchmark_sha256"] = sha256(Path(__file__).read_bytes()).hexdigest()
    result = {"environment": env, "runs": []}
    if args.resume and args.output.exists():
        result = json.loads(args.output.read_text())
        fields = ("source_sha256", "analysis_benchmark_sha256", "counts", "python", "firefox", "cpu_model")
        if any(result["environment"].get(field) != env[field] for field in fields):
            parser.error("The benchmark checkpoint has different source files or settings")
    done = {case["count"] for case in result["runs"]}
    with TemporaryDirectory(prefix="rt4-performance-analysis-") as work:
        for count in dict.fromkeys(args.counts):
            if count in done:
                continue
            print(f"{count} observations", flush=True)
            root = Path(work) / str(count)
            root.mkdir()
            paths = fixtures(count, root / "fixtures")
            port = free_port()
            with server_process(port, root, None) as (pid, trace, startup):
                result["runs"].append({
                    "count": count, "startup_ms": startup, "backend": backend(port, pid, paths),
                    "browser": firefox_run(port, pid, paths, count, root, args.firefox, actions=browser_actions),
                    "trace": [json.loads(line) for line in trace.read_text().splitlines()],
                })
            partial = args.output.with_name(args.output.name + ".partial")
            partial.write_text(json.dumps(result, indent=2) + "\n")
            partial.replace(args.output)


if __name__ == "__main__":
    main()
