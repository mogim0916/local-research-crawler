"""Small browser stand-in for controller and SDK wire checks. No driver or socket."""

from unittest.mock import AsyncMock, Mock

from local_crawler.browser import RenderedPage
from local_crawler.page_actions import ActionOutcome, ActionResults, ScrapedState
from local_crawler.page_session import Element, SessionAnswer
from local_crawler.page_tools import pages

class Sessions:
    def __init__(self, browser):
        self.browser, self.opened = browser, {}
        self.aclose = AsyncMock()

    def answer(self, key):
        return SessionAnswer(key, self.browser.result, (Element("e2", "button", "Continue", "#go"),), 115)

    async def open(self, url, options):
        await self.browser.render(url, options)
        key = "tab" + str(self.browser.render.await_count)
        self.opened[key] = options
        return self.answer(key)

    async def act(self, key, actions, **kwargs):
        self.browser.act(key, actions, **kwargs)
        return self.answer(key)

    def list(self):
        return [{"session_id": key, "expires_in": 115} for key in self.opened]

    async def close(self, key):
        return self.opened.pop(key, None) is not None



def install_browser_fixture(service):
    """Only used by the synthetic SDK server. The action-site exercises cover the real renderer."""
    browser = service.browser

    def screen(url, actions):
        assert url == "https://books.example/screen"
        clicked = any(a.kind == "click" and (a.selector == "#go" or a.ref == "e2") for a in actions)
        heading = "둘째 화면" if clicked else "첫 화면"
        raw = (f'<html><head><meta charset="utf-8"><title>책</title></head><body><main>'
               f'<h1>{heading}</h1><p>도서 신청은 이번 주입니다.</p>'
               '<button id="go">Continue</button></main></body></html>').encode()
        outcomes = tuple(ActionOutcome(i, a.kind, True) for i, a in enumerate(actions))
        scrapes = tuple(ScrapedState(url, raw) for a in actions if a.kind == "scrape")
        browser.result = RenderedPage(raw, url, True, 1, 2, 100, {}, (),
                                      actions=ActionResults(outcomes=outcomes, scrapes=scrapes))
        return browser.result

    browser.require_enabled = Mock()
    browser.render = AsyncMock(side_effect=lambda url, opts: screen(url, opts.actions))
    browser.act = Mock(side_effect=lambda key, actions, **kwargs: screen(browser.result.final_url, actions))
    pages(service).sessions = Sessions(browser)
