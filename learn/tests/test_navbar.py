from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.helpers import load_worker

worker = load_worker()
PUBLIC = Path(__file__).resolve().parents[1] / "public"
CHROME_URL = "/js/a1-chrome.js"


class NavbarMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.sites = []
        self.scripts = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a1-sites":
            self.sites.append("inline" in attrs)
        if tag == "script":
            self.scripts.append(attrs.get("src"))


@pytest.mark.parametrize("template", ["base.html", "certificate.html"])
async def test_template_wires_desktop_and_mobile_site_pickers(monkeypatch, template):
    async def load_static_text(_env, path):
        return (PUBLIC / path).read_text(encoding="utf-8")

    monkeypatch.setattr(worker, "_load_static_text", load_static_text)
    response = await worker.serve_static(template, None)
    markup = NavbarMarkup(response.body)
    assert markup.sites == [False, True]
    assert CHROME_URL in markup.scripts


def test_server_rendered_record_pages_wire_desktop_and_mobile_site_pickers():
    markup = NavbarMarkup(worker._ssr_nav() + worker._ssr_footer())
    assert markup.sites == [False, True]
    assert CHROME_URL in markup.scripts
