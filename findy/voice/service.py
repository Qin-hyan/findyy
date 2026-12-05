"""语音交互（本地、离线优先）。

设计取舍
--------
* **识别在 Pi 上本地跑**：用 Vosk 中文小模型（约 42MB，离线，Pi5 上约 5–10% 单核）。
  唤醒词用语法限定（"芬迪"/"findy"/"凡迪"），避免整句自由识别带来的误触发。
* **播放在桌面端**：Pi 没接音箱，用 Windows/WebView2 自带的语音合成
  （`window.speechSynthesis`，中文系统自带中文音色）——零安装、离线、无需在 Pi 上装 TTS。
* **没装模型也不崩**：`available()` 返回 False，接口返回 503 并给出安装命令，
  不影响原有采集/识别链路。

说的流程
--------
    麦克风(arecord 16k mono) → Vosk 流式识别 → 命中唤醒词
      → 继续收音直到一句结束 → 取出问题 → query.answer() → 保存 last
      → 桌面端轮询 /api/voice/last → speechSynthesis 朗读

对外接口（供 API 与桌面端）
--------------------------
    VoiceService.start() / stop() / status() / last()
"""

from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# 小模型词表里没有"芬迪"，实测说"芬迪"会被识别成"风笛"；把常见同音/近音结果都算唤醒，
# 再靠"是否像问句"二次校验，避免误触发。
WAKE_TOKENS = ("芬迪", "风笛", "芬第", "分迪", "凡迪", "疯迪", "findy")
QUESTION_HINTS = ("在哪", "哪里", "哪儿", "放哪", "呢", "找")
# 语法限定：只识别这些说法，显著降低误触发与 CPU
GRAMMAR_PHRASES = [
    "芬迪",
    "芬迪 我 的 {word} 在 哪",
    "芬迪 {word} 在 哪",
    "findy 我 的 {word} 在 哪",
    "芬迪 刚才 那个 东西 在 哪",
    "芬迪 桌子 上 有 什么",
]
WAKE_TIMEOUT_S = 8.0      # 唤醒后等问题的时长
MAX_QUESTION_S = 10.0     # 单句最长收音
COOLDOWN_S = 1.5          # 一次问答后的冷却，避免回声自触发


@dataclass
class VoiceTurn:
    question: str
    answer: str
    at: float = field(default_factory=time.time)
    intent: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "intent": self.intent,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.at)),
        }


