"""拉取 OmniDocBench v1.7 评测资产（GT 标注 + 页面图像）。

用法：
    python download_assets.py --data-dir data [--gt-json /path/OmniDocBench.json]
    python download_assets.py --data-dir data --subset      # 只下子集页
    python download_assets.py --data-dir data --subset --endpoint https://hf-mirror.com

来源默认 HuggingFace opendatalab/OmniDocBench（可用 --endpoint 切 hf-mirror，
或环境变量 OMNIDOCBENCH_HF_ENDPOINT）。GT 文件按 benchmark.GT_SHA256 核对。
图像首次下载后写 data/assets_lock.json（path -> sha256），之后按锁核对不重复下载。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

from benchmark import (  # noqa: E402
    FULL_PAGES,
    GT_FILENAME,
    GT_SHA256,
    HF_DATASET_REPO,
    benchmark_meta,
    read_gt,
    sha256_file,
)

DEFAULT_ENDPOINT = os.environ.get("OMNIDOCBENCH_HF_ENDPOINT", "https://huggingface.co")
_LOCK_NAME = "assets_lock.json"


def _resolve_url(endpoint: str, rev: str, relpath: str) -> str:
    # 图像名含空格等特殊字符（PPT 系列），路径段逐段 quote。
    quoted = quote(relpath, safe="/")
    return f"{endpoint.rstrip('/')}/datasets/{HF_DATASET_REPO}/resolve/{rev}/{quoted}"


def _download(url: str, dest: Path, retries: int = 4, timeout: int = 120) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "mineru-eval"})
            with urllib.request.urlopen(request, timeout=timeout) as resp, open(tmp, "wb") as out:
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    block = resp.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
                    done += len(block)
                    if total and done < total and attempt == 0:
                        pass
            tmp.rename(dest)
            return
        except Exception as exc:  # noqa: BLE001 - retry any transient network error
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"download failed after {retries} attempts: {url}: {last_error}")


def _load_lock(data_dir: Path) -> dict[str, str]:
    lock_path = data_dir / _LOCK_NAME
    if lock_path.exists():
        with open(lock_path, encoding="utf-8") as fh:
            return json.load(fh)
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="资产目录（GT + images/）")
    parser.add_argument("--gt-json", type=Path, default=None, help="本地已有的 GT json（跳过下载，仅核对 sha）")
    parser.add_argument("--subset", action="store_true", help="只下载 subset/manifest.json 列出的页面")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--force", action="store_true", help="忽略已有文件强制重下")
    args = parser.parse_args()

    data_dir: Path = args.data_dir
    images_dir = data_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    gt_path = data_dir / GT_FILENAME
    if args.gt_json:
        gt_path = args.gt_json.resolve()
    elif not gt_path.exists():
        print(f"downloading {GT_FILENAME} ...")
        _download(_resolve_url(args.endpoint, "main", GT_FILENAME), gt_path)
    actual = sha256_file(gt_path)
    if actual != GT_SHA256:
        print(f"GT sha256 mismatch: expected {GT_SHA256}, got {actual}", file=sys.stderr)
        return 2
    gt_entries = read_gt(gt_path)
    if len(gt_entries) != FULL_PAGES:
        print(f"warning: GT has {len(gt_entries)} pages, expected {FULL_PAGES}", file=sys.stderr)

    if args.subset:
        manifest_path = Path(__file__).resolve().parent / "subset" / "manifest.json"
        if not manifest_path.exists():
            print(f"missing subset manifest: {manifest_path} (run make_subset.py first)", file=sys.stderr)
            return 2
        with open(manifest_path, encoding="utf-8") as fh:
            manifest = json.load(fh)
        wanted = [p["image_path"] for p in manifest["pages"]]
    else:
        wanted = [e["page_info"]["image_path"] for e in gt_entries]

    lock = _load_lock(data_dir)
    jobs: list[tuple[str, Path]] = []
    for relpath in wanted:
        dest = images_dir / relpath
        known = lock.get(relpath)
        if known and dest.exists() and not args.force:
            continue
        jobs.append((relpath, dest))

    print(f"benchmark: {benchmark_meta()['name']} {benchmark_meta()['version']}")
    print(f"images to download: {len(jobs)} (already locked: {len(lock)})")

    def fetch(relpath: str) -> str:
        dest = images_dir / relpath
        if not dest.exists() or args.force:
            _download(_resolve_url(args.endpoint, "main", f"images/{relpath}"), dest)
        digest = sha256_file(dest)
        locked = lock.get(relpath)
        if locked and locked != digest:
            raise RuntimeError(f"sha256 drift for {relpath}: lock={locked} actual={digest}")
        return digest

    failures = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(fetch, relpath): relpath for relpath, _ in jobs}
        for future in as_completed(futures):
            relpath = futures[future]
            try:
                lock[relpath] = future.result()
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAILED {relpath}: {exc}", file=sys.stderr)

    tmp_lock = data_dir / (_LOCK_NAME + ".tmp")
    with open(tmp_lock, "w", encoding="utf-8") as fh:
        json.dump(lock, fh, indent=1, sort_keys=True)
    tmp_lock.rename(data_dir / _LOCK_NAME)
    print(f"done. lock: {data_dir / _LOCK_NAME} ({len(lock)} entries, {failures} failures)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())