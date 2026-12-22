"""Read many public URLs with several readers and report where pages are lost.

Never reads .env. Method, status meanings and limits: docs/benchmarks/STAGE1_PAGE_READING.md
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import _page_bench as bench  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description="여러 읽기 방식으로 공개 페이지를 비교합니다.")
    sub = top.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="URL 을 읽어 결과를 이어 씁니다(다시 실행하면 이어서 합니다).")
    run.add_argument("--urls", type=Path, default=ROOT / "docs/benchmarks/stage1-page-reading/urls.tsv")
    run.add_argument("--out", type=Path, default=ROOT / "tmp/page-bench")
    run.add_argument("--arms", default="static,auto", help="쉼표로 구분: " + ", ".join(bench.ARMS))
    run.add_argument("--firecrawl-local", type=Path, help="firecrawl-local 실행 파일 경로(없으면 건너뜀)")
    run.add_argument("--firecrawl-local-args", default='["scrape","{url}"]', help="JSON 문자열 배열, {url} 치환")
    run.add_argument("--firecrawl-cloud", action="store_true", help="유료 클라우드 호출 허용(--max-credits 필수)")
    run.add_argument("--max-credits", type=int, help="이 출력 폴더 전체에서 쓸 수 있는 크레딧 상한")
    run.add_argument("--browser-executable", default="", help="auto/dynamic 이 쓸 Chromium 계열 실행 파일")
    run.add_argument("--no-browser", action="store_true", help="auto 를 브라우저 없이 실행(기록에 남음)")
    run.add_argument("--shard", default="1/1", help="i/n, 호스트 단위로 나눕니다")
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--interval", type=float, default=1.5, help="같은 호스트 요청 사이 최소 초(1.5 이상)")
    run.add_argument("--max-per-host", type=int, default=20)
    run.add_argument("--timeout", type=float, default=90.0, help="URL 하나와 대상 하나의 제한 초")
    run.add_argument("--budget-seconds", type=float, help="전체 시간 예산")
    run.add_argument("--thin-chars", type=int, default=200)
    report = sub.add_parser("report", help="결과를 JSON, Markdown, 가린 검토 파일로 만듭니다.")
    report.add_argument("--out", type=Path, default=ROOT / "tmp/page-bench")
    report.add_argument("--worst", type=int, default=30)
    report.add_argument("--seed", type=int, default=0)
    report.add_argument("--review-samples", type=int, default=40)
    return top


def selected_arms(args) -> list[str]:
    names = list(dict.fromkeys(name.strip() for name in args.arms.split(",") if name.strip()))
    if unknown := [name for name in names if name not in bench.ARMS]:
        raise bench.BenchError("알 수 없는 비교 대상: " + ", ".join(unknown))
    if args.firecrawl_local and "firecrawl-local" not in names:
        names.append("firecrawl-local")
    if "firecrawl-local" in names and not args.firecrawl_local:
        print("firecrawl-local 경로가 없어 건너뜁니다.", file=sys.stderr)
        names.remove("firecrawl-local")
    if "firecrawl-cloud" in names and not args.firecrawl_cloud:
        raise bench.BenchError("firecrawl-cloud 는 --firecrawl-cloud 로 명시해야 합니다.")
    if args.firecrawl_cloud:
        if args.max_credits is None or args.max_credits < 1:
            raise bench.BenchError("--firecrawl-cloud 에는 1 이상의 --max-credits 가 필요합니다.")
        if "firecrawl-cloud" not in names:
            names.append("firecrawl-cloud")
    if "dynamic" in names and args.no_browser:
        raise bench.BenchError("dynamic 은 브라우저가 필요합니다.")
    return names


async def run(args, *, service_factory=None) -> dict:
    names = selected_arms(args)
    items = bench.load_urls(args.urls)
    shard = bench.parse_shard(args.shard)
    cloud = local = None
    args.out.mkdir(parents=True, exist_ok=True)
    if "firecrawl-local" in names:
        if not args.firecrawl_local.is_file():
            raise bench.BenchError("firecrawl-local 실행 파일이 없습니다.")
        try:
            template = json.loads(args.firecrawl_local_args)
            assert isinstance(template, list) and all(isinstance(item, str) for item in template)
        except (ValueError, AssertionError):
            raise bench.BenchError("--firecrawl-local-args 는 JSON 문자열 배열이어야 합니다.") from None
        local = bench.LocalBinaryArm([str(args.firecrawl_local.resolve())], template)
    if "firecrawl-cloud" in names:
        ledger = bench.CreditLedger(args.out, "{}of{}".format(*shard), args.max_credits)
        cloud = bench.CloudArm(os.environ.get("FIRECRAWL_API_KEY", "").strip(), ledger)
    with TemporaryDirectory(prefix="page-bench-", ignore_cleanup_errors=True) as temporary:
        browser = not args.no_browser and bool({"auto", "dynamic"} & set(names))
        service = (service_factory or make_service)(Path(temporary), args, browser)
        try:
            if browser:
                status = await service.browser.probe()
                if not status.get("available"):
                    raise bench.BenchError("브라우저를 시작할 수 없습니다. --browser-executable 을 지정하거나 "
                                           "--no-browser 로 실행하세요.")
                pace_renders(service, args.interval)
            arms = {}
            for name in names:
                arms[name] = (local if name == "firecrawl-local" else cloud if name == "firecrawl-cloud"
                              else bench.ServiceArm(service, name))
            runner = bench.Runner(
                args.out, arms, service.fetcher.check_robots, shard=shard, interval=args.interval,
                concurrency=args.concurrency, per_host_cap=args.max_per_host, timeout=args.timeout,
                budget=args.budget_seconds, thin_chars=args.thin_chars,
                progress=lambda message: print(message, file=sys.stderr))
            bench.append_jsonl(args.out / "runs.jsonl", {
                "arms": names, "browser": browser, "shard": args.shard, "interval": args.interval,
                "concurrency": args.concurrency, "max_per_host": args.max_per_host, "timeout": args.timeout,
                "thin_chars": args.thin_chars})
            return await runner.run(items)
        finally:
            try:
                await asyncio.wait_for(service.aclose(), 30)
            except TimeoutError:
                print("서비스 정리가 30초 안에 끝나지 않았습니다.", file=sys.stderr)
            finally:
                if cloud:
                    await cloud.aclose()


def make_service(directory: Path, args, browser: bool):
    """A throwaway archive with originals off. Settings are built directly, so no .env is read."""
    from local_crawler.config import MAX_BROWSER_CONCURRENCY, Settings
    from local_crawler.network import SafeFetcher
    from local_crawler.service import CrawlerService

    settings = Settings(db_path=directory / "archive.db", document_root=directory / "inbox",
                        keep_originals="off", decisions_api="off", browser=browser,
                        browser_executable=args.browser_executable,
                        browser_concurrency=min(args.concurrency, MAX_BROWSER_CONCURRENCY))
    fetcher = SafeFetcher(max_bytes=settings.max_download_bytes, interval=args.interval)
    return CrawlerService(settings, fetcher=fetcher, allow_local_files=False)


def pace_renders(service, interval: float) -> None:
    """Keep the gap between auto's static request and its browser navigation to the same host."""
    render = service.browser.render

    async def paced(url, *args, **kwargs):
        await asyncio.sleep(interval)
        return await render(url, *args, **kwargs)

    service.browser.render = paced


def report(args) -> None:
    if not args.out.is_dir():
        raise bench.BenchError("출력 폴더가 없습니다.")
    result = bench.build_report(args.out, args.worst)
    (args.out / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.out / "report.md").write_text(bench.render_markdown(result), encoding="utf-8", errors="replace")
    count = bench.write_review(args.out, args.seed, args.review_samples)
    print(f"report.json, report.md, review/review.md({count}건), review-key.json 을 {args.out} 에 썼습니다.")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parser().parse_args(argv)
    try:
        if args.command == "report":
            report(args)
            return 0
        summary = asyncio.run(run(args))
    except bench.BenchError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("중단했습니다. 같은 명령으로 이어서 실행할 수 있습니다.", file=sys.stderr)
        return 130
    print(json.dumps(summary, ensure_ascii=False))
    return 130 if summary["interrupted"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
