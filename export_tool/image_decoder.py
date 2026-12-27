"""Decode locally cached WeChat image containers without network access.

WeChat 4.x ``.dat`` images use a small container header followed by an
AES-ECB encrypted prefix, an optional clear middle section, and an XOR-encrypted
tail. This module reads only files already present under the account's
``msg/attach`` directory and derives the account-scoped image key from local
kvcomm statistic filenames. No credentials or decoded image data are logged.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import threading
import time
import ctypes
from collections import OrderedDict
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


SIG_V1 = bytes.fromhex("070856310807")
SIG_V2 = bytes.fromhex("070856320807")
V1_KEY = hashlib.md5(b"0").hexdigest()[:16].encode("ascii")

IMAGE_EXTENSIONS = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF8", ".gif"),
    (b"BM", ".bmp"),
    (b"RIFF", ".webp"),
    (b"wxgf", ".wxgf"),
)

_KEY_CACHE: dict[tuple[str, str], bytes] = {}
_XOR_CACHE: dict[tuple[str, str], int] = {}
_DECODE_CACHE: OrderedDict[tuple[str, int, int, str], tuple[bytes, str]] = OrderedDict()
_MAX_DECODE_CACHE_BYTES = 128 * 1024 * 1024
_DECODE_CACHE_BYTES = 0
_WXGF_CACHE: OrderedDict[tuple[str, int], tuple[bytes, str]] = OrderedDict()
_WXGF_CACHE_BYTES = 0
_MAX_WXGF_CACHE_BYTES = 128 * 1024 * 1024
_XOR_TABLES = tuple(bytes(value ^ key for value in range(256)) for key in range(256))
_VOIP_LIBRARY = None
_VOIP_LIBRARY_PATH: Path | None = None
_VOIP_LIBRARY_FAILED = False
_VOIP_LOCK = threading.Lock()


class ImageDecodeError(RuntimeError):
    """Raised when a cached image exists but cannot be decoded."""


def image_extension(data: bytes) -> str | None:
    for magic, extension in IMAGE_EXTENSIONS:
        if data.startswith(magic):
            if extension == ".webp" and data[8:12] != b"WEBP":
                continue
            return extension
    return None


def _pkcs7_unpad(data: bytes) -> bytes | None:
    if not data:
        return None
    padding = data[-1]
    if not 1 <= padding <= 16:
        return None
    if data[-padding:] != bytes([padding]) * padding:
        return None
    return data[:-padding]


def _aes_ecb_decrypt(key: bytes, ciphertext: bytes) -> bytes:
    if len(key) != 16 or len(ciphertext) % 16:
        raise ImageDecodeError("图片 AES 密钥或密文长度无效")
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return decryptor.update(ciphertext) + decryptor.finalize()


def _v2_layout(data: bytes) -> tuple[int, int, int, int] | None:
    if len(data) < 31 or data[:6] not in (SIG_V1, SIG_V2):
        return None
    aes_size, xor_size = struct.unpack_from("<LL", data, 6)
    aes_blocks = (aes_size // 16 + 1) * 16
    aes_end = 15 + aes_blocks
    xor_start = len(data) - xor_size
    if aes_size <= 0 or aes_end > len(data) or xor_start < aes_end:
        return None
    return aes_size, aes_blocks, aes_end, xor_start


def _decrypt_v2_prefix(data: bytes, key: bytes) -> bytes | None:
    layout = _v2_layout(data)
    if layout is None:
        return None
    aes_size, aes_blocks, _aes_end, _xor_start = layout
    try:
        plain = _aes_ecb_decrypt(key, data[15 : 15 + aes_blocks])
    except (ImageDecodeError, ValueError):
        return None
    plain = _pkcs7_unpad(plain)
    if plain is None or len(plain) != aes_size or image_extension(plain) is None:
        return None
    return plain


def read_key_probe(path: Path, max_bytes: int = 8 * 1024 * 1024) -> bytes | None:
    """Read only the header and encrypted prefix needed to validate a key."""
    try:
        with path.open("rb") as handle:
            header = handle.read(15)
            if len(header) != 15 or header[:6] != SIG_V2:
                return None
            aes_size, _xor_size = struct.unpack_from("<LL", header, 6)
            aes_blocks = (aes_size // 16 + 1) * 16
            if aes_size <= 0 or 15 + aes_blocks > max_bytes:
                return None
            ciphertext = handle.read(aes_blocks)
            if len(ciphertext) != aes_blocks:
                return None
    except OSError:
        return None
    # Normalize xor_size to zero for validation; the tail is not needed to test
    # the encrypted prefix and keeps the probe small even for large images.
    return header[:10] + b"\x00\x00\x00\x00" + header[14:] + ciphertext


def _key_valid_for_probe(key: bytes, probe: bytes | None) -> bool:
    if not probe or len(key) != 16:
        return False
    if probe[:6] == SIG_V1:
        return _decrypt_v2_prefix(probe, V1_KEY) is not None
    return _decrypt_v2_prefix(probe, key) is not None


def _account_wxid_candidates(account_root: Path) -> list[str]:
    name = account_root.name
    candidates = [name]
    match = re.match(r"^(wxid_[A-Za-z0-9]+)_[0-9a-fA-F]{4,8}$", name)
    if match:
        candidates.insert(0, match.group(1))
    return list(dict.fromkeys(candidates))


def _kvcomm_codes() -> list[str]:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    root = Path(appdata) / "Tencent" / "xwechat"
    if not root.is_dir():
        return []
    entries: list[tuple[float, str]] = []
    for current, dirs, files in os.walk(root):
        path = Path(current)
        if len(path.relative_to(root).parts) > 4:
            dirs[:] = []
            continue
        if path.name.lower() != "kvcomm":
            continue
        for name in files:
            match = re.match(r"^key_(\d+)_.*\.statistic$", name, re.IGNORECASE)
            if not match:
                continue
            try:
                mtime = (path / name).stat().st_mtime
            except OSError:
                continue
            entries.append((mtime, match.group(1)))
    seen: set[str] = set()
    ordered: list[str] = []
    for _mtime, code in sorted(entries, reverse=True):
        if code not in seen:
            seen.add(code)
            ordered.append(code)
    return ordered


def _derive_candidates(account_root: Path, probe: bytes | None) -> tuple[bytes, int] | None:
    for code in _kvcomm_codes():
        for wxid in _account_wxid_candidates(account_root):
            key = hashlib.md5((code + wxid).encode("utf-8")).hexdigest()[:16].encode("ascii")
            if _key_valid_for_probe(key, probe):
                return key, int(code) & 0xFF
    return None


def _load_key_cache(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _save_key_cache(path: Path, account: str, key: bytes, xor_key: int | None) -> None:
    value = _load_key_cache(path)
    value[account] = {
        "key_hex": key.hex(),
        "xor_key": xor_key,
        "updated_at": int(time.time()),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def get_image_aes_key(account_root: Path, sample_path: Path, cache_file: Path) -> bytes | None:
    account = str(account_root.resolve())
    cache_key = (account, str(cache_file.resolve()))
    probe = read_key_probe(sample_path)
    if probe is None:
        return None
    candidate = _KEY_CACHE.get(cache_key)
    if candidate and _key_valid_for_probe(candidate, probe):
        return candidate
    cached = _load_key_cache(cache_file).get(account, {})
    cached_xor = cached.get("xor_key")
    if isinstance(cached_xor, int) and 0 <= cached_xor <= 255:
        _XOR_CACHE[cache_key] = cached_xor
    try:
        candidate = bytes.fromhex(str(cached.get("key_hex") or ""))
    except ValueError:
        candidate = None
    if candidate and _key_valid_for_probe(candidate, probe):
        _KEY_CACHE[cache_key] = candidate
        return candidate
    derived = _derive_candidates(account_root, probe)
    if derived:
        candidate, xor_key = derived
        _KEY_CACHE[cache_key] = candidate
        _XOR_CACHE[cache_key] = xor_key
        _save_key_cache(cache_file, account, candidate, xor_key)
        return candidate
    return None


def _voip_dll_candidates() -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get("TA_VOIPENGINE_DLL")
    if configured:
        path = Path(configured)
        if path.is_file():
            return [path]

    try:
        import psutil

        for process in psutil.process_iter(["name", "exe"]):
            try:
                if str(process.info.get("name") or "").lower() not in {"weixin.exe", "wechat.exe"}:
                    continue
                executable = process.info.get("exe")
                if not executable:
                    continue
                root = Path(executable).resolve().parent
                candidates.extend(root.glob("VoipEngine.dll"))
                candidates.extend(root.glob("*/VoipEngine.dll"))
            except (OSError, RuntimeError):
                continue
    except Exception:  # noqa: BLE001
        pass

    if not candidates:
        for base in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
            Path(r"D:\Program Files"),
            Path(r"D:\Program Files (x86)"),
        ):
            for product in ("Weixin", "Tencent/Weixin", "WeChat", "Tencent/WeChat"):
                root = base / product
                if not root.is_dir():
                    continue
                candidates.extend(root.glob("VoipEngine.dll"))
                candidates.extend(root.glob("*/VoipEngine.dll"))
    unique = {str(path.resolve()): path.resolve() for path in candidates if path.is_file()}
    return sorted(unique.values(), key=lambda path: path.stat().st_mtime, reverse=True)


def _load_voip_library():
    global _VOIP_LIBRARY, _VOIP_LIBRARY_PATH, _VOIP_LIBRARY_FAILED
    if _VOIP_LIBRARY is not None:
        return _VOIP_LIBRARY
    if _VOIP_LIBRARY_FAILED:
        raise ImageDecodeError("未找到可用的微信 WXGF 高清解码组件 VoipEngine.dll")
    candidates = _voip_dll_candidates()
    if not candidates:
        _VOIP_LIBRARY_FAILED = True
        raise ImageDecodeError("未找到微信安装目录中的 VoipEngine.dll")
    last_error = None
    for path in candidates:
        try:
            library = ctypes.WinDLL(str(path))
            get_info = library.wxam_dec_getWXGFInfo_5
            get_info.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            get_info.restype = ctypes.c_int
            decode = library.wxam_dec_wxam2pic_5
            decode.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_int),
                ctypes.c_void_p,
            ]
            decode.restype = ctypes.c_int
            _VOIP_LIBRARY = library
            _VOIP_LIBRARY_PATH = path
            return library
        except (OSError, AttributeError) as exc:
            last_error = exc
            continue
    _VOIP_LIBRARY_FAILED = True
    raise ImageDecodeError(f"无法加载微信 WXGF 解码组件：{last_error or '未知错误'}")


def decode_wxgf(data: bytes) -> tuple[bytes, str]:
    """Decode WeChat's proprietary WXGF image into JPEG/PNG/GIF bytes."""
    if not isinstance(data, (bytes, bytearray)) or not bytes(data).startswith(b"wxgf"):
        raise ImageDecodeError("不是有效的 WXGF 图片")
    data = bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    cache_key = (digest, len(data))
    cached = _WXGF_CACHE.get(cache_key)
    if cached is not None:
        _WXGF_CACHE.move_to_end(cache_key)
        return cached

    global _WXGF_CACHE_BYTES
    with _VOIP_LOCK:
        library = _load_voip_library()
        input_buffer = ctypes.create_string_buffer(data, len(data))
        info = (ctypes.c_int * 13)()
        result = library.wxam_dec_getWXGFInfo_5(
            ctypes.addressof(input_buffer),
            len(data),
            ctypes.addressof(info),
        )
        if result != 0 or info[0] <= 0 or info[1] <= 0 or info[2] <= 0:
            raise ImageDecodeError(f"WXGF 元数据解析失败：code={result}, info={list(info)[:4]}")
        width, height, frames, has_alpha = info[0], info[1], info[2], bool(info[3])
        if width > 32768 or height > 32768 or frames > 10000:
            raise ImageDecodeError("WXGF 图片尺寸或帧数异常")

        mode = 3 if frames > 1 else (1 if has_alpha else 0)
        config = (ctypes.c_int * 8)()
        config[0] = mode
        max_output = 64 * 1024 * 1024
        output_buffer = ctypes.create_string_buffer(max_output)
        output_size = ctypes.c_int(max_output)
        result = library.wxam_dec_wxam2pic_5(
            ctypes.addressof(input_buffer),
            len(data),
            ctypes.addressof(output_buffer),
            ctypes.byref(output_size),
            ctypes.addressof(config),
        )
        if result != 0 or not 0 < output_size.value <= max_output:
            raise ImageDecodeError(f"WXGF 高清解码失败：code={result}, size={output_size.value}")
        decoded = output_buffer.raw[: output_size.value]
        extension = image_extension(decoded)
        if extension not in {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}:
            raise ImageDecodeError("WXGF 解码结果不是受支持的图片格式")

    _WXGF_CACHE[cache_key] = (decoded, extension)
    _WXGF_CACHE_BYTES += len(decoded)
    while _WXGF_CACHE_BYTES > _MAX_WXGF_CACHE_BYTES and len(_WXGF_CACHE) > 1:
        _old_key, old_value = _WXGF_CACHE.popitem(last=False)
        _WXGF_CACHE_BYTES -= len(old_value[0])
    return decoded, extension


