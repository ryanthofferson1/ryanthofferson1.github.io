#!/usr/bin/env python3
"""Fetch, verify and decrypt the VietMiTV VXMENC3 playlist (vxm.enc -> vn0.m3u).

Mirrors com.vxm.voiceassist.x.a():
  1. HTTPS GET of vxm.enc (no redirects, HTTP 200, reject text/html, max 8 MiB)
  2. ECDSA P-256 / SHA-256 signature check over magic || header
  3. Metadata validation + rollback protection through a counter state file
  4. Key = SHA-256 chain (60,000 rounds) over the fixed APK seed and header salt
  5. AES-256-GCM decrypt/authenticate with the header nonce and 64-byte AAD
  6. Output must be UTF-8 and start with #EXTM3U

Requires: Python 3.9+ and `pip install cryptography`.

Usage:
    python decrypt_vxm.py
    python decrypt_vxm.py --input vxm.enc --out vn0.m3u --state vxm_counter.txt
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover
    sys.stderr.write("ERROR: missing dependency 'cryptography'. Run: pip install cryptography\n")
    raise SystemExit(1)

DEFAULT_URL = "https://raw.githubusercontent.com/vietng228/m3u/main/vxm.enc"
DEFAULT_OUT = "vn0.m3u"
DEFAULT_ENC = "vxm.enc"
DEFAULT_STATE = ""
DEFAULT_MAX_BYTES = 8 * 1024 * 1024

MAGIC = b"VXMENC3\x00"
AAD_PREFIX = b"VietMiTV/VXMENC3"
PUBLIC_KEY_DER_B64 = (
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEsgWKRvnkP2a2aZP3Jgqgla2sfZAuG7+CgbLnXzAdQvPW"
    "+Na6a5Gs+xwa7PldG5nW96nJsP4xxqQm/U5hWl9A+Q=="
)

# Static seed material from com.vxm.voiceassist.x (fields c and d).
C = (
    (0x85, 0x05, 0x75, 0x40, 0xE5, 0x2E, 0xD3, 0xF2),
    (0x57, 0xD8, 0xC3, 0x3E, 0x7F, 0x13, 0x1C, 0xE3),
    (0x4A, 0xBE, 0xB2, 0x89, 0x9C, 0x8E, 0x21, 0x63),
    (0x77, 0x06, 0xC3, 0x70, 0xD7, 0xCD, 0x71, 0x44),
)
D = (90, 167, 60, 209)
KDF_ROUNDS = 60_000

MIN_SIZE = 96
MIN_HEADER_LEN = 69          # 52-byte fixed header + at least 17-byte payload (GCM tag + 1)
MIN_SIG_LEN = 64
MAX_SIG_LEN = 80
MAX_PLAINTEXT = 16 * 1024 * 1024


class VxmError(Exception):
    """Any validation, network or cryptography failure."""


class _Retryable(Exception):
    """A failure that is worth retrying (429 or 5xx)."""


def log(msg: str, *, err: bool = False) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    stream = sys.stderr if err else sys.stdout
    print(f"{stamp} {'ERROR' if err else 'INFO '} {msg}", file=stream, flush=True)


# --------------------------------------------------------------------------- #
# Crypto (mirrors com.vxm.voiceassist.x.a)
# --------------------------------------------------------------------------- #
def derive_seed() -> bytes:
    """XOR each 8-byte row of x.c with x.d[i] -> 32-byte seed."""
    return bytes(c ^ d for row, d in zip(C, D) for c in row)


def derive_key(seed: bytes, salt: bytes) -> bytes:
    digest = hashlib.sha256(seed + salt).digest()
    for _ in range(KDF_ROUNDS):
        digest = hashlib.sha256(digest + salt).digest()
    return digest


def verify_and_decrypt(data: bytes) -> tuple[bytes, dict]:
    n = len(data)
    if n < MIN_SIZE or n > DEFAULT_MAX_BYTES:
        raise VxmError(f"VXMENC3 file size out of range: {n}")
    if data[:8] != MAGIC:
        raise VxmError("not a VXMENC3 file (bad magic)")

    header_len = struct.unpack_from(">I", data, 8)[0]
    if header_len < MIN_HEADER_LEN or 12 + header_len + 4 > n:
        raise VxmError(f"bad VXMENC3 header length: {header_len}")
    header = data[12 : 12 + header_len]

    sig_len = struct.unpack_from(">I", data, 12 + header_len)[0]
    remaining = n - (12 + header_len + 4)
    if sig_len < MIN_SIG_LEN or sig_len > MAX_SIG_LEN or sig_len != remaining:
        raise VxmError(
            f"bad VXMENC3 signature framing: sigLen={sig_len}, available={remaining}"
        )
    signature = data[12 + header_len + 4 :]

    # 1) ECDSA P-256 / SHA-256 over magic || header (header includes ciphertext).
    try:
        public_key = serialization.load_der_public_key(
            base64.b64decode(PUBLIC_KEY_DER_B64)
        )
        public_key.verify(signature, MAGIC + header, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        raise VxmError(
            "ECDSA signature verification failed (not an authentic VietMiTV release)"
        ) from None
    except ValueError as exc:
        raise VxmError(f"invalid embedded public key: {exc}") from None

    # 2) Metadata / payload framing (big-endian, same as Java ByteBuffer).
    counter = struct.unpack_from(">q", header, 0)[0]
    version = struct.unpack_from(">i", header, 8)[0]
    metadata = struct.unpack_from(">q", header, 12)[0]
    salt = header[20:36]
    nonce = header[36:48]
    payload_len = struct.unpack_from(">i", header, 48)[0]

    if counter <= 0 or version != 1 or metadata <= 0:
        raise VxmError(
            "invalid VXMENC3 metadata "
            f"(counter={counter}, version={version}, metadata={metadata})"
        )
    if payload_len < 17 or payload_len != header_len - 52:
        raise VxmError(f"invalid VXMENC3 payload length: {payload_len}")
    payload = header[52:]
    if len(payload) != payload_len:
        raise VxmError("VXMENC3 payload length mismatch")

    # 3) Key derivation from the fixed APK seed + per-file salt.
    seed = derive_seed()
    key = derive_key(seed, salt)

    # 4) AES-256-GCM with AAD binding counter/version/metadata/salt/nonce.
    aad = (
        AAD_PREFIX
        + struct.pack(">q", counter)
        + struct.pack(">i", version)
        + struct.pack(">q", metadata)
        + salt
        + nonce
    )
    try:
        plain = AESGCM(key).decrypt(nonce, payload, aad)
    except InvalidTag:
        raise VxmError("AES-GCM authentication failed (AEADBadTagException)") from None

    if len(plain) > MAX_PLAINTEXT:
        raise VxmError("decrypted playlist is too large")
    try:
        text = plain.decode("utf-8")
    except UnicodeDecodeError:
        raise VxmError("decrypted content is not valid UTF-8") from None
    if not text.startswith("#EXTM3U"):
        raise VxmError("decrypted content does not start with #EXTM3U")

    channels = sum(1 for line in text.split("\n") if line.startswith("#EXTINF"))
    info = {
        "counter": counter,
        "version": version,
        "metadata": metadata,
        "payload_len": payload_len,
        "sig_len": sig_len,
        "channels": channels,
    }
    return plain, info


# --------------------------------------------------------------------------- #
# Download (mirrors the app's HttpURLConnection guards)
# --------------------------------------------------------------------------- #
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise VxmError(f"HTTP redirect not accepted ({code}); update the URL")


def _download_once(url: str, timeout: float, max_bytes: int) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream,*/*;q=0.1",
            "User-Agent": "VxmAuto/1.0",
        },
        method="GET",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = resp.status
            if status != 200:
                raise VxmError(f"HTTP {status}")
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type:
                raise VxmError("server returned text/html instead of VXMENC3")
            body = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code == 429 or code >= 500:
            raise _Retryable(f"HTTP {code}") from None
        if 300 <= code < 400:
            raise VxmError(
                f"HTTP redirect not accepted ({code}); update the URL"
            ) from None
        raise VxmError(f"HTTP {code}") from None

    if len(body) > max_bytes:
        raise VxmError(f"download is {len(body)}+ bytes, above limit {max_bytes}")
    if not body:
        raise VxmError("empty response body")
    return body


def download(
    url: str, *, retries: int, backoff_ms: int, timeout: float, max_bytes: int
) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise VxmError(f"playlist download must use HTTPS: {url}")

    last: Exception | None = None
    for attempt in range(retries + 1):
        if attempt:
            delay = min(30.0, (backoff_ms / 1000.0) * (2 ** min(attempt - 1, 20)))
            log(f"retry {attempt}/{retries} after {delay:g} s")
            time.sleep(delay)
        try:
            return _download_once(url, timeout, max_bytes)
        except (_Retryable, urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            log(f"attempt {attempt + 1} failed: {exc}")
    raise VxmError(f"download failed after {retries + 1} attempt(s): {last}")


# --------------------------------------------------------------------------- #
# File helpers
# --------------------------------------------------------------------------- #
def read_counter(path: Path) -> int:
    try:
        text = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return 0
    except UnicodeDecodeError:
        raise VxmError(f"counter state file is not ASCII: {path}") from None
    if not text:
        return 0
    try:
        value = int(text, 10)
    except ValueError:
        raise VxmError(
            f"counter state file is not a non-negative integer: {path}"
        ) from None
    if value < 0:
        raise VxmError(f"counter state file is not a non-negative integer: {path}")
    return value


def atomic_write(path: Path, data: bytes) -> None:
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch, verify and decrypt a VXMENC3 playlist into vn0.m3u."
    )
    parser.add_argument("--url", default=DEFAULT_URL, help="HTTPS source URL")
    parser.add_argument("--enc", default=DEFAULT_ENC, help="where to save vxm.enc")
    parser.add_argument(
        "--no-save-enc", action="store_true", help="do not write the downloaded .enc"
    )
    parser.add_argument(
        "--input", help="decrypt an existing local .enc instead of downloading"
    )
    parser.add_argument("--out", default=DEFAULT_OUT, help="decrypted M3U output")
    parser.add_argument(
        "--state", default=DEFAULT_STATE, help="rollback counter state file"
    )
    parser.add_argument(
        "--min-counter", type=int, default=0, help="reject playlists with counter < N"
    )
    parser.add_argument(
        "--ignore-rollback",
        action="store_true",
        help="accept a counter lower than the saved state (research only)",
    )
    parser.add_argument(
        "--retries", type=int, default=3, help="retries after the first attempt"
    )
    parser.add_argument(
        "--backoff-ms", type=int, default=1000, help="base retry delay in ms"
    )
    parser.add_argument(
        "--timeout", type=float, default=15.0, help="per-attempt timeout in seconds"
    )
    parser.add_argument(
        "--max-bytes", type=int, default=DEFAULT_MAX_BYTES, help="max download size"
    )
    args = parser.parse_args(argv)
    if not 0 <= args.retries <= 20:
        parser.error("--retries must be in [0, 20]")
    if not 0 <= args.backoff_ms <= 600_000:
        parser.error("--backoff-ms must be in [0, 600000]")
    if not 1 <= args.timeout <= 300:
        parser.error("--timeout must be in [1, 300]")
    if not MIN_SIZE <= args.max_bytes <= 64 * 1024 * 1024:
        parser.error("--max-bytes must be in [96, 67108864]")
    if args.min_counter < 0:
        parser.error("--min-counter must be >= 0")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.input:
            source = Path(args.input)
            log(f"reading local input {source.resolve()}")
            try:
                data = source.read_bytes()
            except OSError as exc:
                raise VxmError(f"cannot read input file: {exc}") from None
        else:
            data = download(
                args.url,
                retries=args.retries,
                backoff_ms=args.backoff_ms,
                timeout=args.timeout,
                max_bytes=args.max_bytes,
            )
            log(f"downloaded {len(data)} bytes (HTTP 200)")
        if len(data) > args.max_bytes:
            raise VxmError(f"file is {len(data)} bytes, above limit {args.max_bytes}")

        plain, info = verify_and_decrypt(data)

        state_path = Path(args.state) if args.state else None
        previous = read_counter(state_path) if state_path else 0
        if not args.ignore_rollback and previous > 0 and info["counter"] < previous:
            raise VxmError(
                f"rollback protection: playlist counter {info['counter']} is older "
                f"than last accepted counter {previous} "
                "(pass --ignore-rollback to override)"
            )
        if info["counter"] < args.min_counter:
            raise VxmError(
                f"playlist counter {info['counter']} is below --min-counter {args.min_counter}"
            )

        log(
            f"verified ECDSA; counter={info['counter']} version={info['version']} "
            f"metadata={info['metadata']} payload={info['payload_len']} sig={info['sig_len']}"
        )
        log(
            f"AES-GCM OK; plaintext={len(plain)} bytes; channels={info['channels']}"
        )

        # Only touch real outputs after every check has passed.
        if not args.input and not args.no_save_enc:
            enc_path = Path(args.enc)
            atomic_write(enc_path, data)
            log(
                f"wrote {enc_path.resolve()} ({len(data)} bytes, "
                f"sha256={hashlib.sha256(data).hexdigest()})"
            )

        out_path = Path(args.out)
        atomic_write(out_path, plain)
        stored = max(previous, info["counter"])
        if state_path:
            atomic_write(state_path, f"{stored}\n".encode("ascii"))
        log(
            f"wrote {out_path.resolve()} ({len(plain)} bytes, "
            f"sha256={hashlib.sha256(plain).hexdigest()}, channels={info['channels']})"
        )
        if state_path:
            log(f"state {state_path.resolve()} = {stored}")
        log(
            f"OK counter={info['counter']} version={info['version']} "
            f"metadata={info['metadata']}"
        )
        return 0
    except VxmError as exc:
        log(str(exc), err=True)
        return 1
    except OSError as exc:
        log(f"I/O error: {exc}", err=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
