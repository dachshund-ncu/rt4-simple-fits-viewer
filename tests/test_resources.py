from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from gzip import compress
from io import BytesIO
from threading import Barrier, Event

import pytest

from rt4_simple_fits_viewer import create_app
from rt4_simple_fits_viewer.api import routes as api
from rt4_simple_fits_viewer.main import routes
from rt4_simple_fits_viewer import uploads
from rt4_simple_fits_viewer.resources import Hardware, MiB, ResourceError, cgroup_dirs, group_resources
from test_viewer import SAMPLES, dataset_url, mutation, upload


PLENTY = Hardware(16 * 1024 * MiB, 8 * 1024 * MiB, 120 * MiB, None, None, 4 * 1024 * MiB, False, 8)


def make_app(**config):
    return create_app(config={"TESTING": True, "RESOURCE_MEASURE": lambda: PLENTY,
                              "RESOURCE_MEMORY_RESERVE": 0, "RESOURCE_MEMORY_RESERVE_FRACTION": 0,
                              "RESOURCE_TEMP_RESERVE": 0, "RESOURCE_ESTIMATE_FACTOR": 1, **config})


def test_container_v2_hierarchy_uses_available_bytes_at_each_level(tmp_path):
    proc, mount = tmp_path / "proc", tmp_path / "mount"
    proc.mkdir()
    (mount / "worker").mkdir(parents=True)
    (proc / "cgroup").write_text("0::/slice/worker\n")
    (proc / "mountinfo").write_text(f"21 0 0:42 /slice {mount} rw - cgroup2 cgroup rw\n")
    (mount / "memory.max").write_text(str(600 * MiB))
    (mount / "memory.current").write_text(str(550 * MiB))
    (mount / "worker/memory.max").write_text(str(200 * MiB))
    (mount / "worker/memory.current").write_text(str(10 * MiB))
    (mount / "worker/cpu.max").write_text("150000 100000")
    assert group_resources(cgroup_dirs(proc)) == (200 * MiB, 50 * MiB, 1.5)
    (mount / "memory.current").unlink()
    assert group_resources(cgroup_dirs(proc)) == (200 * MiB, None, 1.5)


def test_container_v1_sentinel_and_cpu(tmp_path):
    for name, value in {
        "memory.limit_in_bytes": 9223372036854771712, "memory.usage_in_bytes": 1024,
        "cpu.cfs_quota_us": 50_000, "cpu.cfs_period_us": 100_000,
    }.items():
        (tmp_path / name).write_text(str(value))
    assert group_resources([("cgroup", {"memory", "cpu"}, tmp_path)]) == (None, None, .5)


@pytest.mark.parametrize(("hardware", "resource", "available"), [
    (replace(PLENTY, available_memory=None), "memory", None),
    (replace(PLENTY, memory_limit=MiB, memory_headroom=None), "memory", None),
    (replace(PLENTY, memory_limit=MiB, memory_headroom=10), "memory", 10),
    (replace(PLENTY, address_limit=10 * MiB, address_headroom=10), "memory", 10),
    (replace(PLENTY, temp_free=None), "temporary storage", None),
    (replace(PLENTY, temp_free=10), "temporary storage", 10),
])
def test_unavailable_or_constrained_hardware(hardware, resource, available):
    admission = make_app(RESOURCE_MEASURE=lambda: hardware).extensions["resources"]
    with pytest.raises(ResourceError) as failure:
        admission.begin("upload", memory=100, temp=100)
    assert failure.value.details["resource"] == resource
    assert failure.value.details["available_bytes"] == available
    assert not admission.active


