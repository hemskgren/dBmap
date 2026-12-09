"""Observations appears in Hub health only when Operations includes the probe."""

from pathlib import Path

PAGE = Path(__file__).resolve().parents[2].joinpath("web", "index.html").read_text(
    encoding="utf-8"
)


def test_observations_row_is_hidden_until_the_probe_is_present() -> None:
    assert 'id="operations-observations-monitoring" hidden' in PAGE
    assert "<th scope=\"row\">Observations</th>" in PAGE
    assert "renderOperationsObservationsMonitoring(availability.components)" in PAGE
    assert "components.observations" in PAGE
    assert "Live" in Path(__file__).resolve().parents[2].joinpath("web", "map", "index.html").read_text(
        encoding="utf-8"
    )
