"""download_assets.py: 로컬 HTTP 서버와 urlopen 스텁으로 확인한다 (외부 네트워크 불필요)."""
import hashlib
import http.server
import importlib.util
import io
import shutil
import threading
from urllib.error import URLError

import pytest
from conftest import ROOT

PAYLOAD = b"M" * (3 * 1024 * 1024 + 123)
PAYLOAD_SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


@pytest.fixture
def asset_server():
    state = {"broken": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(PAYLOAD)))
            self.end_headers()
            if state["broken"]:
                self.wfile.write(PAYLOAD[: 1024 * 1024 + 7])  # 일부만 보내고 연결 종료
                self.wfile.flush()
                self.connection.close()
            else:
                self.wfile.write(PAYLOAD)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/detect.tflite", state
    server.shutdown()


@pytest.fixture
def downloader(tmp_path):
    """download()는 모듈 파일 옆에 저장하므로 임시 폴더에 복사본을 만들어 불러온다."""
    shutil.copy(ROOT / "download_assets.py", tmp_path / "download_assets.py")
    spec = importlib.util.spec_from_file_location("download_assets_copy", tmp_path / "download_assets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, tmp_path


class FakeResponse(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)
        self.headers = {"Content-Length": str(len(payload))}


def stub_urlopen(monkeypatch, module, result):
    """module.urlopen을 바꾼다. result가 예외면 던지고, bytes면 그 내용을 응답한다. 호출 인자를 기록한다."""
    calls = []

    def fake_urlopen(req, *args, **kwargs):
        calls.append({"url": req.full_url, "args": args, "kwargs": kwargs})
        if isinstance(result, BaseException):
            raise result
        return FakeResponse(result)

    monkeypatch.setattr(module, "urlopen", fake_urlopen)
    return calls


# --- 로컬 HTTP 서버 ---------------------------------------------------------------------------------

def test_complete_download(asset_server, downloader):
    url, _ = asset_server
    module, folder = downloader
    module.download("detect.tflite", url, PAYLOAD_SHA256)
    assert (folder / "detect.tflite").read_bytes() == PAYLOAD
    assert not (folder / "detect.tflite.part").exists()


def test_interrupted_download_leaves_no_file_and_retries(asset_server, downloader):
    url, state = asset_server
    module, folder = downloader
    state["broken"] = True
    with pytest.raises(OSError):
        module.download("detect.tflite", url, PAYLOAD_SHA256)
    assert not (folder / "detect.tflite").exists()
    assert not (folder / "detect.tflite.part").exists()

    state["broken"] = False
    module.download("detect.tflite", url, PAYLOAD_SHA256)  # 손상 파일이 남지 않았으므로 SKIP하지 않고 다시 받는다
    assert (folder / "detect.tflite").read_bytes() == PAYLOAD


def test_existing_file_with_matching_hash_is_skipped(downloader, monkeypatch, capsys):
    module, folder = downloader
    (folder / "detect.tflite").write_bytes(PAYLOAD)
    calls = stub_urlopen(monkeypatch, module, AssertionError("네트워크에 접근하면 안 됨"))
    module.download("detect.tflite", "http://assets.invalid/detect.tflite", PAYLOAD_SHA256)
    assert calls == []
    assert "[SKIP]" in capsys.readouterr().out


# --- urlopen 스텁: timeout · 불일치 · 성공 -------------------------------------------------------------

def test_urlopen_gets_timeout_and_timeout_error_leaves_no_file(downloader, monkeypatch):
    module, folder = downloader
    calls = stub_urlopen(monkeypatch, module, TimeoutError("timed out"))
    with pytest.raises(TimeoutError):
        module.download("detect.tflite", "http://assets.invalid/detect.tflite", PAYLOAD_SHA256)
    assert calls[0]["kwargs"].get("timeout") == 60
    assert not (folder / "detect.tflite").exists()
    assert not (folder / "detect.tflite.part").exists()


@pytest.mark.parametrize("error,expected", [
    (URLError(TimeoutError("timed out")), "60초 안에 응답이 없습니다"),
    (TimeoutError("timed out"), "60초 안에 응답이 없습니다"),
    (URLError("Name or service not known"), "연결 실패: Name or service not known"),
])
def test_main_reports_cause_and_returns_1(downloader, monkeypatch, capsys, error, expected):
    module, _ = downloader
    monkeypatch.setattr(module, "ASSETS", {"detect.tflite": ("http://assets.invalid/detect.tflite", PAYLOAD_SHA256)})
    stub_urlopen(monkeypatch, module, error)
    assert module.main() == 1
    err = capsys.readouterr().err
    assert "[FAIL] detect.tflite" in err and expected in err and "http://assets.invalid/detect.tflite" in err


def test_checksum_mismatch_deletes_download_and_fails(downloader, monkeypatch, capsys):
    module, folder = downloader
    stub_urlopen(monkeypatch, module, b"tampered model")
    with pytest.raises(OSError, match="SHA-256"):
        module.download("detect.tflite", "http://assets.invalid/detect.tflite", PAYLOAD_SHA256)
    assert not (folder / "detect.tflite").exists()
    assert not (folder / "detect.tflite.part").exists()

    monkeypatch.setattr(module, "ASSETS", {"detect.tflite": ("http://assets.invalid/detect.tflite", PAYLOAD_SHA256)})
    assert module.main() == 1
    assert "SHA-256" in capsys.readouterr().err


def test_stubbed_download_with_matching_hash_succeeds(downloader, monkeypatch, capsys):
    module, folder = downloader
    stub_urlopen(monkeypatch, module, PAYLOAD)
    monkeypatch.setattr(module, "ASSETS", {"detect.tflite": ("http://assets.invalid/detect.tflite", PAYLOAD_SHA256)})
    assert module.main() == 0
    assert (folder / "detect.tflite").read_bytes() == PAYLOAD
    out = capsys.readouterr().out
    assert "[DONE]" in out and "Assets ready." in out


def test_existing_file_with_wrong_hash_is_replaced(downloader, monkeypatch, capsys):
    module, folder = downloader
    (folder / "detect.tflite").write_bytes(b"existing")
    stub_urlopen(monkeypatch, module, PAYLOAD)
    module.download("detect.tflite", "http://assets.invalid/detect.tflite", PAYLOAD_SHA256)
    assert (folder / "detect.tflite").read_bytes() == PAYLOAD
    assert "[REDO]" in capsys.readouterr().out


def test_existing_file_is_kept_when_redownload_fails_verification(downloader, monkeypatch):
    module, folder = downloader
    (folder / "detect.tflite").write_bytes(b"existing")
    stub_urlopen(monkeypatch, module, b"tampered model")
    with pytest.raises(OSError, match="SHA-256"):
        module.download("detect.tflite", "http://assets.invalid/detect.tflite", PAYLOAD_SHA256)
    assert (folder / "detect.tflite").read_bytes() == b"existing"  # 검증된 파일로만 교체한다
    assert not (folder / "detect.tflite.part").exists()


def test_bundled_hashes_are_sha256_hex():
    spec = importlib.util.spec_from_file_location("download_assets_real", ROOT / "download_assets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert set(module.ASSETS) == {"detect.tflite", "James.mp4"}
    for url, sha256 in module.ASSETS.values():
        assert url.startswith("https://") and len(sha256) == 64 and int(sha256, 16) >= 0