def test_safety_margins_and_tmpfs():
    hw = replace(PLENTY, total_memory=1000, available_memory=800, temp_free=1000, temp_in_memory=True)
    admission = make_app(RESOURCE_MEASURE=lambda: hw, RESOURCE_MEMORY_RESERVE=30,
                         RESOURCE_MEMORY_RESERVE_FRACTION=.2, RESOURCE_TEMP_RESERVE=250,
                         RESOURCE_ESTIMATE_FACTOR=1.5).extensions["resources"]
    with admission.begin("load", memory=100, temp=300) as lease:
        assert (lease.memory, lease.temp) == (600, 450)
    with pytest.raises(ResourceError) as failure:
        admission.begin("load", memory=101, temp=300)
    assert failure.value.details["available_bytes"] == 600
    assert failure.value.details["required_bytes"] == 602
    with pytest.raises(ResourceError, match="temporary storage"):
        admission.begin("upload", temp=501)


def test_atomic_reservations_release_after_failure():
    admission = make_app(RESOURCE_MEMORY_BUDGET=1000).extensions["resources"]
    barrier = Barrier(2)
    attempted = Event()

    def hold():
        with pytest.raises(RuntimeError), admission.begin("science", memory=650):
            barrier.wait(timeout=5)
            assert attempted.wait(timeout=5)
            raise RuntimeError("arbitrary failure")

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(hold)
        barrier.wait(timeout=5)
        try:
            with pytest.raises(ResourceError) as failure:
                admission.begin("load", memory=500)
            assert failure.value.code == "resource_busy"
            assert failure.value.details["reserved_bytes"] == 650
        finally:
            attempted.set()
        future.result(timeout=5)
    with admission.begin("load", memory=900) as ticket:
        ticket.materialized()
        with admission.begin("science", memory=900):
            assert len(admission.active) == 2
    assert not admission.active


def replacement(client, payload, name="replacement.fits", revision=None):
    if revision is None:
        revision = dataset_url(client).rsplit("/", 1)[-1]
    with client.session_transaction() as session:
        csrf = session["csrf"]
    return client.post("/load_fits_file", data={
        "csrf": csrf, "revision": revision, "fits_spectral_file": (BytesIO(payload), name),
    }, headers={"Accept": "application/json"})


def test_preparse_storage_rejection_preserves_revision(monkeypatch):
    state = PLENTY
    app = make_app(RESOURCE_MEASURE=lambda: state)
    client = app.test_client()
    assert upload(client, SAMPLES[0]).status_code == 303
    old = dataset_url(client)
    state = replace(state, temp_free=1024)
    monkeypatch.setattr(uploads, "TemporaryFile", lambda **_: pytest.fail("Multipart spool created"))
    reply = replacement(client, SAMPLES[1].read_bytes())
    assert reply.status_code == 503
    error = reply.json["error"]
    assert error["resources"]["resource"] == "temporary storage"
    assert "KiB" in error["message"]
    assert dataset_url(client) == old
    with client.get(old) as response:
        assert response.status_code == 200
    assert not app.extensions["resources"].active


def test_load_rejection_cleans_staging_and_keeps_old_dataset(monkeypatch):
    app = make_app()
    client = app.test_client()
    assert upload(client, SAMPLES[0]).status_code == 303
    old = dataset_url(client)
    admission = app.extensions["resources"]
    original = routes.load_dataset
    spools = []
    actual_file = uploads.TemporaryFile

    def track_spool(**kwargs):
        file = actual_file(**kwargs)
        spools.append(file)
        return file

    def tight_loading(*args, **kwargs):
        admission.measure = lambda: replace(PLENTY, available_memory=16)
        return original(*args, **kwargs)

    monkeypatch.setattr(uploads, "TemporaryFile", track_spool)
    monkeypatch.setattr(routes, "load_dataset", tight_loading)
    reply = replacement(client, SAMPLES[1].read_bytes())
    assert reply.status_code == 503
    assert reply.json["error"]["resources"]["resource"] == "memory"
    assert spools and all(file.closed for file in spools)
    assert dataset_url(client) == old
    assert not admission.active


def test_compressed_input_can_load_with_guarded_expansion():
    app = make_app()
    client = app.test_client()
    response = replacement(client, compress(SAMPLES[0].read_bytes()), name="observation.fits.gz")
    assert response.status_code == 200
    with client.get(dataset_url(client)) as manifest:
        assert manifest.json["observations"][0]["filename"] == "observation.fits.gz"
    assert not app.extensions["resources"].active


