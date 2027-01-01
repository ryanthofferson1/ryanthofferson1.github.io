#!/usr/bin/env python3
"""Cache every IPTV preset playlist into the repo (`m3u/` folder).

Run daily by GitHub Actions:
  * VN0 = download + verify + decrypt `vxm.enc` (see decrypt_vxm.py)
  * 25 presets = download the source M3U and save it as `m3u/<name>.m3u`
  * TV360 = extracted automatically from the VN4 source (its TV360+1..15 and
    TV360 Promo entries) and saved as `m3u/tv360.m3u`

The player then loads `m3u/<name>.m3u` from GitHub raw (CORS `*`) instead of
calling the upstream servers from the browser.

Robustness rules:
  * a download is only accepted if it is HTTP 200, not HTML and contains at
    least one `#EXTINF` line (same check the player uses)
  * failed downloads never overwrite the previous cached file
  * files are only rewritten when their bytes changed (no empty commits)
  * VN0 keeps the VXMENC3 signature + counter rollback protection; a VN0
    failure makes the script exit with code 1 so the Actions run turns red
  * any other source failure is reported as a warning and the old cache is
    kept (exit code stays 0)

Requires: Python 3.9+ and `pip install cryptography` (same as decrypt_vxm.py).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import http.client
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# decrypt_vxm.py lives next to this script; import it as a module.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import decrypt_vxm as vxm  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_OUT_DIR = "m3u"
DEFAULT_MAX_BYTES = 32 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; PlaylistCache/1.0)"

# (display name shown in the player, cached filename inside m3u/, source URL)
# The first entry has source None: it is produced by decrypting vxm.enc.
PLAYLISTS: list[tuple[str, str, str | None]] = [
    ("Bộ kênh VN0", "vn0.m3u", None),
    ("Bộ kênh VN1", "vn1.m3u", "https://raw.githubusercontent.com/khanh71/All-In-One-IPTV/main/http-iptv.m3u"),
    ("Bộ kênh VN2", "vn2.m3u", "https://iptv-org.github.io/iptv/countries/vn.m3u"),
    ("Bộ kênh VN3", "vn3.m3u", "https://raw.githubusercontent.com/giangnam0201/All-In-One-IPTV/refs/heads/main/channels.m3u"),
    ("Bộ kênh VN4", "vn4.m3u", "https://raw.githubusercontent.com/vuminhthanh12/vuminhthanh12/refs/heads/main/vmttv"),
    ("Bộ kênh VN5", "vn5.m3u", "https://nexonic-technologies.github.io/nexonic-iptv/playlists/countries/vn.m3u"),
    ("Bộ kênh VN6", "vn6.m3u", "https://raw.githubusercontent.com/vietng228/m3u/main/new.m3u"),
    ("Bộ kênh VN7", "vn7.m3u", "https://www.free-codecs.com/tv/vn.m3u"),
    ("Bộ kênh VN8", "vn8.m3u", "https://dl.dropboxusercontent.com/s/o5vygit34v9ryly71gam4/coban66.m3u?rlkey=auyoon54hfubajt16nc7u7dbn&st=70gyvtcu&dl=0"),
    ("Free-TV (HD chọn lọc)", "free-tv.m3u", "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"),
    ("Quốc tế · Tiếng Anh", "intl-english.m3u", "https://iptv-org.github.io/iptv/languages/eng.m3u"),
    ("Phim ảnh (Movies)", "movies.m3u", "https://iptv-org.github.io/iptv/categories/movies.m3u"),
    ("Phim bộ (Series)", "series.m3u", "https://iptv-org.github.io/iptv/categories/series.m3u"),
    ("Thể thao (Sports)", "sports.m3u", "https://iptv-org.github.io/iptv/categories/sports.m3u"),
    ("Thiếu nhi (Kids)", "kids.m3u", "https://iptv-org.github.io/iptv/categories/kids.m3u"),
    ("Hoạt hình (Animation)", "animation.m3u", "https://iptv-org.github.io/iptv/categories/animation.m3u"),
    ("Âm nhạc (Music)", "music.m3u", "https://iptv-org.github.io/iptv/categories/music.m3u"),
    ("Tin tức (News)", "news.m3u", "https://iptv-org.github.io/iptv/categories/news.m3u"),
    ("Tài liệu (Documentary)", "documentary.m3u", "https://iptv-org.github.io/iptv/categories/documentary.m3u"),
    ("Giải trí (Entertainment)", "entertainment.m3u", "https://iptv-org.github.io/iptv/categories/entertainment.m3u"),
    ("Cartoon FPT (.m3u8)", "cartoon-fpt.m3u", "http://fpt.vthanhtivi.pw/cartoon/index.m3u8"),
    ("Nhật Bản (JP)", "jp.m3u", "https://iptv-org.github.io/iptv/countries/jp.m3u"),
    ("Hàn Quốc (KR)", "kr.m3u", "https://iptv-org.github.io/iptv/countries/kr.m3u"),
    ("Mỹ (US)", "us.m3u", "https://iptv-org.github.io/iptv/countries/us.m3u"),
    ("Anh (UK)", "uk.m3u", "https://iptv-org.github.io/iptv/countries/uk.m3u"),
    ("Singapore (SG)", "sg.m3u", "https://iptv-org.github.io/iptv/countries/sg.m3u"),
    ("Quốc tế · đầy đủ (10.000+)", "intl-all.m3u", "https://iptv-org.github.io/iptv/index.m3u"),
]

# TV360 (TV360+1..15 + TV360 Promo) is not a separate upstream playlist: it is
# the TV360 group inside the VN4 source list. It is rebuilt every run by
# filtering that source, so it updates automatically with VN4 and the root
# repository no longer needs a tv360.m3u file.
TV360_SOURCE = "https://raw.githubusercontent.com/vuminhthanh12/vuminhthanh12/refs/heads/main/vmttv"


def log(msg: str, *, warn: bool = False) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tag = "WARN " if warn else "INFO "
    stream = sys.stderr if warn else sys.stdout
    print(f"{stamp} {tag} {msg}", file=stream, flush=True)


@dataclass
class Result:
    name: str
    file: str
    source: str
    status: str = "unchanged"      # updated | new | unchanged | failed
    size: int = 0
    channels: int = 0
    sha256: str = ""
    error: str = ""
    kept_old: bool = False
    critical: bool = False


class FetchError(Exception):
    """A playlist could not be downloaded or failed validation."""


class _Retryable(FetchError):
    """Temporary failure (429, 408 or 5xx)."""


def write_if_changed(path: Path, data: bytes) -> bool:
    """Atomically write `data` unless the file already has exactly these bytes."""
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    vxm.atomic_write(path, data)
    return True


# --------------------------------------------------------------------------- #
# Download + validation for the plain (non-VXM) playlist sources
# --------------------------------------------------------------------------- #
def _get_once(url: str, timeout: float, max_bytes: int) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise FetchError(f"HTTP {resp.status}")
            content_type = (resp.headers.get("Content-Type") or "").lower()
            body = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (408, 425, 429) or code >= 500:
            raise _Retryable(f"HTTP {code}") from None
        raise FetchError(f"HTTP {code}") from None
    if "text/html" in content_type:
        raise FetchError(f"server returned text/html ({content_type})")
    if len(body) > max_bytes:
        raise FetchError(f"response is larger than {max_bytes} bytes")
    if not body:
        raise FetchError("empty response body")
    return body


def download_playlist(
    url: str, *, retries: int, backoff_ms: int, timeout: float, max_bytes: int
) -> bytes:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise FetchError(f"unsupported URL scheme: {url}")
    last: object = None
    for attempt in range(retries + 1):
        if attempt:
            delay = min(30.0, (backoff_ms / 1000.0) * (2 ** min(attempt - 1, 20)))
            time.sleep(delay)
        try:
            return _get_once(url, timeout, max_bytes)
        except _Retryable as exc:
            last = exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            last = exc
    raise FetchError(f"download failed after {retries + 1} attempt(s): {last}")


def check_playlist(body: bytes) -> int:
    """Validate M3U content and return the number of #EXTINF channels."""
    head = body[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    for marker in (b"<!doctype html", b"<html", b"<head", b"<body", b"<?xml"):
        if head.startswith(marker):
            raise FetchError("response looks like an HTML/XML page, not a playlist")
    if b"#EXTM3U" not in body and b"#EXTINF" not in body:
        raise FetchError("response has no #EXTM3U / #EXTINF markers")
    text = body.decode("utf-8", "replace")
    channels = sum(1 for line in text.splitlines() if line.lstrip().startswith("#EXTINF"))
    if channels == 0:
        raise FetchError("playlist contains no #EXTINF channels")
    return channels


# --------------------------------------------------------------------------- #
# Per-playlist workers
# --------------------------------------------------------------------------- #
def process_url(
    item: tuple[str, str, str],
    out_dir: Path,
    *,
    retries: int,
    backoff_ms: int,
    timeout: float,
    max_bytes: int,
) -> Result:
    name, filename, url = item
    target = out_dir / filename
    result = Result(name=name, file=filename, source=url)
    try:
        body = download_playlist(
            url, retries=retries, backoff_ms=backoff_ms, timeout=timeout, max_bytes=max_bytes
        )
        result.channels = check_playlist(body)
        old_exists = target.exists()
        changed = write_if_changed(target, body)
        result.size = len(body)
        result.sha256 = hashlib.sha256(body).hexdigest()
        result.status = ("new" if not old_exists else "updated") if changed else "unchanged"
    except Exception as exc:  # noqa: BLE001 - one bad source must not stop the others
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, FetchError) else str(exc)
        result.kept_old = target.is_file() and target.stat().st_size > 0
    return result


