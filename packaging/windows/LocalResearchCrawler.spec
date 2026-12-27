# Public-code-only onedir build; user settings and the source checkout are not data files.
import os
from importlib.util import find_spec
from pathlib import Path
import runpy
import ssl
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

source = Path(os.environ["LRC_BUILD_SOURCE"]).resolve()
datas, binaries, hiddenimports = [], [], []
runtime_policy = runpy.run_path(str(source / "packaging/windows/runtime_ssl.py"))[
    "collect_runtime_ssl_policy"](Path(ssl.__file__))
datas += [(item["source_path"], ".") for item in runtime_policy["policies"]]
# Text recognition and the browser are optional extras: the app has them if the build environment has them.
extras = [name for name in ("onnxruntime", "cv2", "numpy", "PIL", "playwright") if find_spec(name) is not None]
for package in ("local_crawler", "fastmcp", "mcp", "trafilatura", "courlan", "htmldate",
                "dateparser", "certifi", "jsonschema_specifications", "ddgs", "primp",
                "fontTools", "lxml", "lupa", "docket", "burner_redis", "pypdfium2", "pypdfium2_raw", "python_calamine", *extras):
    if package in {"burner_redis", "python_calamine"} and find_spec(package) is None:
        raise RuntimeError(f"The pinned package {package} is missing")
    data, binary, hidden = collect_all(package, include_py_files=False,
        filter_submodules=lambda name: not (name.endswith(".__main__") or ".cli" in name))
    datas += data
    binaries += binary
    hiddenimports += hidden
for package in ("uvicorn", "anyio", "keyring.backends"):
    hiddenimports += collect_submodules(package)
for package in ("local-crawler", "fastmcp"):
    datas += copy_metadata(package, recursive=True)
# pip's local installation provenance contains build-machine paths, not runtime data.
datas = [item for item in datas if not item[0].replace("\\", "/").endswith("/direct_url.json")]
a = Analysis([str(source / "packaging/windows/app_entry.py")],
    pathex=[str(source / "src")], binaries=binaries, datas=datas,
    hiddenimports=sorted(set(hiddenimports)), hookspath=[], hooksconfig={},
    runtime_hooks=[], excludes=["tkinter"], noarchive=False, optimize=0)
# Metadata hooks may add it again after collect_all. Never ship pip's local path.
a.datas = [item for item in a.datas if not item[0].replace("\\", "/").endswith("/direct_url.json")]
if not any(item[0].replace("\\", "/").startswith("burner_redis/")
           and item[0].lower().endswith(".pyd") for item in a.binaries):
    raise RuntimeError("The in-process MCP task backend extension was not collected")
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [("X utf8", None, "OPTION")], exclude_binaries=True,
    name="LocalResearchCrawler", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False, disable_windowed_traceback=True,
    icon=str(source / "src/local_crawler/desktop/assets/app.ico"))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="LocalResearchCrawler")
