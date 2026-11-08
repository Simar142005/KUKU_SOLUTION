"""Tiny model interface. Standard library only (no 'requests' needed) so it installs and runs anywhere.

Default engine: Google Gemini (free tier works). Also supports any OpenAI-compatible endpoint for the command line.

    PROMO_PROVIDER = gemini | openai | none
    PROMO_MODEL    = model id               PROMO_API_KEY (or GEMINI_API_KEY) = key
    GEMINI_BASE_URL (testing only), PROMO_BASE_URL (openai-compatible only)

Every call is cached on disk (re-runs are free) and the raw response is kept for the audit folder.
All file IO is UTF-8 explicitly - Windows defaults to cp1252 and would crash on characters like '→'.
"""
from __future__ import annotations
import os, json, re, time, hashlib, ssl
import urllib.request, urllib.error
from dataclasses import dataclass
from pathlib import Path

def gemini_base() -> str:
    return os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")


DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"   # fast, cheapest tier, generous free limits
DEFAULT_MODELS = {"gemini": DEFAULT_GEMINI_MODEL, "openai": "llama-3.3-70b-versatile"}
KEY_ENVS = {"gemini": ["PROMO_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"],
            "openai": ["PROMO_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"]}


class LLMError(RuntimeError):
    """One call failed (bad JSON, rate limit...). The pipeline falls back to rules for that episode."""
    retry_after: float = 0.0


class FatalLLMError(LLMError):
    """Configuration problem (bad key, wrong model, no internet, no quota). Retrying cannot help: stop and tell the user."""
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


@dataclass
class Usage:
    calls: int = 0
    cached: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    failures: int = 0