def process_vn0(
    out_dir: Path,
    *,
    vxm_url: str,
    state_path: Path | None,
    enc_path: Path,
    compat_path: Path | None,
    save_enc: bool,
    retries: int,
    backoff_ms: int,
    timeout: float,
) -> Result:
    name, filename, _ = PLAYLISTS[0]
    target = out_dir / filename
    result = Result(name=name, file=filename, source="decrypt(vxm.enc)")
    try:
        data = vxm.download(
            vxm_url,
            retries=retries,
            backoff_ms=backoff_ms,
            timeout=timeout,
            max_bytes=vxm.DEFAULT_MAX_BYTES,
        )
        plain, info = vxm.verify_and_decrypt(data)

        previous = vxm.read_counter(state_path) if state_path else 0
        if previous > 0 and info["counter"] < previous:
            raise vxm.VxmError(
                f"rollback protection: playlist counter {info['counter']} is older "
                f"than last accepted counter {previous}"
            )

        old_exists = target.exists()
        changed = write_if_changed(target, plain)
        if save_enc:
            write_if_changed(enc_path, data)
        if compat_path is not None:
            write_if_changed(compat_path, plain)
        if state_path:
            write_if_changed(state_path, f"{max(previous, info['counter'])}\n".encode("ascii"))

        result.size = len(plain)
        result.channels = info["channels"]
        result.sha256 = hashlib.sha256(plain).hexdigest()
        result.status = ("new" if not old_exists else "updated") if changed else "unchanged"
        log(
            f"VXMENC3 verified: counter={info['counter']} (was {previous}), "
            f"AES-GCM ok, {info['channels']} channels"
        )
    except (vxm.VxmError, OSError) as exc:
        result.status = "failed"
        result.error = str(exc)
        result.kept_old = target.is_file() and target.stat().st_size > 0
        result.critical = True
    return result


