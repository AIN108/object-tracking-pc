#!/usr/bin/env python3
import hashlib
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

# 기대 SHA-256은 2026-12-09에 아래 URL에서 받은 파일로 계산했다. 원본 저장소의 파일이 바뀌면 함께 갱신해야 한다.
ASSETS = {
    "detect.tflite": (
        "https://raw.githubusercontent.com/Qengineering/TensorFlow_Lite_SSD_RPi_64-bits/master/detect.tflite",
        "e4b118e5e4531945de2e659742c7c590f7536f8d0ed26d135abcfe83b4779d13",
    ),
    "James.mp4": (
        "https://raw.githubusercontent.com/Qengineering/TensorFlow_Lite_SSD_RPi_64-bits/master/James.mp4",
        "9a08d45359cc3720e595e17ee76d5116bb7c510b9f0e0dd9217a94ee638ef9d4",
    ),
}
TIMEOUT_SECONDS = 60  # 연결·읽기 한 번마다 기다리는 최대 시간


class ChecksumError(OSError):
    """내려받은(또는 이미 있는) 파일의 SHA-256이 기대값과 다르다."""


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(name, url, sha256):
    dest = Path(__file__).resolve().parent / name
    if dest.exists():
        if sha256_of(dest) == sha256:
            print(f"[SKIP] {name} already exists ({dest.stat().st_size / 1024 / 1024:.1f} MB, SHA-256 OK)")
            return
        # 성공적으로 다시 받았을 때만 교체한다 (실패하면 기존 파일은 그대로 남는다)
        print(f"[REDO] {name}의 SHA-256이 기대값과 달라 다시 받습니다")

    print(f"[GET ] {name}")
    # 임시 파일에 받은 뒤 크기·해시를 확인하고 교체한다. 중간에 끊긴 파일이 완성본처럼 남아 다음 실행에서 SKIP되는 것을 막는다.
    part = dest.with_name(dest.name + ".part")
    req = Request(url, headers={"User-Agent": "object-tracking-pc"})
    digest = hashlib.sha256()
    try:
        with urlopen(req, timeout=TIMEOUT_SECONDS) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if total:
                    print(f"\r      {done * 100 / total:5.1f}%  {done / 1024 / 1024:.1f}/{total / 1024 / 1024:.1f} MB", end="")
            if total:
                print()
        if done == 0 or (total and done != total):
            raise IOError(f"{name} 다운로드가 완료되지 않았습니다 ({done}/{total or '?'} bytes)")
        actual = digest.hexdigest()
        if actual != sha256:
            raise ChecksumError(f"{name}의 SHA-256이 기대값과 다릅니다 (기대 {sha256}, 실제 {actual}). 받은 파일은 지웠습니다.")
        part.replace(dest)
    finally:
        if part.exists():
            part.unlink()

    print(f"[DONE] {dest.name} ({dest.stat().st_size / 1024 / 1024:.1f} MB, SHA-256 OK)")


def describe_error(exc):
    if isinstance(exc, TimeoutError):  # socket.timeout은 Python 3.10부터 TimeoutError의 별칭
        return f"{TIMEOUT_SECONDS}초 안에 응답이 없습니다 (시간 초과)"
    if isinstance(exc, URLError):
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return f"{TIMEOUT_SECONDS}초 안에 응답이 없습니다 (시간 초과)"
        return f"연결 실패: {reason}"
    return str(exc)


def main():
    for name, (url, sha256) in ASSETS.items():
        try:
            download(name, url, sha256)
        except OSError as exc:  # URLError·HTTPError·TimeoutError·ChecksumError 모두 OSError의 하위 클래스
            print(f"[FAIL] {name}: {describe_error(exc)}\n       URL: {url}", file=sys.stderr)
            return 1
    print("Assets ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
