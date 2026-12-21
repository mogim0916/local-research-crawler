"""Alternate input paths must not replace an intact article with a byte range."""
from contextlib import aclosing

import pytest

from local_crawler.browser import BrowserRenderError
from local_crawler.network import FetchResult, PartialResponseError
from test_browser import FakeDriver, SHELL_HTML, URL, make_service, page_html


@pytest.mark.parametrize("status,headers", [(206, {}), (200, {"Content-Range": "bytes 0-299/400"})])
@pytest.mark.parametrize("mode", ["dynamic", "static", "refresh"])
async def test_partial_replacement_preserves_the_existing_scrape(tmp_path, mode, status, headers):
    complete = page_html("<p>" + "Sunday closure applies throughout winter. " * 10 + "</p>", title="Winter hours")
    driver = FakeDriver(status=status, headers=headers)
    service, fetcher, _ = make_service(tmp_path, driver)
    async with aclosing(service):
        fetcher.add(URL, complete.encode())
        original = await service.scrape_url(URL, mode="static", ttl_hours=0)
        target = URL
        if mode == "refresh":
            fetcher.add(URL, b'<meta http-equiv="refresh" content="0;url=/update">')
            target = "https://app.example/update"
        fetcher.responses[target] = FetchResult(target, page_html().encode(), "text/html", status, headers)
        with pytest.raises(BrowserRenderError if mode == "dynamic" else PartialResponseError):
            await service.scrape_url(URL, mode="dynamic" if mode == "dynamic" else "static", ttl_hours=0)
        assert service.read_archive(URL)["markdown"] == original["markdown"]
        assert service.search_archive("closure") and not service.search_archive("Rendered")
        assert driver.renders == int(mode == "dynamic")


async def test_auto_render_checks_ranges_but_never_compares_network_length_to_the_dom(tmp_path):
    shell = SHELL_HTML.replace("</div>", "</div><p>Loading menu items here.</p>")
    driver = FakeDriver(status=206)
    service, fetcher, _ = make_service(tmp_path, driver)
    async with aclosing(service):
        fetcher.add(URL, shell.encode())
        page = await service.scrape_url(URL, mode="auto", ttl_hours=0)
        assert page["rendering"] == "static" and "Loading menu items" in page["markdown"]
        assert not service.search_archive("Rendered")
        driver.status, driver.headers = 200, {"content-length": str(len(shell))}
        page = await service.scrape_url(URL, mode="auto", ttl_hours=0)
        assert page["rendering"] == "browser" and service.search_archive("Rendered")
