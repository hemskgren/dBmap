"""Contract checks for the always-visible device registration subtab."""

from html.parser import HTMLParser
from pathlib import Path

DEVICE_UI = Path(__file__).resolve().parents[2] / "packages" / "sp-device-web" / "src" / "device.js"
PANEL_ID = "device-registration-panel"
FORM_CONTROL_IDS = {
    "node-type",
    "create-owner-type",
    "create-owner-id",
    "wifi-ssid",
    "wifi-password",
    "registration-route",
}


class RegistrationPanelParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str | None]] = []
        self.panel_tag: str | None = None
        self.panel_hidden = True
        self.has_direct_summary = False
        self.form_controls_in_panel: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        element_id = attributes.get("id")
        if element_id == PANEL_ID:
            self.panel_tag = tag
            self.panel_hidden = "hidden" in attributes
        if (
            tag == "summary"
            and self.stack
            and self.stack[-1] == ("details", PANEL_ID)
        ):
            self.has_direct_summary = True
        if (
            tag in {"input", "select", "textarea"}
            and element_id in FORM_CONTROL_IDS
            and any(parent_id == PANEL_ID for _, parent_id in self.stack)
        ):
            self.form_controls_in_panel.add(element_id)

        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append((tag, element_id))

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return


def test_registration_subtab_is_always_visible_and_contains_form() -> None:
    parser = RegistrationPanelParser()
    parser.feed(DEVICE_UI.read_text(encoding="utf-8"))

    assert parser.panel_tag == "div"
    assert not parser.panel_hidden
    assert not parser.has_direct_summary
    assert parser.form_controls_in_panel == FORM_CONTROL_IDS


def test_local_web_registration_copy_is_unchanged() -> None:
    text = DEVICE_UI.read_text(encoding="utf-8")
    assert "Register device and continue" in text
    assert "Device registration unavailable. Hub" not in text
    assert "not currently configured to accept external devices" not in text
