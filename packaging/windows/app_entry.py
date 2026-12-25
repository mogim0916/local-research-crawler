"""Small windowed bootstrap: catch missing packaged imports into a local report."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def normal(argv):
    from local_crawler.desktop.__main__ import main as desktop_main, parser
    from local_crawler.desktop.frozen_install import prepare_install
    from local_crawler.desktop.installation import default_install_root, verify_bundle
    args = parser().parse_args(argv)
    if args.archive_seed and (not args.managed or args.action != "launch"):
        raise ValueError("시작본 지정은 공유 앱의 정상 실행에서만 사용할 수 있습니다.")
    bundle = Path(sys.executable).parent.resolve(strict=True)
    manifest = verify_bundle(bundle)
    installed = default_install_root() / ("app-" + manifest["release_id"][:24])
    if args.action == "uninstall-shortcuts":
        raise ValueError("설치된 앱의 바로가기만 수동으로 제거하세요. 보관함과 연결 설정은 별도로 보존됩니다.")
    if args.action == "install-shortcuts" or (args.action == "launch" and bundle != installed.resolve()):
        result = prepare_install(bundle, workspace=args.project_dir.absolute(),
                                 desktop_dir=args.desktop_dir, programs_dir=args.programs_dir,
                                 dry_run=args.dry_run, archive_seed=args.archive_seed)
        if args.action == "install-shortcuts" or args.dry_run:
            return 0
        executable = result["installation"]["executable"]
        # Normal use needs no shell/Python installation. Start the verified EXE
        # directly; it owns its own server and child Job, independent of setup.
        keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE",
                "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMSPEC", "PATHEXT"}
        env = {key: value for key, value in os.environ.items() if key.upper() in keep}
        launch_args = [executable, "launch", "--project-dir", result["workspace"],
                       "--open", args.open_mode, "--backend-port", str(args.backend_port)]
        if args.archive_seed:
            launch_args.append("--archive-seed")
        if args.ui_port is not None:
            launch_args.extend(["--ui-port", str(args.ui_port)])
        if args.bootstrap_out is not None:
            launch_args.extend(["--bootstrap-out", str(args.bootstrap_out.absolute())])
        if args.no_dialogs:
            launch_args.append("--no-dialogs")
        subprocess.Popen(launch_args,
                         cwd=result["workspace"], env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
        return 0
    return desktop_main(argv)


def main():
    if sys.argv[1:] == ["--pdf-page-worker"]:
        from local_crawler._pdf_page_worker import main as render_one
        return render_one()
    if sys.argv[1:2] == ["--ocr-worker"]:
        from local_crawler.ocr_worker import main as recognise
        return recognise(sys.argv[2:])
    if sys.argv[1:2] == ["--pdf-layout-worker"]:
        from local_crawler.pdf_layout_worker import main as read_layout
        return read_layout(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "self-test":
        for stream in ("stdout", "stderr"):
            if getattr(sys, stream) is None:
                setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
        parser = argparse.ArgumentParser()
        parser.add_argument("action")
        parser.add_argument("--report", type=Path, required=True)
        args = parser.parse_args()
        if args.report.exists():
            return 1
        try:
            from local_crawler.desktop.installation import verify_bundle
            verify_bundle(Path(sys.executable).parent)
            from local_crawler.desktop.selftest import run_self_test
            result = run_self_test()
        except Exception as error:
            result = {"status": "failed", "error_type": type(error).__name__, "message": str(error)[:500]}
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        return 0 if result["status"] == "passed" else 1
    try:
        return normal(sys.argv[1:])
    except Exception:
        # Bootstrap exceptions may contain host paths or subprocess state. Do
        # not echo them before the application's redacted logger is ready.
        if "--no-dialogs" not in sys.argv:
            from local_crawler.desktop.winapi import message
            message("로컬 연구 크롤러", "앱을 설치하거나 열지 못했습니다. 배포 파일과 같은 이름의 바로가기 충돌 여부를 확인하세요.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
