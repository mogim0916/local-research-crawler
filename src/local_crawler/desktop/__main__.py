"""Launch without a console, or manage user-local shortcuts from the CLI."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time



def _notify(title, text, *, gui):
    if gui and os.name == "nt":
        from .winapi import message
        message(title, text)
    else:
        print(title + ": " + text, file=sys.stderr)


def parser():
    from .packaging import default_workspace, is_frozen
    class AppParser(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError(message)
    value = AppParser(description="로컬 연구 크롤러 앱")
    value.add_argument("action", nargs="?", default="launch",
                       choices=("launch", "stop", "status", "repair-connection",
                                "install-shortcuts", "uninstall-shortcuts"))
    value.add_argument("--project-dir", type=Path,
                       default=default_workspace() if is_frozen() else Path.cwd())
    value.add_argument("--managed", action="store_true", default=is_frozen(),
                       help="비공개 공유 실행 권한과 앱이 소유한 터널 사용")
    value.add_argument("--archive-seed", action="store_true",
                       help="소유자가 지정한 첫 PC에서 기존 보관함을 공유 시작본으로 준비")
    value.add_argument("--state-dir", type=Path, help="검사 또는 별도 설치의 상태 폴더")
    value.add_argument("--ui-port", type=int)
    value.add_argument("--backend-port", type=int, default=8765)
    value.add_argument("--open", dest="open_mode", choices=("default", "none"), default="default")
    value.add_argument("--bootstrap-out", type=Path, help="검사용 1회 시작 URL 파일(사용자 전용)")
    value.add_argument("--desktop-dir", type=Path)
    value.add_argument("--programs-dir", type=Path)
    value.add_argument("--dry-run", action="store_true")
    value.add_argument("--yes", action="store_true", help="소유한 원격 서버의 종료를 명시적으로 확인")
    value.add_argument("--no-dialogs", action="store_true", help="자동 검사에서 오류 대화상자 생략")
    return value


async def _run_host_with_windows_shutdown(host, args, logger):
    watcher = None
    running = asyncio.create_task(host.run())

    def on_system_shutdown(request):
        host.shutdown(system_shutdown=True)
        # Interrupt an unrelated startup/browser await so the bounded cleanup
        # runs during the OS handler's short grace period.
        running.cancel()

    try:
        if args.managed and os.name == "nt":
            from .windows_shutdown import WindowsSessionShutdown
            watcher = WindowsSessionShutdown(asyncio.get_running_loop()).register(on_system_shutdown)
        await running
    except asyncio.CancelledError:
        if not getattr(host, "system_shutdown", False):
            raise
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        if watcher is not None:
            watcher.complete_shutdown()
            if not await asyncio.to_thread(watcher.close, timeout=0.2):
                logger.warning("windows_session_listener_cleanup_unconfirmed")


async def _launch(args, settings, folder, lock, logger, redactor, *, gui):
    from .host import DesktopHost, bounded_browser_open
    from .identity import project_fingerprint
    from .instance import STARTUP_SECONDS, atomic_json, native_request, write_control_key
    from .logs import configure_logging
    # Shared startup includes coordinator/tunnel readiness as well as the UI.
    deadline = time.monotonic() + STARTUP_SECONDS + 10
    fp = project_fingerprint(settings.db_path)
    solo_mode = args.managed and settings.app_sharing == "off"
    if solo_mode and args.archive_seed:
        raise ValueError("공유 시작본을 지정하려면 CRAWLER_APP_SHARING=on으로 앱을 여세요.")
    repair = args.action == "repair-connection"
    while True:
        if lock.acquire():
            try:
                logger, redactor = configure_logging(folder / "logs", settings, redactor=redactor)
                key = write_control_key(folder)
                while True:
                    manager = tunnel = connection_action = archive_sync = solo = None
                    if args.managed:
                        from .archive_sync import ArchiveSync
                        from .connection import ConnectionActions, managed_paths
                        from .managed import ManagedExecution
                        from .profile import PrivateProfileStore
                        from .tunnel import ManagedTunnel
                        from .setup_host import SetupHost
                        private, _ = managed_paths()
                        store = PrivateProfileStore(private)
                        connection = store.load_settings()
                        if repair or (connection is None and not solo_mode):
                            setup = SetupHost(settings, folder, key, logger, redactor, store,
                                              ui_port=args.ui_port, open_mode=args.open_mode,
                                              bootstrap_out=args.bootstrap_out,
                                              repair=repair and connection is not None,
                                              notify=lambda title, text: _notify(title, text, gui=gui))
                            if not await setup.run():
                                return 0
                            connection = store.load_settings()
                            if connection is None:
                                raise ValueError("연결 설정을 확인할 수 없습니다.")
                            key = write_control_key(folder)
                            repair = False
                        if connection is not None:
                            for secret in (connection.coordinator_service_token, connection.coordinator_api_key,
                                           connection.tunnel_api_key):
                                redactor.add(secret)
                            connection_action = ConnectionActions(
                                connection, archive_credentials_provider=store.load_archive_credentials)
                        if solo_mode:
                            from .backup import Solo
                            solo = Solo(settings, folder / "archive", store, connection)
                        else:
                            # A neutral label avoids uploading the user's Windows name.
                            manager = ManagedExecution(store, connection, "크롤러 PC", archive_mode=True)
                            tunnel = ManagedTunnel(connection, folder)
                            archive_sync = ArchiveSync(settings, folder / "archive", store, manager,
                                                       connection, seed=args.archive_seed)
                    host = DesktopHost(
                        settings, folder, key, logger, redactor, ui_port=args.ui_port,
                        backend_port=args.backend_port, open_mode=args.open_mode,
                        bootstrap_out=args.bootstrap_out,
                        managed=manager, tunnel=tunnel, connection_action=connection_action,
                        archive_sync=archive_sync, solo=solo,
                        notify=lambda title, text: _notify(title, text, gui=gui))
                    from .ownership import OwnershipAuthenticationRejected
                    try:
                        await _run_host_with_windows_shutdown(host, args, logger)
                        return 0
                    except OwnershipAuthenticationRejected:
                        # Offer repair only when claim failed BEFORE any local
                        # backend/tunnel was started. Keep the fixed OS mutex and
                        # durable proof through user confirmation, import and retry.
                        if (manager is None or not gui or manager.confirmed
                                or host.owned_service is not None):
                            raise
                        from .winapi import message
                        if not message("크롤러 연결 확인", "공유 연결을 확인하지 못했습니다. "
                                       "새 연결 설정 파일을 가져와 인증값을 복구할까요? "
                                       "기존 기기 신원과 실행 권한 기록은 보존합니다.", confirm=True):
                            return 1
                        key = write_control_key(folder)
                        setup = SetupHost(settings, folder, key, logger, redactor, store,
                                          ui_port=args.ui_port, open_mode=args.open_mode,
                                          bootstrap_out=args.bootstrap_out, repair=True,
                                          notify=lambda title, text: _notify(title, text, gui=gui))
                        if not await setup.run():
                            return 0
                        key = write_control_key(folder)
            finally:
                lock.release()
        if repair:
            raise ValueError("연결 설정을 복구하려면 이 PC의 실행 중인 앱을 먼저 종료하세요.")
        try:
            reply = await native_request(folder, fp, "open", wait=min(1, max(0, deadline - time.monotonic())))
            if args.bootstrap_out:
                atomic_json(args.bootstrap_out, reply)
            if args.open_mode == "default":
                opened = await asyncio.to_thread(bounded_browser_open, reply["url"])
                if not opened:
                    _notify("브라우저를 열지 못했습니다", "다음 앱 주소를 복사해 여세요:\n" + reply["url"], gui=gui)
            if reply.get("update_available"):
                _notify("새 버전이 준비됐습니다", "현재 앱을 종료한 뒤 다시 실행하면 새 버전이 적용됩니다.", gui=gui)
            logger.info("existing_host_opened")
            return 0
        except ValueError:
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(0.1)


def main(argv=None) -> int:
    missing_stdout, missing_stderr = sys.stdout is None, sys.stderr is None
    gui = sys.stdout is None or sys.stderr is None
    # argparse may need streams even before the log directory can be found.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    logger = redactor = None
    try:
        args = parser().parse_args(argv)
        if args.action == "repair-connection":
            args.managed = True
        if args.archive_seed and (not args.managed or args.action != "launch"):
            raise ValueError("시작본 지정은 공유 앱의 정상 실행에서만 사용할 수 있습니다.")
        gui = gui and not args.no_dialogs and args.open_mode != "none"
        from ..config import Settings
        from .identity import project_fingerprint
        from .instance import native_request, runtime_directory
        from .instance_lock import InstanceLock
        from .logs import configure_logging
        if (args.ui_port is not None and not 0 <= args.ui_port <= 65535
                or not 0 <= args.backend_port <= 65535):
            raise ValueError("포트는 0부터 65535 사이여야 합니다.")
        from .packaging import is_frozen
        if is_frozen() and args.action in {"launch", "repair-connection"}:
            args.project_dir.mkdir(parents=True, exist_ok=True)
        project = args.project_dir.resolve(strict=True)
        if not project.is_dir():
            raise ValueError("프로젝트 폴더를 확인하세요.")
        # Resolve optional test paths before changing the working directory.
        for name in ("state_dir", "bootstrap_out", "desktop_dir", "programs_dir"):
            if getattr(args, name) is not None:
                setattr(args, name, getattr(args, name).resolve())
        os.chdir(project)
        settings = Settings.from_env()
        if args.action in {"install-shortcuts", "uninstall-shortcuts"}:
            from .shortcuts import manage_shortcuts
            result = manage_shortcuts(project, settings.db_path, desktop_dir=args.desktop_dir,
                                      programs_dir=args.programs_dir, dry_run=args.dry_run,
                                      uninstall=args.action == "uninstall-shortcuts")
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if args.managed:
            if args.state_dir is not None:
                raise ValueError("공유 실행은 이 PC의 고정된 사용자별 앱 상태 폴더를 사용합니다.")
            from .connection import managed_paths
            _, folder = managed_paths()
        else:
            folder = runtime_directory(settings.db_path, args.state_dir)
        logger, redactor = configure_logging(folder / "logs", settings, role="launcher",
                                             redirect_stdout=missing_stdout, redirect_stderr=missing_stderr)
        lock = InstanceLock(folder)
        if args.action in {"launch", "repair-connection"}:
            return asyncio.run(_launch(args, settings, folder, lock, logger, redactor, gui=gui))
        if lock.acquire():
            lock.release()
            print(json.dumps({"status": "stopped"}))
            return 0
        result = asyncio.run(native_request(folder, project_fingerprint(settings.db_path), "status"))
        if args.action == "stop":
            if result.get("remote_connections_stop_with_app") and not args.yes:
                if gui:
                    from .winapi import message
                    if not message("크롤러 앱 종료", "이 앱이 제공하는 원격 연결도 종료될 수 있습니다. 종료할까요?",
                                   confirm=True):
                        return 0
                else:
                    print(json.dumps({"status": "confirmation_required", "option": "--yes"}))
                    return 2
            result = asyncio.run(native_request(folder, project_fingerprint(settings.db_path), "stop"))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        message = redactor.clean(str(exc)) if redactor else str(exc)
        if logger:
            logger.error("desktop_failed error_type=%s", type(exc).__name__)
        _notify("크롤러 앱을 열지 못했습니다", message, gui=gui)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
