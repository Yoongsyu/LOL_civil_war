"""
Gemini API(무료 등급)로 경기 요약과 플레이어 분석 글을 만드는 모듈.

개인정보 보호:
  Gemini 무료 등급은 보낸 내용과 응답을 Google이 제품 개선에 쓰고 사람이 검토할 수도 있다.
  그래서 닉네임 대신 {B1}(블루팀 1번), {R3}(레드팀 3번), {P2}(다른 플레이어 2번) 같은 표기를 보내고,
  화면에 보여줄 때 실제 닉네임으로 되돌린다. (한국어 조사 은/는·이/가 등도 닉네임에 맞게 고친다)

설정 (Streamlit secrets):
  GEMINI_API_KEY = "..."     # 필수. Google AI Studio에서 발급
  GEMINI_MODEL   = "..."     # 선택. 기본은 gemini-3.8-flash, 안 되면 gemini-3.5-flash-lite로 다시 시도
"""
import hashlib
import os
import re
from datetime import datetime, timezone, timedelta

import streamlit as st

DEFAULT_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite")
TIMEOUT_MS = 60_000          # Gemini 응답 대기 시간 (밀리초)
MAX_OUTPUT_TOKENS = 4096     # 생각(thinking) 토큰 포함 출력 상한. 글 길이는 프롬프트로 제한한다


class AIError(Exception):
    """화면에 그대로 보여줄 수 있는 한국어 오류 메시지. quota=True면 사용량 한도 초과."""

    def __init__(self, message: str, quota: bool = False):
        super().__init__(message)
        self.quota = quota


# ─── 설정 / 상태 ──────────────────────────────────────────────────

def _secret(name: str) -> str:
    try:
        value = st.secrets.get(name, "")
    except Exception:  # secrets 파일이 없을 때
        value = ""
    return value or os.environ.get(name, "")


def ai_status() -> tuple[bool, str]:
    """(사용 가능 여부, 안 될 때 이유)"""
    if not _secret("GEMINI_API_KEY"):
        return False, "GEMINI_API_KEY가 설정되지 않았어요."
    try:
        import google.genai  # noqa: F401
    except ImportError:
        return False, "google-genai 패키지가 설치되지 않았어요."
    return True, ""


def _models() -> list[str]:
    first = _secret("GEMINI_MODEL")
    out = [first] if first else []
    return out + [m for m in DEFAULT_MODELS if m not in out]


@st.cache_resource(show_spinner=False)
def _client(api_key: str):
    from google import genai
    from google.genai import types
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=TIMEOUT_MS))


def _friendly(e) -> AIError:
    code = getattr(e, "code", None)
    msg = str(getattr(e, "message", "") or e)
    if code == 429:
        # (메시지는 마크다운으로 표시되므로 물결표(~)를 쓰지 않음: 두 개면 취소선이 됨)
        return AIError("Gemini 무료 사용량 한도에 걸렸어요. 1분쯤 뒤에 다시 시도해 주세요. "
                       "하루 한도는 매일 한국 시간 오후 4시나 5시에 초기화돼요.", quota=True)
    if code in (401, 403) or (code == 400 and "api key" in msg.lower()):
        return AIError("Gemini API 키가 올바르지 않아요. secrets의 GEMINI_API_KEY를 확인해 주세요.")
    if code == 400 and "location" in msg.lower():
        return AIError("이 서버 위치에서는 Gemini 무료 API를 쓸 수 없어요.")
    if code == 404:
        return AIError("Gemini 모델을 찾지 못했어요. secrets의 GEMINI_MODEL 설정을 확인해 주세요.")
    if code and code >= 500:
        return AIError("Gemini 서버에 일시적인 문제가 있어요. 잠시 후 다시 시도해 주세요.")
    return AIError(f"Gemini 오류가 발생했어요. ({code}: {msg[:200]})")