def extract_tv360(body: bytes) -> bytes:
    """Keep the TV360+ entries (TV360+1..15 and TV360 Promo) from the VN4 list."""
    text = body.decode("utf-8", "replace")
    blocks = re.split(r"(?m)(?=^#EXTINF)", text)
    wanted: list[str] = []
    for block in blocks:
        if not block.lstrip("\ufeff").startswith("#EXTINF"):
            continue
        first_line = block.splitlines()[0].lstrip("\ufeff")
        match = re.search(r'tvg-id="([^"]*)"', first_line)
        tvg_id = match.group(1) if match else ""
        title = first_line.rsplit(",", 1)[-1].strip()
        if tvg_id.startswith("tv360plus") or title.startswith("TV360"):
            wanted.append("\n".join(line.rstrip() for line in block.strip("\r\n").splitlines()))
    if not wanted:
        raise FetchError("no TV360 entries found in the source playlist")
    return ("#EXTM3U\n" + "\n".join(wanted) + "\n").encode("utf-8")


def process_derived(
    item: tuple[str, str, str, str, Callable[[bytes], bytes]],
    out_dir: Path,
    *,
    retries: int,
    backoff_ms: int,
    timeout: float,
    max_bytes: int,
) -> Result:
    name, filename, url, description, transform = item
    target = out_dir / filename
    result = Result(name=name, file=filename, source=f"{description} ({url})")
    try:
        source_body = download_playlist(
            url, retries=retries, backoff_ms=backoff_ms, timeout=timeout, max_bytes=max_bytes
        )
        body = transform(source_body)
        result.channels = check_playlist(body)
        old_exists = target.exists()
        changed = write_if_changed(target, body)
        result.size = len(body)
        result.sha256 = hashlib.sha256(body).hexdigest()
        result.status = ("new" if not old_exists else "updated") if changed else "unchanged"
    except Exception as exc:  # noqa: BLE001 - one bad source must not stop the others
        result.status = "failed"
        result.error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, FetchError) else str(exc)
        result.kept_old = target.is_file() and target.stat().st_size > 0
    return result


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
def md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def status_label(r: Result) -> str:
    if r.status == "failed":
        return "FAILED (kept previous cache)" if r.kept_old else "FAILED (no cache yet)"
    return r.status


def print_report(results: list[Result]) -> None:
    for r in results:
        if r.status == "failed":
            log(f"{r.file:<18} FAILED: {r.error}", warn=True)
        else:
            log(
                f"{r.file:<18} {r.status:<9} {r.size:>9,} bytes  "
                f"{r.channels:>5} channels  sha256={r.sha256[:12]}"
            )
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    failed = [r for r in results if r.status == "failed"]
    log(
        "summary: "
        + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        + (f"; {len(failed)} failed source(s)" if failed else "")
    )


