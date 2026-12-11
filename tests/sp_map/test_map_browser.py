"""Browser checks for the map gate and the stamped module."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


class _RecordingHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        self.server.requests.append(path)
        if path == "/display-config.js":
            body = getattr(self.server, "display_config", b"window.SP_MAP_ENABLED = false;\n")
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, fmt, *args):
        return


def _chrome():
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if chrome is None:
        pytest.skip("Chrome or Chromium is required")
    return chrome


def _dump(directory: Path, url: str, config: bytes) -> tuple[str, list[str]]:
    chrome = _chrome()
    profile = tempfile.mkdtemp(prefix="sp-map-chrome-")
    handler = partial(_RecordingHandler, directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.requests = []
    server.display_config = config
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        completed = subprocess.run(
            [
                chrome,
                "--headless",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                f"--user-data-dir={profile}",
                "--virtual-time-budget=4000",
                "--dump-dom",
                url.format(port=server.server_port),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    finally:
        server.shutdown()
        thread.join()
        shutil.rmtree(profile, ignore_errors=True)
    return completed.stdout, list(server.requests)


def test_disabled_map_page_does_not_start_the_engine() -> None:
    page = ROOT / "web" / "map"
    rendered, requests = _dump(
        page,
        "http://127.0.0.1:{port}/index.html",
        b"window.SP_MAP_ENABLED = false;\n",
    )
    assert "Map is disabled" in rendered
    assert not any("leaflet" in path for path in requests)
    assert not any(path.startswith("/api/") for path in requests)
    assert "leaflet-container" not in rendered


def test_enabled_product_page_loads_leaflet() -> None:
    page = ROOT / "web" / "map"
    _rendered, requests = _dump(
        page,
        "http://127.0.0.1:{port}/index.html",
        b"window.SP_MAP_ENABLED = true;\n",
    )
    assert any(path.endswith("leaflet.js") for path in requests)
    assert not any(path.startswith("/api/") for path in requests)


def test_stamped_module_renders_in_the_browser(tmp_path) -> None:
    artifact = os.environ.get("SP_MAP_WEB_ARTIFACT")
    vendor = os.environ.get("SP_MAP_VENDOR_DIR")
    if not artifact or not vendor:
        destination = tmp_path / "artifact"
        subprocess.run(
            ["sh", str(ROOT / "packages" / "sp-map-web" / "build.sh"), str(destination)],
            check=True,
        )
        artifact = destination / "map.js"
        vendor = destination / "leaflet"
    shutil.copyfile(artifact, tmp_path / "map.js")
    for name in ("leaflet.js", "leaflet.css"):
        shutil.copyfile(Path(vendor) / name, tmp_path / name)
    (tmp_path / "index.html").write_text(
        """<!doctype html>
        <html><head>
          <link rel="stylesheet" href="/leaflet.css">
          <style>html,body,#root{height:420px;margin:0}</style>
        </head><body>
          <div id="root"></div>
          <script src="/leaflet.js"></script>
          <script type="module">
            import { createMapView } from '/map.js';
            const label = 'West gate & service yard';
            const markup = '<b>Gate</b><script>window.layerScriptRan = true</' + 'script>'
              + '<img src="/layer-handler-probe.png" onerror="window.layerHandlerRan = true">';
            let currentLabel = label;
            let map;
            L.Map.addInitHook(function () { map = this; });
            const view = createMapView({
              root: document.getElementById('root'),
              tileUrl: null,
              refreshIntervalMs: 100000,
              loadDevices: async () => [{
                device_id: 'pump-a', latitude: 1, longitude: 2,
                status: 'online', lifecycle_state: 'active',
              }, {
                device_id: 'pump-b', latitude: 1, longitude: 2,
                status: 'offline', lifecycle_state: 'active',
              }],
              decorate: () => ({
                badge: '3 (37)', color: '#2457a7', glyph: 'plus',
                details: { 'pump-a': 'Check <inlet> & valve' },
              }),
              layers: [{
                id: 'yard',
                load: async () => [
                  { id: 'marker', kind: 'marker', latitude: 1, longitude: 2 },
                  { id: 'circle', kind: 'circle', latitude: 1, longitude: 2, radius: 25 },
                  { id: 'line', kind: 'polyline', positions: [[1, 2], [1.01, 2.01]] },
                ].map(object => ({ ...object, label: currentLabel })),
              }],
              views: [{ id: 'yard', title: 'Yard', layerIds: ['yard'] }],
            });
            await view.ready;
            document.body.dataset.spMap = document.getElementById('sp-map-status').textContent;
            const count = document.querySelector('.map-pin .count');
            const badge = document.querySelector('.map-pin .consumer-badge');
            const separated = () => badge.getBoundingClientRect().right
              <= count.getBoundingClientRect().left;
            document.body.dataset.separateBadges = String(separated());
            // Exercise the layout with a wider count without mounting millions of devices.
            count.textContent = '1000000';
            document.body.dataset.separateWideCount = String(separated());
            const device = Object.values(map._layers).find(layer =>
              layer instanceof L.Marker && layer.options.icon.options.html.includes('map-pin'));
            device.openPopup();
            const deviceText = device.getPopup().getElement().textContent;
            document.body.dataset.devicePopup = String(
              ['pump-a', 'pump-b', '3 (37)', 'Check <inlet> & valve']
                .every(value => deviceText.includes(value)));
            device.closePopup();

            const select = document.getElementById('sp-map-view');
            select.value = 'yard';
            select.dispatchEvent(new Event('change'));
            await view.refresh();
            const objects = Object.values(map._layers).filter(layer =>
              layer !== device && layer.getPopup?.());
            const showsText = (object, expected) => {
              const content = object.getPopup().getElement()
                .querySelector('.leaflet-popup-content');
              return content.textContent === expected && !content.querySelector('b, script, img');
            };
            const kinds = [L.Marker, L.Circle, L.Polyline];
            const hasAllKinds = objects.length === kinds.length
              && kinds.every(kind => objects.some(object => object instanceof kind));
            document.body.dataset.ordinaryLayerLabels = String(hasAllKinds
              && objects.every(object => {
                object.openPopup();
                return showsText(object, label);
              }));
            currentLabel = markup;
            await view.refresh();
            document.body.dataset.openLayerUpdated = String(
              objects.at(-1)?.getPopup().isOpen() && showsText(objects.at(-1), markup));
            document.body.dataset.literalLayerLabels = String(hasAllKinds
              && objects.every(object => {
                object.openPopup();
                return showsText(object, markup);
              }));
            await new Promise(resolve => setTimeout(resolve, 50));
            document.body.dataset.layerCodeInert = String(
              !window.layerScriptRan && !window.layerHandlerRan);
            view.destroy();
          </script>
        </body></html>
        """,
        encoding="utf-8",
    )
    rendered, requests = _dump(
        tmp_path,
        "http://127.0.0.1:{port}/",
        b"window.SP_MAP_ENABLED = false;\n",
    )
    assert 'data-sp-map="2 devices · 1 site"' in rendered
    assert 'data-separate-badges="true"' in rendered
    assert 'data-separate-wide-count="true"' in rendered
    assert 'data-device-popup="true"' in rendered
    assert 'data-ordinary-layer-labels="true"' in rendered
    assert 'data-open-layer-updated="true"' in rendered
    assert 'data-literal-layer-labels="true"' in rendered
    assert 'data-layer-code-inert="true"' in rendered
    assert "/layer-handler-probe.png" not in requests
    assert not any("tile.openstreetmap.org" in path for path in requests)


def test_controlled_basemap_caches_across_refresh_and_surfaces_http_failures(tmp_path) -> None:
    destination = tmp_path / "artifact"
    subprocess.run(
        ["sh", str(ROOT / "packages" / "sp-map-web" / "build.sh"), str(destination)],
        check=True,
    )
    shutil.copyfile(destination / "leaflet" / "images" / "layers.png", tmp_path / "tile.png")
    (tmp_path / "index.html").write_text("""
        <style>html,body,#root{height:400px;margin:0}</style>
        <link rel="stylesheet" href="/artifact/leaflet/leaflet.css">
        <div id="root"></div>
        <script src="/artifact/leaflet/leaflet.js"></script>
        <script type="module">
          import {createMapView} from '/artifact/map.js';
          const root = document.querySelector('#root');
          const start = url => createMapView({root, loadDevices: async () => [],
            tileProvider: {url, attribution: 'Controlled & credited', maxZoom: 18}});
          const wait = async predicate => {
            for (let i = 0; i < 50; i++) {
              if (predicate()) return true;
              await new Promise(resolve => setTimeout(resolve, 20));
            }
            return false;
          };
          const view = start('/tile.png?z={z}&x={x}&y={y}');
          const imageReady = await wait(() => document.querySelector('.leaflet-tile-loaded'));
          const images = () => [...document.querySelectorAll('.leaflet-tile')];
          const before = images();
          await view.refresh();
          await view.refresh();
          document.body.dataset.stable = String(imageReady && before.length === images().length
            && images().every((image, index) => image === before[index]));
          document.body.dataset.attributed = String(
            document.querySelector('.leaflet-control-attribution').textContent.includes('Controlled & credited'));
          view.destroy();
          const failed = start('/missing.png?z={z}&x={x}&y={y}');
          document.body.dataset.tileError = String(await wait(() =>
            document.querySelector('#sp-map-tile-status').textContent.includes('Basemap tiles unavailable')));
          failed.destroy();
        </script>
        """, encoding="utf-8")
    rendered, requests = _dump(tmp_path, "http://127.0.0.1:{port}/", b"")
    assert 'data-stable="true"' in rendered
    assert 'data-attributed="true"' in rendered
    assert 'data-tile-error="true"' in rendered
    assert "/tile.png" in requests
    assert "/missing.png" in requests
