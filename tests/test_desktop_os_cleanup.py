"""Owned synthetic resources only: session shutdown cannot release uncertain work."""
import asyncio
from types import SimpleNamespace
import threading
import time

import pytest

from local_crawler.config import Settings
from local_crawler.desktop import host as module
from local_crawler.desktop.logs import configure_logging


async def test_os_listener_interrupts_startup_wait_and_signals_after_cleanup(monkeypatch):
    from local_crawler.desktop import __main__ as launcher, windows_shutdown
    events = []
    entered = asyncio.Event()

    class Listener:
        callback = None

        def __init__(self, loop):
            pass

        def register(self, callback):
            Listener.callback = callback
            return self

        def complete_shutdown(self):
            events.append('completed')

        def close(self, **kwargs):
            events.append('listener_closed')
            return True

    class WaitingHost:
        system_shutdown = False

        def shutdown(self, *, system_shutdown=False):
            self.system_shutdown = system_shutdown

        async def run(self):
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(.005)
                events.append('cleanup')

    class Logger:
        def warning(self, *args):
            pass

    monkeypatch.setattr(launcher, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(windows_shutdown, 'WindowsSessionShutdown', Listener)
    task = asyncio.create_task(launcher._run_host_with_windows_shutdown(
        WaitingHost(), SimpleNamespace(managed=True), Logger()))
    await asyncio.wait_for(entered.wait(), 1)
    Listener.callback(None)
    await asyncio.wait_for(task, .5)
    assert events == ['cleanup', 'completed', 'listener_closed']


def make_host(tmp_path, *, drained=True, slow_tunnel=False):
    events = []

    class Gate:
        accepting = True

        async def drained(self, **kwargs):
            events.append('drained' if drained else 'busy')
            return drained

    class Manager:
        confirmed = True
        gate = Gate()

        def block(self):
            events.append('blocked')
            self.gate.accepting = False

        async def acquire(self):
            pytest.fail('Already requested stop must not acquire')

        async def finish(self, *, quiesced):
            events.append('released' if quiesced else 'retained')
            return quiesced

    class Tunnel:
        async def stop(self):
            events.append('tunnel_stopping')
            if slow_tunnel:
                await asyncio.Event().wait()
            events.append('tunnel_stopped')
            return True

    class Service:
        async def aclose(self):
            events.append('service_closed')

    class Socket:
        def close(self):
            events.append('socket_closed')

    folder = tmp_path / 'runtime'
    settings = Settings(db_path=tmp_path / 'never-opened.db')
    logger, redactor = configure_logging(folder / 'logs', settings)
    host = module.DesktopHost(settings, folder, b'k' * 32, logger, redactor,
                              managed=Manager(), tunnel=Tunnel(), open_mode='none')
    server = SimpleNamespace(should_exit=False, force_exit=False,
                             config=SimpleNamespace(timeout_graceful_shutdown=10))

    async def server_task():
        try:
            while not server.should_exit:
                await asyncio.sleep(.001)
        finally:
            events.append('server_stopped')

    host.servers = [server]
    host.tasks = [asyncio.create_task(server_task())]
    host.sockets = [Socket()]
    host.owned_service = Service()
    return host, events


async def test_os_shutdown_releases_only_after_owned_resources_quiesce(tmp_path):
    host, events = make_host(tmp_path)
    host.shutdown(system_shutdown=True)
    await host.run()
    assert host.state['state'] == 'stopped'
    assert host.servers[0].config.timeout_graceful_shutdown == .2
    assert events.index('blocked') < events.index('tunnel_stopped') < events.index('drained')
    assert events.index('server_stopped') < events.index('service_closed') < events.index('released')


async def test_short_os_budget_retains_ownership_and_closes_local_resources(tmp_path, monkeypatch):
    monkeypatch.setattr(module, '_SYSTEM_SHUTDOWN_BUDGET', .03)
    host, events = make_host(tmp_path, slow_tunnel=True)
    host.shutdown(system_shutdown=True)
    started = time.monotonic()
    await host.run()
    assert time.monotonic() - started < .4
    assert not host.managed.gate.accepting
    assert 'released' not in events and 'socket_closed' in events
    await asyncio.gather(*host.tasks, return_exceptions=True)
    assert all(task.done() for task in host.tasks)


async def test_os_forced_server_stop_cannot_turn_busy_work_into_release(tmp_path):
    host, events = make_host(tmp_path, drained=False)
    host.shutdown(system_shutdown=True)
    await host.run()
    assert 'busy' in events and 'retained' in events and 'released' not in events


async def test_os_stop_cancels_inflight_claim_before_backend_start(tmp_path):
    host, events = make_host(tmp_path)
    entered, cancelled = asyncio.Event(), asyncio.Event()
    host.managed.confirmed = False

    async def pending_claim():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def finish(*, quiesced):
        events.append('unconfirmed_retained')
        return False

    host.managed.acquire = pending_claim
    host.managed.finish = finish
    task = asyncio.create_task(host.run())
    await asyncio.wait_for(entered.wait(), 1)
    host.shutdown(system_shutdown=True)
    await asyncio.wait_for(task, 1)
    assert cancelled.is_set() and 'released' not in events
    assert 'unconfirmed_retained' in events


async def test_modal_notice_does_not_block_event_loop_or_process_exit():
    entered, release = threading.Event(), threading.Event()

    def modal(*args):
        entered.set()
        release.wait(2)

    class Logger:
        def warning(self, *args):
            pass

    started = time.monotonic()
    thread = module.notify_background(modal, 'Synthetic notice', 'No actual dialog', Logger())
    try:
        await asyncio.wait_for(asyncio.to_thread(entered.wait, .5), 1)
        await asyncio.sleep(.005)
        assert time.monotonic() - started < .5 and thread.is_alive() and thread.daemon
    finally:
        release.set()
        await asyncio.to_thread(thread.join, 1)