def test_concurrent_session_isolation_and_optional_load_limit(monkeypatch):
    app = make_app(FITS_CONCURRENT_LOADS=1)
    first, second = app.test_client(), app.test_client()
    assert upload(first, SAMPLES[0]).status_code == 303
    assert upload(second, SAMPLES[1]).status_code == 303
    old, other = dataset_url(first), dataset_url(second)
    ready = Event()
    release = Event()
    original = routes.load_dataset

    def blocked(*args, **kwargs):
        ready.set()
        assert release.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(routes, "load_dataset", blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(replacement, first, SAMPLES[2].read_bytes(), revision=old.rsplit("/", 1)[-1])
        try:
            assert ready.wait(timeout=5)
            assert second.get(old).status_code == 404
            with second.get(other) as response:
                assert response.status_code == 200
            assert replacement(second, SAMPLES[3].read_bytes()).json["error"]["code"] == "operation_busy"
            assert dataset_url(second) == other
        finally:
            release.set()
        assert future.result(timeout=5).status_code == 200
    assert dataset_url(first) != old
    assert mutation(first, "/close_dataset").status_code == 303
    assert first.get(old).status_code == 404
    with second.get(other) as response:
        assert response.status_code == 200
    assert not app.extensions["resources"].active


def test_science_and_export_admission_and_response_release(monkeypatch):
    app = make_app()
    client = app.test_client()
    assert upload(client, *SAMPLES).status_code == 303
    url = dataset_url(client)
    with client.get(url) as response:
        manifest = response.json
    admission = app.extensions["resources"]
    admission.memory_budget = 300 * 1024
    matrix_url = manifest["dynamic_url"]
    response = client.get(matrix_url)
    assert response.status_code == 503 and response.json["error"]["code"] == "insufficient_resources"
    export_url = manifest["export_urls"]["spectrum"]
    options = dict(selection=[manifest["observations"][0]["id"]], format="csv")
    response = client.post(export_url, json=options)
    assert response.status_code == 503 and response.json["error"]["resources"]["resource"] == "memory"
    assert not admission.active
    admission.memory_budget = None
    response = client.get(matrix_url, buffered=False)
    assert response.status_code == 200
    assert [ticket.operation for ticket in admission.active] == ["science"]
    response.close()
    assert not admission.active
    response = client.post(export_url, json=options, buffered=False)
    assert response.status_code == 200
    assert [ticket.operation for ticket in admission.active] == ["export"]
    response.close()
    assert not admission.active

    def error(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(api, "matrix_data", error)
    assert client.get(matrix_url).status_code == 503
    assert not admission.active


def test_request_with_unannounced_bytes_grows_before_parsing():
    app = make_app(RESOURCE_TEMP_BUDGET=2 * uploads.READ_BLOCK)
    admission = app.extensions["resources"]
    content = BytesIO(b"a" * (2 * uploads.READ_BLOCK))
    with admission.begin("upload", memory=4 * uploads.READ_BLOCK, temp=uploads.READ_BLOCK) as ticket:
        spool = uploads.UploadSpool(content, ticket, None)
        with spool.file:
            assert len(spool.read(uploads.READ_BLOCK)) == uploads.READ_BLOCK
            with pytest.raises(ResourceError, match="temporary storage"):
                spool.read(uploads.READ_BLOCK)
            assert spool.offset == 0
    assert not admission.active


def test_default_workspaces_can_exceed_old_slot_count():
    app = make_app()
    clients = [app.test_client() for _ in range(9)]
    assert all(upload(client, SAMPLES[0]).status_code == 303 for client in clients)
    for client in clients:
        url = dataset_url(client)
        in_flight = client.get(url, buffered=False)
        try:
            assert mutation(client, "/close_dataset").status_code == 303
            assert client.get(url).status_code == 404
            assert in_flight.json["observations"]
        finally:
            in_flight.close()
    assert not app.extensions["resources"].active
