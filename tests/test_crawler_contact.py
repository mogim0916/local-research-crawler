"""The operator may name a contact; nothing is ever inferred or sent without it."""

import httpx
import pytest

from local_crawler.browser import BrowserRenderer
from local_crawler.config import Settings
from local_crawler.network import USER_AGENT, SafeFetcher, contact_user_agent


async def _public(host, port):
    return ["93.184.216.34"]


@pytest.mark.parametrize("contact", ["reader@example.org", "https://example.org/about-this-bot"])
async def test_every_page_and_robots_request_names_the_contact(contact):
    seen = []

    def reply(request):
        seen.append(request.headers["User-Agent"])
        return httpx.Response(200, text="User-agent: *\nAllow: /" if request.url.path == "/robots.txt" else "<p>ok</p>",
                              headers={"Content-Type": "text/html"})

    fetcher = SafeFetcher(transport=httpx.MockTransport(reply), resolver=_public, interval=0, contact=contact)
    await fetcher.fetch("https://site.example.org/page")
    await fetcher.aclose()
    assert len(seen) == 2 and all(contact in agent and agent.startswith("LocalResearchCrawler/") for agent in seen)
    assert "Mozilla" not in seen[0] and "bot" in seen[0]


def test_no_contact_keeps_the_previous_identity():
    assert contact_user_agent("") == contact_user_agent("  ") == USER_AGENT
    assert SafeFetcher().user_agent == USER_AGENT and "@" not in USER_AGENT


@pytest.mark.parametrize("contact", [
    "not a contact", "a@b", "ftp://example.org/x", "https://user:pw@example.org/", "https://example.org/)x",
    "me@example.org\r\nCookie: a=b", "https://example.org/" + "x" * 200, "이름@example.org",
])
def test_unusable_contacts_are_refused(contact):
    with pytest.raises(ValueError, match="CRAWLER_CONTACT"):
        contact_user_agent(contact)


def test_setting_reaches_the_browser_and_stays_out_of_repr(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CRAWLER_CONTACT", "reader@example.org")
    settings = Settings.from_env()
    assert settings.crawler_contact == "reader@example.org" and "reader@example.org" not in repr(settings)
    fetcher = SafeFetcher(contact=settings.crawler_contact)
    driver = BrowserRenderer(settings, fetcher)._get_driver()
    assert driver._user_agent == fetcher.user_agent