def _generate(system: str, prompt: str) -> tuple[str, str]:
    """Gemini로 글 생성 → (응답 글, 사용한 모델). 실패하면 AIError.
    첫 모델이 한도 초과(429)·없음(404)·서버 오류면 다음 모델로 다시 시도한다."""
    ok, why = ai_status()
    if not ok:
        raise AIError(why)
    from google.genai import errors, types

    client = _client(_secret("GEMINI_API_KEY"))
    # 요약·분석은 깊게 생각할 일이 아니라서 생각 수준을 낮춰 빠르게 (지원하는 SDK에서만)
    thinking = (types.ThinkingConfig(thinking_level="LOW")
                if "thinking_level" in types.ThinkingConfig.model_fields else None)
    last_error = None
    for model in _models():
        for use_thinking in ((True, False) if thinking else (False,)):
            config = types.GenerateContentConfig(
                system_instruction=system,
                max_output_tokens=MAX_OUTPUT_TOKENS,
                thinking_config=thinking if use_thinking else None,
            )
            try:
                resp = client.models.generate_content(model=model, contents=prompt, config=config)
            except errors.APIError as e:
                last_error = e
                if e.code == 400 and use_thinking:
                    continue  # 이 모델이 생각 수준 설정을 받지 않으면 설정 없이 한 번 더
                if e.code in (404, 429) or (e.code or 0) >= 500:
                    break     # 다음 모델로
                raise _friendly(e) from e
            except Exception as e:  # 네트워크 오류·시간 초과
                raise AIError("Gemini에 연결하지 못했어요. 잠시 후 다시 시도해 주세요.") from e
            text = (resp.text or "").strip()
            if not text:
                raise AIError("Gemini가 빈 응답을 보냈어요. 다시 시도해 주세요.")
            return text, model
    raise _friendly(last_error) if last_error else AIError("Gemini 모델을 쓸 수 없어요.")


# ─── 닉네임 표기 되돌리기 (+ 조사 맞추기) ─────────────────────────

# (받침 있을 때, 받침 없을 때)
_JOSA_PAIRS = [("이에요", "예요"), ("이었", "였"), ("이랑", "랑"), ("으로", "로"),
               ("은", "는"), ("이", "가"), ("을", "를"), ("과", "와")]
_JOSA = {form: pair for pair in _JOSA_PAIRS for form in pair}
_JOSA_ALT = "|".join(sorted(_JOSA, key=len, reverse=True))
# 조사 뒤에 다른 글자가 바로 붙으면(예: '와드') 조사가 아닐 수 있어서, 흔한 경우만 조사로 본다
_TOKEN_RE = re.compile(
    r"\{([BRP]\d{1,2})\}(?:(이었|였)|(" + _JOSA_ALT + r")(?=$|[^가-힣]|서|써|는|도|만|의))?"
)
_BARE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9{])([BRP]\d{1,2})(?![0-9}])")


def _final_sound(name: str) -> tuple[bool, bool]:
    """이름 마지막 글자의 (받침 있음, 받침이 ㄹ). 영문·숫자는 읽는 소리로 대강 판단."""
    s = re.sub(r"[^0-9A-Za-z가-힣]+$", "", name.strip())
    if not s:
        return False, False
    c = s[-1]
    if "가" <= c <= "힣":
        jong = (ord(c) - 0xAC00) % 28
        return jong != 0, jong == 8
    if c.isdigit():  # 영 일 이 삼 사 오 육 칠 팔 구
        return c in "013678", c in "178"
    cl = c.lower()
    return cl in "lmn", cl == "l"


def _josa_for(name: str, josa: str) -> str:
    with_b, without_b = _JOSA[josa]
    batchim, rieul = _final_sound(name)
    if with_b == "으로":
        return "으로" if batchim and not rieul else "로"
    return with_b if batchim else without_b


def restore_names(text: str, token_names: dict, wrap=None) -> str:
    """{B1}·{P2} 같은 표기를 실제 닉네임으로 바꾸고 바로 뒤 조사를 닉네임에 맞게 고친다.
    token_names: {"B1": "닉네임", ...}. wrap: 닉네임을 감쌀 함수 (예: 굵게 표시)"""
    # 모델이 괄호를 빼먹고 B1처럼 쓴 경우도 표기로 인정
    text = _BARE_TOKEN_RE.sub(lambda m: "{" + m.group(1) + "}" if m.group(1) in token_names else m.group(0),
                              text)

    def repl(m):
        tok = m.group(1)
        josa = m.group(2) or m.group(3) or ""
        name = token_names.get(tok)
        if name is None:
            return m.group(0)
        shown = wrap(name) if wrap else name
        return shown + (_josa_for(name, josa) if josa else "")

    return _TOKEN_RE.sub(repl, text)