class VoiceService:
    """语音服务：启动/停止监听，记录最近一次问答。

    ``query_fn(question) -> dict`` 由调用方注入（通常是 ``query.answer`` 的包装）。
    """

    def __init__(
        self,
        cfg: Any,
        query_fn: Callable[[str], dict] | None = None,
        *,
        audio_reader: Callable[[], bytes] | None = None,
        recognizer_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self.query_fn = query_fn
        self._audio_reader = audio_reader
        self._recognizer_factory = recognizer_factory
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = "STOPPED"
        self.last_error: str | None = None
        self.last_turn: VoiceTurn | None = None
        self.turns = 0
        self._last_at = 0.0

    # ------------------------------------------------------------------
    def available(self) -> tuple[bool, str]:
        """检查依赖是否就绪：vosk 模型 + 录音命令。"""
        try:
            import vosk  # noqa: F401
        except Exception:
            return False, "未安装 vosk（pip install vosk，并下载中文小模型）"
        model_dir = getattr(getattr(self.cfg, "voice", None), "vosk_model_dir", "")
        if not model_dir:
            return False, "未配置 voice.vosk_model_dir"
        from pathlib import Path

        if not Path(str(model_dir)).is_dir():
            return False, f"Vosk 模型目录不存在：{model_dir}"
        return True, "ready"

    def status(self) -> dict[str, Any]:
        ok, reason = self.available()
        return {
            "ok": ok,
            "reason": reason,
            "state": self.state,
            "running": self._thread is not None and self._thread.is_alive(),
            "turns": self.turns,
            "last_error": self.last_error,
            "last": self.last_turn.to_dict() if self.last_turn else None,
        }

    def last(self) -> dict[str, Any] | None:
        return self.last_turn.to_dict() if self.last_turn else None

    # ------------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        ok, reason = self.available()
        if not ok:
            raise RuntimeError(reason)
        if self._thread is not None and self._thread.is_alive():
            return self.status()
        self._stop.clear()
        self.state = "LISTENING"
        self._thread = threading.Thread(target=self._loop, name="voice-listener", daemon=True)
        self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3.0)
        self._thread = None
        self.state = "STOPPED"
        return self.status()

    # ------------------------------------------------------------------
    def _make_recognizer(self):
        if self._recognizer_factory is not None:
            return self._recognizer_factory()
        import vosk

        model_dir = str(getattr(self.cfg.voice, "vosk_model_dir", ""))
        model = vosk.Model(model_dir)
        if bool(getattr(self.cfg.voice, "use_grammar", False)):
            grammar = json.dumps(GRAMMAR_PHRASES, ensure_ascii=False)
            return vosk.KaldiRecognizer(model, SAMPLE_RATE, grammar)
        return vosk.KaldiRecognizer(model, SAMPLE_RATE)

    def _make_reader(self) -> Callable[[], bytes]:
        if self._audio_reader is not None:
            return self._audio_reader
        device = str(getattr(self.cfg.voice, "input_device", "") or "")
        cmd = ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1"]
        if device:
            cmd += ["-D", device]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        buf = bytearray()

        def read() -> bytes:
            chunk = proc.stdout.read(4000) if proc.stdout else b""
            if not chunk:
                detail = ""
                try:
                    if proc.stderr is not None:
                        detail = proc.stderr.read().decode("utf-8", "replace").strip()
                except Exception:  # noqa: BLE001
                    detail = ""
                raise RuntimeError(
                    "麦克风读取失败（arecord 退出）" + (f"：{detail}" if detail else "")
                )
            buf.extend(chunk)
            return chunk

        return read

    @staticmethod
    def _extract_question(text: str) -> str | None:
        """从识别文本里剥出问题；没有唤醒词返回 None。"""
        clean = (text or "").replace(" ", "").strip()
        if not clean:
            return None
        lower = clean.casefold()
        hit = next((tok for tok in WAKE_TOKENS if tok.casefold() in lower), None)
        if hit is None:
            return None
        idx = lower.index(hit.casefold())
        question = clean[idx + len(hit):].lstrip("，,。. 、")
        if not question:
            return None
        # 二次校验：必须像在问东西，降低"风笛"等日常词误触发
        if not any(hint in question for hint in QUESTION_HINTS):
            return None
        return question

    def _handle_text(self, text: str) -> None:
        question = self._extract_question(text)
        if question is None:
            self.state = "LISTENING"
            return
        if time.time() - self._last_at < COOLDOWN_S:
            return
        self.state = "ANSWERED"
        answer_text = "我还不知道该怎么回答"
        intent = None
        if self.query_fn is not None:
            try:
                payload = self.query_fn(question)
                answer_text = str(payload.get("answer") or "").strip() or answer_text
                intent = payload.get("intent")
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                answer_text = "查询出错了，请再说一次"
        self.last_turn = VoiceTurn(question=question, answer=answer_text, intent=intent)
        self.turns += 1
        self._last_at = time.time()
        self.state = "LISTENING"

    def _loop(self) -> None:
        reader = None
        recognizer = None
        try:
            recognizer = self._make_recognizer()
            reader = self._make_reader()
            while not self._stop.is_set():
                chunk = reader()
                if recognizer.AcceptWaveform(chunk):
                    result = json.loads(recognizer.Result() or "{}")
                    self._handle_text(result.get("text") or "")
                else:
                    partial = json.loads(recognizer.PartialResult() or "{}")
                    text = partial.get("partial") or ""
                    # 允许"说完唤醒词直接跟问题"的连读
                    if any(tok in text.replace(" ", "") for tok in WAKE_TOKENS):
                        self.state = "AWAKE"
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.state = "ERROR"
            log.warning("语音监听退出：%s", exc)
        finally:
            # 停止前把最后一句识别完整，避免"话说完就停"时丢最后一句
            try:
                if recognizer is not None:
                    tail = json.loads(recognizer.FinalResult() or "{}")
                    if tail.get("text"):
                        self._handle_text(tail["text"])
            except Exception:  # noqa: BLE001
                pass
            try:
                if reader is not None and getattr(reader, "__self__", None) is None:
                    pass
            except Exception:  # noqa: BLE001
                pass