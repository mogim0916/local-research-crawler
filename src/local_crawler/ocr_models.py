"""The network files the text recognition needs: where they come from, how they are checked, how they are installed.

They are downloaded only when the user runs `python -m local_crawler.ocr_models`; reading never fetches anything.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import sys

from .document_base import DocumentParseError

INSTALL_COMMAND = "python -m local_crawler.ocr_models"
_HOST = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/"


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    purpose: str
    address: str
    size: int
    sha256: str
    licence: str = "Apache-2.0 (PaddleOCR; ONNX files of RapidOCR)"

    def problem(self, folder: Path) -> str:
        """Why the file in `folder` cannot be used; empty when it is exactly the published one."""
        try:
            with (folder / self.name).open("rb") as file:
                if os.fstat(file.fileno()).st_size != self.size:
                    return "크기가 다릅니다"
                return "" if sha256(file.read(self.size + 1)).hexdigest() == self.sha256 else "SHA-256이 다릅니다"
        except FileNotFoundError:
            return "파일이 없습니다"
        except OSError:
            return "파일을 읽을 수 없습니다"


DETECT = Model("PP-OCRv6_det_small.onnx", "글자 줄 찾기", _HOST + "PP-OCRv6/det/PP-OCRv6_det_small.onnx", 9929594,
               "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f")
KOREAN = Model("korean_PP-OCRv5_rec_mobile.onnx", "한글 읽기",
               _HOST + "PP-OCRv5/rec/korean_PP-OCRv5_rec_mobile.onnx", 13488748,
               "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b")
GENERAL = Model("PP-OCRv6_rec_small.onnx", "한자·기호·로마자 읽기", _HOST + "PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
                21234383, "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884")
MODELS = (DETECT, KOREAN, GENERAL)


def models_folder() -> Path:
    """`CRAWLER_OCR_MODELS`, else a folder of this user outside the project, shared by every version of the app."""
    chosen = os.environ.get("CRAWLER_OCR_MODELS", "").strip()
    if chosen:
        return Path(chosen)
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) / "LocalResearchCrawler" if base else Path.home() / ".local-research-crawler") / "ocr-models"


def install_models(folder: Path, *, fetch: Callable[[str, int], bytes]) -> list[Path]:
    """Bring every missing or damaged file; `fetch(address, most_bytes)` returns the body.

    A file gets its name only after size and hash are right, so a half or wrong download is never used.
    """
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for model in MODELS:
        path = folder / model.name
        if model.problem(folder):
            content = fetch(model.address, model.size)
            if len(content) != model.size or sha256(content).hexdigest() != model.sha256:
                raise DocumentParseError(f"ocr_model_mismatch: 내려받은 {model.name}의 크기나 SHA-256이 달라 버렸습니다.",
                                         code="unsupported_format")
            part = path.with_name(f"{path.name}.{os.getpid()}.part")
            try:
                part.write_bytes(content)
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)
        paths.append(path)
    return paths


def download() -> list[Path]:
    """Bring what is missing from the publisher. Raises ValueError or OSError with the reason."""
    import asyncio
    from .network import SafeFetcher

    async def bring() -> list[Path]:
        fetcher = SafeFetcher(max_bytes=max(model.size for model in MODELS) + 65536, timeout=600)
        loop = asyncio.get_running_loop()

        async def get(address: str, most: int) -> bytes:
            # The publisher's robots.txt counts. It then hands the file over to its own file store, which knows
            # signed addresses only and answers 403 to everything else, robots.txt included.
            await fetcher.check_robots(address)
            return (await fetcher.fetch(address, respect_robots=False, max_bytes=most + 65536)).content

        def fetch(address: str, most: int) -> bytes:
            print("내려받는 중:", address, flush=True)
            return asyncio.run_coroutine_threadsafe(get(address, most), loop).result()

        try:
            return await asyncio.to_thread(install_models, models_folder(), fetch=fetch)
        finally:
            await fetcher.aclose()

    return asyncio.run(bring())


def main() -> int:
    try:
        paths = download()
    except (ValueError, OSError) as exc:
        print("설치하지 못했습니다:", exc, file=sys.stderr)
        return 1
    print("\n".join(["글자 인식 모델을 확인했습니다.", *map(str, paths)]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