def match_token_names(match: dict, name_by_puuid: dict) -> dict:
    """경기 요약용 표기 → 닉네임. 블루팀 n번째 = Bn, 레드팀 n번째 = Rn (현재 닉네임 우선)"""
    out = {}
    for side, prefix in (("blue", "B"), ("red", "R")):
        for i, pi in enumerate(match.get(f"{side}_team", []), start=1):
            out[f"{prefix}{i}"] = name_by_puuid.get(pi.get("puuid", ""), pi.get("name", "?"))
    return out


def split_summary(text: str) -> tuple[str, str]:
    """경기 요약 → (제목, 본문). 첫 줄이 제목."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if len(lines) <= 1:
        return "", " ".join(lines)
    return lines[0].strip("#*\"' "), " ".join(lines[1:])


# ─── 1. 경기 요약 ─────────────────────────────────────────────────

POSITION_KR = {"TOP": "탑", "JNG": "정글", "MID": "미드", "ADC": "원딜", "SUP": "서포터"}

MATCH_SYSTEM = """너는 친구들끼리 하는 리그 오브 레전드 내전(사용자 설정 게임) 결과를 소개하는 해설자야.
주어진 경기 기록만 보고 한국어로 짧은 경기 요약을 써.

규칙:
- 플레이어는 {B1}, {R3}처럼 주어진 표기 그대로만 써. 다른 이름이나 별명을 붙이지 마.
- 기록에 없는 내용(시간대별 경기 흐름, 한타 장면, 아이템, 룬, 선수의 감정)은 지어내지 마.
- 첫 줄: 이 경기를 한마디로 표현한 제목 (25자 이내, 따옴표·이모지 없이).
- 둘째 줄부터: 본문 2~3문장. 승부를 가른 요인(킬 차이, 오브젝트, 딜량 등 수치 근거)과
  가장 돋보인 플레이어(MVP) 1명을 꼭 넣어. 진 팀에도 눈에 띄는 기록이 있으면 짧게 언급해.