def write_step_summary(results: list[Result]) -> None:
    dest = os.environ.get("GITHUB_STEP_SUMMARY")
    if not dest:
        return
    lines = [
        "## Cached playlists (`m3u/`)",
        "",
        "| File | Playlist | Status | Size | Channels | Source / error |",
        "|---|---|---|---:|---:|---|",
    ]
    for r in results:
        detail = f"{r.source} — {r.error}" if r.status == "failed" else r.source
        lines.append(
            f"| `{md_cell(r.file)}` | {md_cell(r.name)} | {status_label(r)} | "
            f"{r.size:,} | {r.channels:,} | {md_cell(detail)} |"
        )
    failed = [r for r in results if r.status == "failed"]
    if failed:
        lines += [
            "",
            f"**{len(failed)} source(s) failed**; the previous cached copies were kept. "
            "Check the 'Fetch and cache playlists' step log for details.",
        ]
    lines.append("")
    try:
        with open(dest, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as exc:
        log(f"could not write GITHUB_STEP_SUMMARY: {exc}", warn=True)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download and cache all player presets into m3u/ (VN0 is decrypted from vxm.enc)."
    )
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="folder for cached playlists")
    parser.add_argument("--state", default=vxm.DEFAULT_STATE, help="VN0 rollback counter state file")
    parser.add_argument("--enc", default=vxm.DEFAULT_ENC, help="where to keep the downloaded vxm.enc")
    parser.add_argument("--no-save-enc", action="store_true", help="do not write vxm.enc")
    parser.add_argument(
        "--compat-vn0",
        default="vn0.m3u",
        help="also write the decrypted playlist to this legacy path ('' to disable)",
    )
    parser.add_argument("--vxm-url", default=vxm.DEFAULT_URL, help="HTTPS source of vxm.enc")
    parser.add_argument("--retries", type=int, default=2, help="retries after the first attempt")
    parser.add_argument("--backoff-ms", type=int, default=1000, help="base retry delay in ms")
    parser.add_argument("--timeout", type=float, default=20.0, help="per-attempt timeout in seconds")
    parser.add_argument(
        "--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="max download size per playlist"
    )
    parser.add_argument("--workers", type=int, default=6, help="parallel downloads")
    args = parser.parse_args(argv)
    if not 0 <= args.retries <= 10:
        parser.error("--retries must be in [0, 10]")
    if not 0 <= args.backoff_ms <= 60_000:
        parser.error("--backoff-ms must be in [0, 60000]")
    if not 1 <= args.timeout <= 300:
        parser.error("--timeout must be in [1, 300]")
    if not 1024 <= args.max_bytes <= 128 * 1024 * 1024:
        parser.error("--max-bytes must be in [1024, 134217728]")
    if not 1 <= args.workers <= 16:
        parser.error("--workers must be in [1, 16]")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"cannot create output folder {out_dir}: {exc}", warn=True)
        return 1

    compat = Path(args.compat_vn0) if args.compat_vn0 else None

    # 1) VN0: verified + decrypted vxm.enc (also updates the rollback counter).
    vn0 = process_vn0(
        out_dir,
        vxm_url=args.vxm_url,
        state_path=Path(args.state) if args.state else None,
        enc_path=Path(args.enc),
        compat_path=compat,
        save_enc=not args.no_save_enc,
        retries=args.retries,
        backoff_ms=args.backoff_ms,
        timeout=args.timeout,
    )

    # 2) All other presets, downloaded in parallel.
    others: list[tuple[str, str, str]] = [(n, f, u) for n, f, u in PLAYLISTS[1:] if u]
    results: list[Result] = [vn0]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(args.workers, len(others))) as pool:
        futures = [
            pool.submit(
                process_url,
                item,
                out_dir,
                retries=args.retries,
                backoff_ms=args.backoff_ms,
                timeout=args.timeout,
                max_bytes=args.max_bytes,
            )
            for item in others
        ]
        results.extend(f.result() for f in futures)

    # 3) TV360 is derived from the VN4 source (same upstream URL, TV360 entries only).
    results.append(
        process_derived(
            (
                "Bộ kênh TV360",
                "tv360.m3u",
                TV360_SOURCE,
                "filtered from the VN4 source (TV360 entries)",
                extract_tv360,
            ),
            out_dir,
            retries=args.retries,
            backoff_ms=args.backoff_ms,
            timeout=args.timeout,
            max_bytes=args.max_bytes,
        )
    )

    print_report(results)
    write_step_summary(results)

    if vn0.status == "failed":
        log(
            "VN0 (decrypted vxm.enc) failed - "
            + ("the previous m3u/vn0.m3u cache was kept." if vn0.kept_old else "no cached m3u/vn0.m3u exists yet."),
            warn=True,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
