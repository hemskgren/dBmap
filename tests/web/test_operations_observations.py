"""Observations appears in Hub health only when Operations includes the probe."""

from pathlib import Path

PAGE = Path(__file__).resolve().parents[2].joinpath("web", "index.html").read_text(
    encoding="utf-8"
)


def test_observations_row_is_hidden_until_the_probe_is_present() -> None:
    assert 'id="operations-observations-monitoring" hidden' in PAGE
    assert '<th scope="row">Observations API</th>' in PAGE
    assert '<th scope="row">Hub API</th>' in PAGE
    assert '<th scope="row">API</th>' not in PAGE
    assert 'id="operations-installation-identity"' in PAGE
    assert "status.hub && status.hub.hub_id" in PAGE
    assert "se-sth-01" not in PAGE
    assert PAGE.index("operations-observations-monitoring") < PAGE.index(
        "operations-public-monitoring"
    )
    assert "Endpoint reachability from Operations" in PAGE
    assert "if (service.logs)" in PAGE
    assert "['operations', 'hub-api', 'nginx', 'web', 'mqtt', 'opa']" not in PAGE
    assert "renderOperationsObservationsMonitoring(availability.components)" in PAGE
    assert "components.observations" in PAGE
    assert "Live" in Path(__file__).resolve().parents[2].joinpath("web", "map", "index.html").read_text(
        encoding="utf-8"
    )