- 기록이 챔피언·포지션뿐이면 본문을 1~2문장으로 짧게 써.
- 해요체로, 마크다운·목록·이모지 없이 평문으로 써."""


def _fmt_player_line(token: str, pi: dict, minutes: float) -> str:
    parts = [f"{{{token}}}", POSITION_KR.get(pi.get("position", ""), pi.get("position", "") or "포지션 미상"),
             pi.get("champion") or "챔피언 미기록"]
    s = pi.get("stats", {})
    if {"kills", "deaths", "assists"} <= set(s):
        parts.append(f"K/D/A {s['kills']}/{s['deaths']}/{s['assists']}")
    if s.get("damage"):
        parts.append(f"챔피언 딜량 {s['damage']:,}")
    if "cs" in s:
        cs_pm = f" (분당 {s['cs'] / minutes:.1f})" if minutes > 0 else ""
        parts.append(f"CS {s['cs']}{cs_pm}")
    if s.get("gold"):
        parts.append(f"골드 {s['gold']:,}")
    if s.get("damage_taken"):
        parts.append(f"받은 피해 {s['damage_taken']:,}")
    if "vision_score" in s:
        parts.append(f"시야 점수 {s['vision_score']}")
    if s.get("level"):
        parts.append(f"레벨 {s['level']}")
    for key, label in (("penta_kills", "펜타킬"), ("quadra_kills", "쿼드라킬"), ("triple_kills", "트리플킬")):
        if s.get(key):
            parts.append(f"{label} {s[key]}회")
    if s.get("first_blood"):
        parts.append("퍼스트 블러드")
    return " | ".join(parts)


def build_match_prompt(match: dict) -> str:
    """경기 기록 → Gemini에 보낼 글 (닉네임 대신 {B1}·{R1} 표기)"""
    winner = match.get("winner", "blue")
    duration = match.get("duration", 0) or 0
    minutes = duration / 60
    lines = []
    if duration:
        lines.append(f"경기 시간: {int(duration) // 60}분 {int(duration) % 60}초")
    lines.append(f"승리 팀: {'블루팀' if winner == 'blue' else '레드팀'}")
    objectives = match.get("objectives", {})
    for side, prefix, label in (("blue", "B", "블루팀"), ("red", "R", "레드팀")):
        team = match.get(f"{side}_team", [])
        head = f"\n[{label} · {'승리' if side == winner else '패배'}]"
        kills = [pi.get("stats", {}).get("kills") for pi in team]
        if kills and all(k is not None for k in kills):
            head += f" 팀 킬 합계 {sum(kills)}"
        lines.append(head)
        obj = objectives.get(side, {})
        if obj:
            items = [f"{lab} {obj.get(key, 0)}" for lab, key in
                     (("포탑", "towers"), ("드래곤", "dragons"), ("공허 유충", "voidgrubs"),
                      ("전령", "heralds"), ("바론", "barons"), ("억제기", "inhibitors"))]
            firsts = [lab for lab, key in (("첫 킬", "first_blood"), ("첫 포탑", "first_tower"),
                                           ("첫 드래곤", "first_dragon"), ("첫 바론", "first_baron"))
                      if obj.get(key)]
            lines.append("오브젝트: " + ", ".join(items) + (f" / 먼저 가져감: {', '.join(firsts)}" if firsts else ""))
        for i, pi in enumerate(team, start=1):
            lines.append("- " + _fmt_player_line(f"{prefix}{i}", pi, minutes))
    bans = match.get("bans", {})
    b_bans = [b for b in bans.get("blue", []) if b]
    r_bans = [b for b in bans.get("red", []) if b]
    if b_bans or r_bans:
        lines.append(f"\n밴: 블루팀 {', '.join(b_bans) or '없음'} / 레드팀 {', '.join(r_bans) or '없음'}")
    if not any(pi.get("stats") for side in ("blue", "red") for pi in match.get(f"{side}_team", [])):
        lines.append("\n(이 경기는 포지션·챔피언·승패만 기록돼 있어요.)")
    return "\n".join(lines)


def can_summarize(match: dict) -> bool:
    """챔피언이나 K/D/A가 하나라도 기록된 경기만 요약 (포지션·승패뿐이면 쓸 내용이 없음)"""
    return any(pi.get("champion") or pi.get("stats")
               for side in ("blue", "red") for pi in match.get(f"{side}_team", []))


def summarize_match(match: dict) -> dict:
    """경기 요약 생성 → 경기 기록에 저장할 값 {"text", "model", "created_at"}.
    text에는 닉네임 대신 {B1}·{R1} 표기가 들어 있다 (보여줄 때 현재 닉네임으로 바꿈)."""
    text, model = _generate(MATCH_SYSTEM, build_match_prompt(match))
    now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
    return {"text": text, "model": model, "created_at": now}


# ─── 2. 플레이어 분석 ─────────────────────────────────────────────

PLAYER_SYSTEM = """너는 친구들끼리 하는 리그 오브 레전드 내전 데이터를 보고 한 플레이어에게 조언하는 분석가야.
주어진 통계만 근거로 한국어로 써.

규칙:
- 다른 플레이어는 {P1}처럼 주어진 표기 그대로만 써. 분석 대상 본인은 이름이나 '이 플레이어' 없이 주어를 생략해서 써.
- 숫자를 근거로 들고, 통계에 없는 내용(라인전 실력, 피지컬, 성격, 아이템, 룬)은 추측하지 마.
- 5판 미만인 기록은 표본이 적다는 점을 감안해 단정하지 마.
- 괄호 안의 내전 평균과 비교할 수 있으면 비교해서 말해.
- 아래 형식(마크다운) 그대로, 해요체로, 전체 600자 이내로 써.

**한줄 평** 한 문장

**강점**
- (2~3개)

**아쉬운 점**
- (1~3개)

**이렇게 해보세요**
- (2~3개: 포지션·챔피언 선택, 함께하면 좋은 듀오, 조심할 상대 챔피언 등 데이터에 근거한 제안)"""


def prompt_hash(prompt: str) -> str:
    return hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:16]


@st.cache_resource(show_spinner=False)
def _analysis_store() -> dict:
    """분석 결과 보관 {프롬프트 해시: 글}. 같은 통계면 다시 요청하지 않음.
    (st.cache_data.clear()로 지워지지 않도록 cache_resource에 둠, 서버가 다시 시작되면 비워짐)"""
    return {}


def analyze_player(prompt: str) -> str:
    """플레이어 통계 글 → 분석 글 ({P1} 표기 포함). 같은 통계는 저장된 결과를 다시 씀."""
    key = prompt_hash(prompt + "|" + ",".join(_models()))
    store = _analysis_store()
    if key not in store:
        text, _ = _generate(PLAYER_SYSTEM, prompt)
        if len(store) > 300:
            store.clear()
        store[key] = text
    return store[key]