def extract_json(text: str):
    """Models wrap JSON in prose / ```json fences. Be forgiving, but never silently invent."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", t, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    raise LLMError("response was not valid JSON")


# ----------------------------------------------------------------------------------------------- HTTP (urllib)
class _Resp:
    def __init__(self, status: int, text: str):
        self.status_code, self.text = status, text

    def json(self):
        return json.loads(self.text)


def _http(method: str, url: str, headers: dict, payload=None, timeout: int = 120) -> _Resp:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    h = {"Content-Type": "application/json", "User-Agent": "kuku-promo-finder/1.0", **headers}
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _Resp(r.status, r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return _Resp(e.code, e.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError) as e:
        msg = str(e)
        if "CERTIFICATE_VERIFY_FAILED" in msg:
            raise FatalLLMError("Python could not verify the HTTPS certificate. On a Mac, open the Python folder in Applications "
                                "and double-click 'Install Certificates.command'. On a work/college network, try a home network.")
        raise LLMError(f"network: {msg}")


def _check(r: _Resp):
    low = r.text.lower()
    if r.status_code in (401, 403) or (r.status_code == 400 and "api key not valid" in low) or "api_key_invalid" in low:
        raise FatalLLMError("Gemini rejected the API key. Check that you copied the whole key (no spaces) from aistudio.google.com/apikey.", r.status_code)
    if r.status_code == 404:
        raise FatalLLMError(f"Model not found (404). {r.text[:160]}", 404)
    if r.status_code == 429:
        if re.search(r"per\s*day|daily", r.text, re.I):
            raise FatalLLMError("The free daily quota for this model is used up. Try again tomorrow, or pick another model.", 429)
        e = LLMError("rate limited (429): slowing down")
        m = re.search(r'retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s', r.text) or re.search(r"retry in (\d+(?:\.\d+)?)s", r.text, re.I)
        e.retry_after = float(m.group(1)) if m else 0.0
        raise e
    if 400 <= r.status_code < 500 and r.status_code != 408:
        raise FatalLLMError(f"Request rejected ({r.status_code}): {r.text[:300]}", r.status_code)
    if r.status_code >= 400:
        raise LLMError(f"http {r.status_code}: {r.text[:200]}")


# ----------------------------------------------------------------------------------------------- Gemini model helpers
_BAD = ("image", "tts", "audio", "live", "embedding", "robotics", "computer-use", "native", "imagen", "veo", "aqa", "gemma", "learnlm")


def list_gemini_models(api_key: str) -> list[dict]:
    """Models this key can call with generateContent: [{'id': 'gemini-3.5-flash-lite', 'name': 'Gemini 3.5 Flash-Lite'}]"""
    out, token = [], ""
    for _ in range(6):
        url = f"{gemini_base()}/models?pageSize=200" + (f"&pageToken={token}" if token else "")
        r = _http("GET", url, {"x-goog-api-key": api_key}, None, 30)
        _check(r)
        j = r.json()
        for m in j.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                mid = m["name"].split("/")[-1]
                if mid.startswith("gemini") and not any(b in mid for b in _BAD):
                    out.append({"id": mid, "name": m.get("displayName") or mid})
        token = j.get("nextPageToken", "")
        if not token:
            break
    return out


def _ver(i: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", i)
    return float(m.group(1)) if m else 0.0


def recommend_model(ids: list[str], wanted: str = DEFAULT_GEMINI_MODEL) -> str:
    """Prefer the wanted model; else the newest stable Flash-Lite; else the newest Flash."""
    if wanted in ids:
        return wanted
    for fam in ("flash-lite", "flash"):
        c = [i for i in ids if fam in i and not (fam == "flash" and "flash-lite" in i)]
        if c:
            c.sort(key=lambda i: (_ver(i), "preview" not in i and "exp" not in i), reverse=True)
            return c[0]
    return ids[0] if ids else wanted


# ----------------------------------------------------------------------------------------------- the client
class LLM:
    def __init__(self, provider: str, model: str | None = None, api_key: str | None = None, base_url: str | None = None,
                 rpm: float = 10, cache_dir=None, timeout: int = 120):
        self.provider = provider
        self.model = (model or DEFAULT_MODELS.get(provider) or "mock").strip()
        self.api_key = (api_key or next((os.environ[k] for k in KEY_ENVS.get(provider, []) if os.environ.get(k)), None) or "").strip()
        self.base_url = (base_url or os.environ.get("PROMO_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.min_gap = 60.0 / rpm if rpm else 0
        self.timeout = timeout
        self.cache = Path(cache_dir) if cache_dir else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
        self.usage = Usage()
        self.model_note = ""
        self._last = 0.0
        self._tries_override = None
        if provider not in ("mock", "gemini", "openai"):
            raise FatalLLMError(f"Unknown provider '{provider}'. Use gemini, openai or none.")
        if provider != "mock" and not self.api_key:
            raise FatalLLMError("No API key. Paste your Gemini key (free at aistudio.google.com/apikey).")

    @classmethod
    def from_env(cls, provider=None, model=None, **kw):
        provider = (provider or os.environ.get("PROMO_PROVIDER") or "none").lower()
        if provider in ("none", "heuristic", ""):
            return None
        return cls(provider, model or os.environ.get("PROMO_MODEL"), **kw)

    # -----------------------------------------------------------------------------------------------
    def ping(self) -> str:
        """Tiny call before a long run so a wrong key / model fails in seconds. Auto-switches to a model the key can use."""
        self._tries_override = 3
        try:
            for attempt in (1, 2):
                try:
                    d = self.complete_json("Reply with a JSON object only.", 'Return exactly {"ok": true}', tag="ping")
                    break
                except FatalLLMError as e:
                    if attempt == 1 and self.provider == "gemini" and getattr(e, "code", None) == 404:
                        ids = [m["id"] for m in list_gemini_models(self.api_key)]
                        pick = recommend_model(ids, self.model)
                        if pick and pick != self.model and pick in ids:
                            self.model_note = f"'{self.model}' is not available for your key, so '{pick}' is used instead."
                            self.model = pick
                            continue
                    raise
                except LLMError as e:
                    raise FatalLLMError(f"Could not get an answer from {self.provider}:{self.model}. Check your internet connection. ({e})")
        finally:
            self._tries_override = None
        if not isinstance(d, dict):
            raise FatalLLMError("The model did not return a JSON object on the test call.")
        return f"{self.provider}:{self.model}"

    def complete_json(self, system: str, user: str, tag: str = "") -> dict:
        key = hashlib.sha256(f"{self.provider}|{self.model}|{system}|{user}".encode("utf-8")).hexdigest()[:24]
        cpath = self.cache / f"{tag}_{key}.json" if self.cache else None
        if cpath and cpath.exists():
            d = json.loads(cpath.read_text(encoding="utf-8"))
            self.usage.cached += 1
            return extract_json(d["text"])
        text, tin, tout = self._call_with_retry(system, user)
        self.usage.calls += 1
        self.usage.tokens_in += tin
        self.usage.tokens_out += tout
        if cpath:  # raw model output is saved BEFORE parsing so failures are auditable too
            cpath.write_text(json.dumps({"provider": self.provider, "model": self.model, "tag": tag, "prompt_chars": len(user),
                                         "tokens_in": tin, "tokens_out": tout, "text": text}, indent=1, ensure_ascii=False),
                             encoding="utf-8")
        return extract_json(text)

    def _call_with_retry(self, system, user, tries=6):
        tries = self._tries_override or tries
        delay, last = 4.0, None
        for _ in range(tries):
            wait = self.min_gap - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                return self._call(system, user)
            except FatalLLMError:
                raise
            except LLMError as e:
                last = e
                time.sleep(min(90.0, max(delay, e.retry_after)))
                delay = min(delay * 2, 60)
        self.usage.failures += 1
        raise LLMError(f"giving up after retries: {last}")

    def _call(self, system, user):
        if self.provider == "mock":
            return MockModel.respond(system, user)
        if self.provider == "gemini":
            # Newer Gemini models ignore/deprecate sampling parameters, so none are sent.
            r = _http("POST", f"{gemini_base()}/models/{self.model}:generateContent", {"x-goog-api-key": self.api_key},
                      {"systemInstruction": {"parts": [{"text": system}]},
                       "contents": [{"role": "user", "parts": [{"text": user}]}],
                       "generationConfig": {"responseMimeType": "application/json"}}, self.timeout)
            _check(r)
            j = r.json()
            cands = j.get("candidates") or []
            if not cands or "content" not in cands[0]:
                raise LLMError(f"Gemini returned no answer ({j.get('promptFeedback') or cands[:1]})")
            text = "".join(p.get("text", "") for p in cands[0]["content"].get("parts", []) if not p.get("thought"))
            u = j.get("usageMetadata", {})
            return text, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0)
        # openai-compatible (Groq, OpenRouter, OpenAI, a company gateway)
        body = {"model": self.model, "temperature": 0.2,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"}}
        h = {"Authorization": f"Bearer {self.api_key}"}
        r = _http("POST", f"{self.base_url}/chat/completions", h, body, self.timeout)
        if r.status_code == 400 and "response_format" in r.text:   # some gateways reject JSON mode
            body.pop("response_format")
            r = _http("POST", f"{self.base_url}/chat/completions", h, body, self.timeout)
        _check(r)
        j = r.json()
        u = j.get("usage", {})
        return j["choices"][0]["message"]["content"], u.get("prompt_tokens", 0), u.get("completion_tokens", 0)


class MockModel:
    """Deterministic stand-in used ONLY to test the plumbing offline. It is not a quality benchmark."""
    @staticmethod
    def respond(system: str, user: str):
        if "STAGE=JUDGE" in user:
            cands = re.findall(r"CANDIDATE (\w+): start_beat=(E\d+) end_beat=(E\d+)", user)
            promos = []
            for cid, a, b in cands[:2]:
                promos.append({"candidate": cid, "start_beat": a, "end_beat": b, "context_start_beat": None,
                               "context_end_beat": None, "hook": "mock hook", "cliffhanger": "mock cliffhanger",
                               "why": "mock", "scores": {"hook": 7, "cliffhanger": 7, "standalone": 7, "intensity": 7},
                               "spoiler_risk": "none"})
            return json.dumps({"promos": promos}), 100, 50
        if "STAGE=RANK" in user:
            ids = re.findall(r"CARD id=(\S+)", user)
            return json.dumps({"ranking": [{"id": i, "why_first": "mock"} for i in ids[:12]]}), 100, 50
        return json.dumps({"ok": True}), 5, 5
