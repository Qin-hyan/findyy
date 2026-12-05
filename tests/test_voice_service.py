"""语音服务单测（不依赖真实麦克风/Vosk 模型：用假识别器与假音频）。"""
from __future__ import annotations

import json

import pytest

from findy.voice.service import VoiceService


class FakeRecognizer:
    """按脚本依次吐出识别结果。"""

    def __init__(self, chunks):
        self.chunks = list(chunks)

    def AcceptWaveform(self, chunk: bytes) -> bool:
        return True

    def Result(self) -> str:
        text = self.chunks.pop(0) if self.chunks else ""
        return json.dumps({"text": text}, ensure_ascii=False)

    def PartialResult(self) -> str:
        return json.dumps({"partial": ""}, ensure_ascii=False)


class _Cfg:
    class voice:
        vosk_model_dir = "models/vosk-model-small-cn"
        input_device = ""
        tts = "desktop"


def _make(chunks, query=None, stop_after=3):
    """构造一个只跑有限次的服务（避免线程常驻）。"""
    calls = {"n": 0}

    def audio_reader() -> bytes:
        calls["n"] += 1
        if calls["n"] > stop_after:
            raise RuntimeError("测试结束")
        return b"\x00" * 8000

    service = VoiceService(
        _Cfg(),
        query_fn=query,
        audio_reader=audio_reader,
        recognizer_factory=lambda: FakeRecognizer(chunks),
    )
    return service


def test_extract_question_with_wake_word():
    assert VoiceService._extract_question("芬迪我的耳机在哪") == "我的耳机在哪"
    assert VoiceService._extract_question("findy 耳机呢") == "耳机呢"
    assert VoiceService._extract_question("芬迪") is None, "只有唤醒词不算问题"


def test_extract_question_without_wake_word():
    assert VoiceService._extract_question("我的耳机在哪") is None


def test_handle_text_calls_query_and_records_turn():
    asked = {}

    def query(question: str) -> dict:
        asked["q"] = question
        return {"answer": "「耳机」最后出现在桌面中央", "intent": "last_seen"}

    service = VoiceService(_Cfg(), query_fn=query)
    service._handle_text("芬迪 我的耳机在哪")

    assert asked["q"] == "我的耳机在哪"
    assert service.last_turn is not None
    assert "桌面中央" in service.last_turn.answer
    assert service.last_turn.intent == "last_seen"
    assert service.turns == 1


def test_handle_text_without_wake_word_is_ignored():
    called = {"n": 0}

    def query(question: str) -> dict:
        called["n"] += 1
        return {"answer": "x"}

    service = VoiceService(_Cfg(), query_fn=query)
    service._handle_text("今天天气不错")
    assert called["n"] == 0
    assert service.last_turn is None


def test_handle_text_cooldown_blocks_duplicate():
    called = {"n": 0}

    def query(question: str) -> dict:
        called["n"] += 1
        return {"answer": "ok"}

    service = VoiceService(_Cfg(), query_fn=query)
    service._handle_text("芬迪耳机在哪")
    service._handle_text("芬迪耳机在哪")
    assert called["n"] == 1, "冷却期内不应重复回答"


def test_query_failure_is_reported_not_raised():
    def boom(question: str) -> dict:
        raise RuntimeError("db down")

    service = VoiceService(_Cfg(), query_fn=boom)
    service._handle_text("芬迪 钥匙在哪")
    assert service.last_turn is not None
    assert "出错" in service.last_turn.answer
    assert service.last_error and "db down" in service.last_error


def test_available_reports_missing_vosk(monkeypatch):
    service = VoiceService(_Cfg())
    ok, reason = service.available()
    assert ok is False
    assert "vosk" in reason or "模型" in reason


def test_status_shape():
    service = VoiceService(_Cfg())
    status = service.status()
    for key in ("ok", "reason", "state", "running", "turns", "last"):
        assert key in status
    assert status["state"] == "STOPPED"

def test_homophone_wake_word_is_accepted():
    """小模型会把"芬迪"识别成"风笛"，两者都要能唤醒。"""
    assert VoiceService._extract_question("风笛 我的耳机在哪里") == "我的耳机在哪里"


def test_wake_word_without_question_is_ignored():
    """只有唤醒词、或后接的非问句，不触发回答，降低误触发。"""
    assert VoiceService._extract_question("风笛") is None
    assert VoiceService._extract_question("风笛 今天天气不错") is None