def _infer_xor_byte(tail: bytes, prefix: bytes) -> int | None:
    if not tail:
        return 0
    endings: list[bytes] = []
    if prefix.startswith(b"\xff\xd8\xff"):
        endings.append(b"\xff\xd9")
    elif prefix.startswith(b"\x89PNG"):
        endings.append(b"IEND\xaeB`\x82")
    elif prefix.startswith(b"GIF8"):
        endings.append(b";")
    for ending in endings:
        if len(tail) < len(ending):
            continue
        key = tail[-len(ending)] ^ ending[0]
        if all((value ^ key) == expected for value, expected in zip(tail[-len(ending) :], ending)):
            return key
    for key in (0x0C, 0x37, 0x88, 0xFF, 0x00):
        sample = tail[-2048:]
        decoded_tail = bytes(value ^ key for value in sample)
        if any(ending in decoded_tail for ending in endings):
            return key
    return None


def _legacy_xor_decode(data: bytes) -> bytes | None:
    for magic, _extension in IMAGE_EXTENSIONS:
        key = data[0] ^ magic[0]
        sample = bytes(value ^ key for value in data[:16])
        if image_extension(sample) is not None:
            return data.translate(_XOR_TABLES[key])
    return None


def decode_dat(path: Path, account_root: Path, cache_file: Path) -> tuple[bytes, str]:
    try:
        stat = path.stat()
    except OSError as exc:
        raise ImageDecodeError(f"图片文件不可访问：{exc}") from exc
    cache_key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size, str(account_root.resolve()))
    cached = _DECODE_CACHE.get(cache_key)
    if cached is not None:
        _DECODE_CACHE.move_to_end(cache_key)
        return cached
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImageDecodeError(f"读取图片文件失败：{exc}") from exc

    direct_extension = image_extension(data)
    if direct_extension:
        result = (data, direct_extension)
    elif data[:6] not in (SIG_V1, SIG_V2):
        decoded = _legacy_xor_decode(data)
        if decoded is None:
            raise ImageDecodeError("无法识别该图片容器格式")
        result = (decoded, image_extension(decoded) or ".bin")
    else:
        layout = _v2_layout(data)
        if layout is None:
            raise ImageDecodeError("图片容器头损坏或文件不完整")
        aes_size, aes_blocks, aes_end, xor_start = layout
        key = V1_KEY if data[:6] == SIG_V1 else get_image_aes_key(account_root, path, cache_file)
        if key is None:
            raise ImageDecodeError("尚未取得微信图片密钥，请保持微信登录并重新同步")
        plain_prefix = _aes_ecb_decrypt(key, data[15 : 15 + aes_blocks])
        prefix = _pkcs7_unpad(plain_prefix)
        if prefix is None or len(prefix) != aes_size or image_extension(prefix) is None:
            raise ImageDecodeError("图片 AES 解密校验失败")
        middle = data[aes_end:xor_start]
        tail = data[xor_start:]
        cache_key = (str(account_root.resolve()), str(cache_file.resolve()))
        xor_key = _XOR_CACHE.get(cache_key)
        if xor_key is None:
            xor_key = _infer_xor_byte(tail, prefix)
        if xor_key is None:
            raise ImageDecodeError("无法确定该图片的 XOR 密钥")
        decoded = prefix + middle + tail.translate(_XOR_TABLES[xor_key])
        extension = image_extension(decoded)
        if extension is None:
            raise ImageDecodeError("图片解密结果不是受支持的图像格式")
        result = (decoded, extension)

    global _DECODE_CACHE_BYTES
    _DECODE_CACHE[cache_key] = result
    _DECODE_CACHE_BYTES += len(result[0])
    while _DECODE_CACHE_BYTES > _MAX_DECODE_CACHE_BYTES and len(_DECODE_CACHE) > 1:
        _old_key, old_value = _DECODE_CACHE.popitem(last=False)
        _DECODE_CACHE_BYTES -= len(old_value[0])
    return result
