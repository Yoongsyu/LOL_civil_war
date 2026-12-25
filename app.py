"""
app.py
롤 내전 관리 시스템 - 메인 Streamlit 앱
기능 1~8 구현
"""

import json
import random
import uuid
from html import escape as html_escape
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import streamlit as st
from github import GithubException

from github_utils import load_players, add_player, save_players, delete_player, DATA_FILE_PATH
from riot_api import (
    fetch_player_data,
    tier_label,
    tier_emoji,
    calculate_mmr,
    POSITIONS,
    get_league_entries_by_puuid,
    get_account_by_puuid,
    get_puuid,
)
from balancer import (
    find_balanced_teams,
    find_balanced_teams_with_positions,
    get_most_played_position,
)
from ai_insights import (
    AIError,
    ai_status,
    summarize_match,
    can_summarize,
    analyze_player,
    restore_names,
    match_token_names,
    split_summary,
    prompt_hash,
)

# ─── 상수 ─────────────────────────────────────────────────────────
MATCHES_FILE = "data/matches.json"
POSITION_KR = {"TOP": "탑", "JNG": "정글", "MID": "미드", "ADC": "원딜", "SUP": "서포터"}

# ELO K 팩터: 팀 MMR이 균등할 때 한 판 ±20점. 팀 격차가 클수록 ±9~31점 범위
ELO_K = 40
# 신뢰도 보정: 내전 첫 경기는 K=60으로 크게 움직이고, 10판에 걸쳐 K=40까지 줄어듦
ELO_K_NEW = 60
ELO_K_SETTLE_GAMES = 10


def elo_k(games_before: int) -> float:
    """이 경기 전까지 치른 내전 판수에 따른 K (판수가 적을수록 실력이 덜 확실하므로 크게 움직임)"""
    left = max(0, ELO_K_SETTLE_GAMES - games_before)
    return ELO_K + (ELO_K_NEW - ELO_K) * left / ELO_K_SETTLE_GAMES


def games_before_counts(matches: list, date_str: str, exclude_id: str | None = None) -> dict:
    """date_str보다 먼저 치른 경기 수 {puuid: 판수} — 지난 경기를 나중에 등록·수정해도 경기 시각 기준으로 셈"""
    counts: dict[str, int] = {}
    for m in matches:
        if m.get("id") == exclude_id or m.get("date", "") >= date_str:
            continue
        for side in ("blue", "red"):
            for pi in m.get(f"{side}_team", []):
                counts[pi.get("puuid")] = counts.get(pi.get("puuid"), 0) + 1
    return counts

# 티어+랭크별 MMR (base + rank_offset + 평균 LP 50)
# 각 항목: (표시 레이블, tier, rank, mmr)
_TIER_BASE = [
    ("IRON", 0), ("BRONZE", 400), ("SILVER", 800), ("GOLD", 1200),
    ("PLATINUM", 1600), ("EMERALD", 2000), ("DIAMOND", 2400),
]
_RANK_OFFSET = {"IV": 0, "III": 100, "II": 200, "I": 300}

TIER_RANK_OPTIONS: list[tuple[str, str, str, int]] = []
for _tier, _base in _TIER_BASE:
    for _rank in ["IV", "III", "II", "I"]:
        _mmr = _base + _RANK_OFFSET[_rank] + 50
        TIER_RANK_OPTIONS.append((f"{_tier.capitalize()} {_rank}", _tier, _rank, _mmr))

# 마스터 이상은 랭크 구분 없음, LP 추정값 사용
TIER_RANK_OPTIONS += [
    ("Master",      "MASTER",      "", 2850),
    ("Grandmaster", "GRANDMASTER", "", 3300),
    ("Challenger",  "CHALLENGER",  "", 3900),
]

# (tier, rank) → 인덱스 역참조용
_TIER_RANK_INDEX = {
    (opt[1], opt[2]): i for i, opt in enumerate(TIER_RANK_OPTIONS)
}

# ─── 페이지 설정 ──────────────────────────────────────────────────
st.set_page_config(
    page_title="LoL 내전 관리",
    page_icon="⚔️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ─── 화면 테마 ────────────────────────────────────────────────────
# 시즌마다 바꿔 쓰는 부분(페이지 배경·강조색·상단 배너 스킨)을 테마 하나로 모아 둠.
# 테마를 바꾸려면: 아래 THEME = ... 줄을 바꾸고, .streamlit/config.toml 의 색도 그 테마 값으로 바꿈
SPLASH_URL = "https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{}_{}.jpg"

# 크리스마스(눈맞이 축제) 시즌 스킨 — 2026-12 기준, 크로마 제외
# (Data Dragon 영문 챔피언 ID, 스킨 번호, 스킨 이름, 세로 초점 %, 제목 위치)
#   세로 초점: 얼굴이 배너 안에 들어오도록 스킨마다 맞춘 background-position-y
#   제목 위치: 인물이 왼쪽에 있는 스킨은 "R" → 제목을 오른쪽에 둬서 얼굴을 가리지 않음 (생략하면 왼쪽)
# 눈싸움 바드·나르·신드라는 같은 일러스트라 신드라만 넣음.
# 오래되어 화질이 낮거나 크리스마스 느낌이 약한 스킨은 뺌: 얼음 썰매 코르키, 장난감 병정 갱플랭크,
# 산타 그라가스, 루돌프 코그모, 눈사람 하이머딩거 (서리달 스킨은 크리스마스 스킨이 아니라 뺌)
XMAS_SKINS = [
    ("Amumu", 4, "반품된 아무무", 22),
    ("Annie", 40, "겨울의 축복 애니", 10),
    ("Braum", 10, "산타 브라움", 5),
    ("Camille", 31, "겨울의 축복 카밀", 0),
    ("Camille", 32, "프레스티지 겨울의 축복 카밀", 0),
    ("Diana", 47, "겨울의 축복 다이애나", 5),
    ("Draven", 12, "산타 드레이븐", 0, "R"),
    ("Graves", 7, "눈싸움 달인 그레이브즈", 0),
    ("Hecarim", 31, "겨울의 축복 헤카림", 0),
    ("Hwei", 1, "겨울의 축복 흐웨이", 3),
    ("Jinx", 12, "당돌한 엘프 징크스", 3),
    ("Karma", 6, "겨울 동화 카르마", 0),
    ("Leblanc", 3, "산타 르블랑", 10),
    ("Lucian", 52, "겨울의 축복 루시안", 0),
    ("Lulu", 4, "겨울 동화 룰루", 40),
    ("Malzahar", 5, "눈싸움 달인 말자하", 0),
    ("Maokai", 3, "눈맞이 축제 마오카이", 25),
    ("MasterYi", 17, "눈사람 마스터 이", 0),
    ("Mel", 10, "프레스티지 겨울의 축복 멜", 0),
    ("Milio", 20, "겨울 동화 밀리오", 0),
    ("MissFortune", 4, "막대사탕 미스 포츈", 15),
    ("Nami", 69, "겨울 동화 나미", 3),
    ("Neeko", 1, "겨울 동화 니코", 10),
    ("Nidalee", 1, "눈토끼 니달리", 3),
    ("Orianna", 5, "겨울 동화 오리아나", 5),
    ("Poppy", 14, "눈꽃사슴 뽀삐", 10),
    ("Senna", 56, "겨울의 축복 세나", 0, "R"),
    ("Shaco", 3, "호두까기 샤코", 12),
    ("Shaco", 33, "겨울의 축복 샤코", 3),
    ("Singed", 6, "눈싸움 달인 신지드", 15),
    ("Sivir", 6, "눈꽃 시비르", 3),
    ("Smolder", 11, "루돌프 스몰더", 3),
    ("Sona", 3, "고요한 밤 소나", 0),
    ("Soraka", 9, "겨울 동화 소라카", 0),
    ("Swain", 21, "겨울의 축복 스웨인", 0, "R"),
    ("Sylas", 36, "겨울의 축복 사일러스", 0),
    ("Syndra", 4, "눈싸움 여왕 신드라", 5),
    ("Teemo", 1, "행복한 엘프 티모", 35),
    ("Thresh", 49, "겨울의 축복 쓰레쉬", 0, "R"),
    ("Tristana", 2, "성실한 엘프 트리스타나", 15),
    ("Veigar", 7, "나쁜 산타 베이가", 5),
    ("Volibear", 38, "눈싸움 대장 볼리베어", 0),
    ("Warwick", 45, "겨울의 축복 워윅", 8, "R"),
    ("Warwick", 46, "프레스티지 겨울의 축복 워윅", 0),
    ("Yorick", 59, "산타 요릭", 10),
    ("Zeri", 40, "겨울 동화 제리", 22),
    ("Ziggs", 4, "눈싸움 대장 직스", 10),
    ("Zilean", 14, "겨울의 축복 질리언", 5),
    ("Zoe", 22, "겨울의 축복 조이", 15, "R"),
]

XMAS_THEME = {
    "skins": XMAS_SKINS,
    "refresh_note": "새로고침하면 다른 크리스마스 스킨으로 바뀌어요",
    # 화면 곳곳의 색 (아래 CSS에서 var(--lcw-이름) 으로 쓰임) — 빨강·초록·금색 + 눈처럼 흰 패널
    "colors": {
        "panel-bg": "rgba(255,253,248,0.99)",  # 거의 불투명: 눈송이가 내용 뒤로 비치지 않게
        "panel-border": "rgba(212,165,55,0.45)",
        "panel-shadow": "0 14px 44px rgba(3,12,10,0.55), 0 0 32px rgba(220,38,38,0.10)",
        "heading": "#8B1A1A",
        "tab": "#5F6F63",
        "tab-hover": "#B91C1C",
        "tab-active": "#991B1B",
        "tab-active-bg": "linear-gradient(180deg, rgba(220,38,38,0) 0%, rgba(220,38,38,0.08) 100%)",
        "tab-line": "linear-gradient(90deg, #DC2626, #D4A537, #15803D)",
        "tab-border": "rgba(212,165,55,0.35)",
        "btn-hover-bg": "#FFF7F5",
        "btn-hover-border": "#FCA5A5",
        "btn-hover-shadow": "0 2px 8px rgba(185,28,28,0.15)",
        "primary-bg": "linear-gradient(135deg, #DC2626 0%, #991B1B 100%)",
        "primary-shadow": "0 4px 14px rgba(185,28,28,0.35)",
        "primary-hover-bg": "linear-gradient(135deg, #EF4444 0%, #B91C1C 100%)",
        "primary-hover-shadow": "0 6px 18px rgba(220,38,38,0.4)",
        "focus": "#EF4444",
        "focus-ring": "rgba(239,68,68,0.22)",
        "option-hover-bg": "#FEF2F2",
        "option-hover-text": "#991B1B",
        "accent": "#B91C1C",
        "accent-soft": "#FCA5A5",
        "soft-border": "#F1E6D2",
        "soft-bg": "#FFFCF6",
        "summary": "#166534",
        "summary-hover": "#B91C1C",
        "note-line": "#D4A537",
        "table-head-bg": "#FBF3E4",
        "table-head-text": "#7F1D1D",
        "scroll": "#E9D8BC",
        "scroll-hover": "#B91C1C",
    },
    # 페이지 배경 (내용 패널 바깥): 눈 내리는 겨울밤
    "page_css": """
.stApp {
    background-color: #0A1A24 !important;
    background-image:
        radial-gradient(ellipse 55% 40% at 88% 0%, rgba(253,224,71,0.16), transparent 70%),
        radial-gradient(ellipse 60% 45% at 6% 100%, rgba(220,38,38,0.22), transparent 70%),
        radial-gradient(ellipse 70% 55% at 50% 60%, rgba(21,128,61,0.22), transparent 75%),
        linear-gradient(170deg, #081521 0%, #0C2430 45%, #0F2E22 100%) !important;
    background-size: 100% 100% !important;
    background-repeat: no-repeat !important;
    isolation: isolate;  /* 눈송이 층(z-index:-1)이 배경 위·내용 아래에 그려지도록 */
}
/* 눈 내리는 효과: 눈송이 무늬를 타일 한 칸 높이만큼 내렸다가 되풀이 → 끊김 없이 계속 내림 */
.stApp::before, .stApp::after {
    content: ""; position: fixed; left: 0; right: 0; z-index: -1;
    pointer-events: none; will-change: transform;
}
.stApp::before {
    top: -320px; height: calc(100% + 320px);
    background-image:
        radial-gradient(circle at 40px 60px, rgba(255,255,255,0.9) 0 2.6px, rgba(255,255,255,0) 3.8px),
        radial-gradient(circle at 150px 200px, rgba(255,255,255,0.8) 0 2px, rgba(255,255,255,0) 3.2px),
        radial-gradient(circle at 265px 110px, rgba(255,255,255,0.85) 0 3px, rgba(255,255,255,0) 4.2px),
        radial-gradient(circle at 215px 290px, rgba(255,255,255,0.7) 0 1.8px, rgba(255,255,255,0) 3px),
        radial-gradient(circle at 95px 255px, rgba(255,255,255,0.75) 0 2.2px, rgba(255,255,255,0) 3.4px);
    background-size: 320px 320px;
    animation: lcw-snow-a 16s linear infinite;
}
.stApp::after {
    top: -230px; height: calc(100% + 230px);
    background-image:
        radial-gradient(circle at 20px 30px, rgba(255,255,255,0.6) 0 1.3px, rgba(255,255,255,0) 2.3px),
        radial-gradient(circle at 120px 90px, rgba(255,255,255,0.55) 0 1.1px, rgba(255,255,255,0) 2.1px),
        radial-gradient(circle at 70px 170px, rgba(255,255,255,0.6) 0 1.5px, rgba(255,255,255,0) 2.5px),
        radial-gradient(circle at 190px 200px, rgba(255,255,255,0.5) 0 1.2px, rgba(255,255,255,0) 2.2px),
        radial-gradient(circle at 175px 40px, rgba(255,255,255,0.55) 0 1px, rgba(255,255,255,0) 2px);
    background-size: 230px 230px;
    animation: lcw-snow-b 22s linear infinite;
}
@keyframes lcw-snow-a { from { transform: translate3d(0, 0, 0); } to { transform: translate3d(0, 320px, 0); } }
@keyframes lcw-snow-b { from { transform: translate3d(0, 0, 0); } to { transform: translate3d(0, 230px, 0); } }
/* 움직임 줄이기 설정을 켠 사용자에게는 눈이 멈춘 채로 보임 */
@media (prefers-reduced-motion: reduce) { .stApp::before, .stApp::after { animation: none; } }
""",
    # 상단 배너 (클래식 겨울 동화 · 샴페인 골드)
    "hero": {
        "overlay_rgb": "7,20,18",          # 제목 쪽을 어둡게 덮는 색 (짙은 전나무색)
        "fallback": "#0B1F1B",             # 일러스트를 못 불러올 때 배경색
        "border": "rgba(212,165,55,0.55)",
        "shadow": "inset 0 0 0 1px rgba(253,230,138,0.18), 0 10px 30px rgba(3,12,10,0.45)",
        "kicker": "MERRY CHRISTMAS",       # 제목 위 작은 글씨 (없으면 None)
        "kicker_color": "#FDE68A",
        "kicker_line": "rgba(253,230,138,0.55)",
        "icon": "❄︎",            # ❄ (Kicker·스킨 이름 앞·하단 안내)
        "title_icons": False,    # 제목 양옆 아이콘은 빼고 세리프 제목만 깔끔하게
        "title_font": "'Cinzel','Gowun Batang',serif",
        "title_color": "#FFFDF7",
        "title_tracking": "2.5px",
        "title_glow": "rgba(253,224,71,0.28)",
        "subtitle_color": "rgba(255,250,240,0.84)",
        "subtitle_tracking": "3.5px",
        "line_colors": "rgba(253,230,138,0.88),rgba(212,165,55,0.35)",
        "credit_bg": "rgba(7,20,18,0.62)",
        "credit_border": "rgba(212,165,55,0.5)",
        # 배너 위 장식 (왼쪽 %, 위쪽 %, 크기 rem, 색)
        "sparkles": ((2.5, 11, 0.72, "rgba(255,255,255,0.65)"), (44, 15, 0.55, "rgba(253,230,138,0.55)"), (40, 84, 0.65, "rgba(186,230,253,0.55)")),
    },
}

# ─── 별 수호자 테마 (2026-12-11 ~ 12-17 사용) — 다시 쓰려면 아래 주석을 풀고 THEME = SG_THEME 로 바꿈 ───
# (.streamlit/config.toml 도 그 파일에 주석으로 남긴 별 수호자 색으로 바꿈)
# # 별 수호자 기본·프레스티지 스킨 — 2026-12 기준
# # (Data Dragon 영문 챔피언 ID, 스킨 번호, 스킨 이름, 세로 초점 %)
# SG_SKINS = [
#     ("Ahri", 14, "별 수호자 아리", 0),
#     ("Akali", 61, "별 수호자 아칼리", 34),
#     ("Ekko", 45, "별 수호자 에코", 0),
#     ("Ekko", 46, "프레스티지 별 수호자 에코", 0),
#     ("Ezreal", 18, "별 수호자 이즈리얼", 5),
#     ("Janna", 7, "별 수호자 잔나", 10),
#     ("Jinx", 4, "별 수호자 징크스", 10),
#     ("Kaisa", 40, "별 수호자 카이사", 20),
#     ("Lulu", 6, "별 수호자 룰루", 38),
#     ("Lux", 6, "별 수호자 럭스", 0),
#     ("MissFortune", 15, "별 수호자 미스 포츈", 5),
#     ("Neeko", 10, "별 수호자 니코", 8),
#     ("Neeko", 11, "프레스티지 별 수호자 니코", 12),
#     ("Nilah", 1, "별 수호자 닐라", 8),
#     ("Orianna", 29, "별 수호자 오리아나", 5),
#     ("Poppy", 7, "별 수호자 뽀삐", 20),
#     ("Quinn", 14, "별 수호자 퀸", 5),
#     ("Rakan", 5, "별 수호자 라칸", 0),
#     ("Rakan", 36, "구원받은 별 수호자 라칸", 3),
#     ("Rell", 10, "별 수호자 렐", 3),
#     ("Senna", 46, "별 수호자 세나", 0),
#     ("Seraphine", 34, "별 수호자 세라핀", 0),
#     ("Sona", 35, "별 수호자 소나", 3),
#     ("Soraka", 7, "별 수호자 소라카", 3),
#     ("Soraka", 17, "프레스티지 별 수호자 소라카", 3),
#     ("Syndra", 6, "별 수호자 신드라", 8),
#     ("Syndra", 34, "프레스티지 별 수호자 신드라", 0),
#     ("Taliyah", 11, "별 수호자 탈리야", 3),
#     ("Xayah", 4, "별 수호자 자야", 5),
#     ("Xayah", 38, "구원받은 별 수호자 자야", 8),
#     ("Zoe", 9, "별 수호자 조이", 3),
# ]
#
# SG_THEME = {
#     "skins": SG_SKINS,
#     "refresh_note": "새로고침하면 다른 별 수호자로 바뀌어요",
#     # 밤하늘 남보라 + 핑크·라벤더 포인트
#     "colors": {
#         "panel-bg": "rgba(253,251,255,0.97)",
#         "panel-border": "rgba(196,181,253,0.55)",
#         "panel-shadow": "0 14px 44px rgba(20,14,51,0.55), 0 0 32px rgba(244,114,182,0.12)",
#         "heading": "#4C1D95",
#         "tab": "#6B5B95",
#         "tab-hover": "#6D28D9",
#         "tab-active": "#5B21B6",
#         "tab-active-bg": "linear-gradient(180deg, rgba(244,114,182,0.0) 0%, rgba(167,139,250,0.14) 100%)",
#         "tab-line": "linear-gradient(90deg, #F472B6, #8B5CF6)",
#         "tab-border": "rgba(196,181,253,0.45)",
#         "btn-hover-bg": "#FAF5FF",
#         "btn-hover-border": "#C4B5FD",
#         "btn-hover-shadow": "0 2px 8px rgba(139,92,246,0.15)",
#         "primary-bg": "linear-gradient(135deg, #EC4899 0%, #8B5CF6 100%)",
#         "primary-shadow": "0 4px 14px rgba(139,92,246,0.35)",
#         "primary-hover-bg": "linear-gradient(135deg, #F472B6 0%, #A78BFA 100%)",
#         "primary-hover-shadow": "0 6px 18px rgba(236,72,153,0.4)",
#         "focus": "#A78BFA",
#         "focus-ring": "rgba(167,139,250,0.25)",
#         "option-hover-bg": "#F5F0FF",
#         "option-hover-text": "#4C1D95",
#         "accent": "#8B5CF6",
#         "accent-soft": "#C4B5FD",
#         "soft-border": "#EDE4FB",
#         "soft-bg": "#FCFAFF",
#         "summary": "#5B4A86",
#         "summary-hover": "#6D28D9",
#         "note-line": "#A78BFA",
#         "table-head-bg": "#F5F0FF",
#         "table-head-text": "#4C1D95",
#         "scroll": "#D8CCF5",
#         "scroll-hover": "#A78BFA",
#     },
#     # 별이 뜬 밤하늘
#     "page_css": """
# .stApp {
#     background-color: #140E33 !important;
#     background-image:
#         radial-gradient(1.6px 1.6px at 18px 26px, rgba(255,255,255,0.95) 50%, transparent 55%),
#         radial-gradient(1.2px 1.2px at 120px 80px, rgba(255,255,255,0.75) 50%, transparent 55%),
#         radial-gradient(1.4px 1.4px at 60px 150px, rgba(253,230,138,0.9) 50%, transparent 55%),
#         radial-gradient(2px 2px at 200px 40px, rgba(251,207,232,0.95) 50%, transparent 55%),
#         radial-gradient(1.3px 1.3px at 260px 190px, rgba(255,255,255,0.7) 50%, transparent 55%),
#         radial-gradient(ellipse 60% 45% at 85% 0%, rgba(244,114,182,0.30), transparent 70%),
#         radial-gradient(ellipse 55% 50% at 5% 100%, rgba(125,211,252,0.22), transparent 70%),
#         radial-gradient(ellipse 70% 60% at 50% 55%, rgba(139,92,246,0.20), transparent 75%),
#         linear-gradient(165deg, #140E33 0%, #24165A 45%, #3A1C6B 100%) !important;
#     background-size: 173px 173px, 241px 241px, 211px 211px, 317px 317px, 283px 283px,
#                      100% 100%, 100% 100%, 100% 100%, 100% 100% !important;
#     background-repeat: repeat, repeat, repeat, repeat, repeat,
#                        no-repeat, no-repeat, no-repeat, no-repeat !important;
# }
# """,
#     "hero": {
#         "overlay_rgb": "20,14,51",
#         "fallback": "#24165A",
#         "border": "rgba(244,114,182,0.55)",
#         "shadow": "0 0 0 1px rgba(139,92,246,0.25), 0 8px 30px rgba(139,92,246,0.25)",
#         "kicker": None,
#         "kicker_color": "#FBCFE8",
#         "icon": "✦",
#         "title_glow": "rgba(244,114,182,0.8)",
#         "subtitle_color": "#FBCFE8",
#         "line_colors": "#F472B6,#A78BFA",
#         "credit_bg": "rgba(20,14,51,0.55)",
#         "credit_border": "rgba(244,114,182,0.45)",
#         "sparkles": ((3, 14, 0.8, "#FBCFE8"), (36, 20, 0.55, "#FDE68A"), (30, 78, 0.7, "#C4B5FD")),
#     },
# }

THEME = XMAS_THEME

# ─── 테마 CSS ─────────────────────────────────────────────────────
# 색은 테마의 colors 값을 CSS 변수(--lcw-이름)로 넣어 쓰고, 페이지 배경은 테마의 page_css를 그대로 씀
_theme_vars = "\n".join(f"    --lcw-{k}: {v};" for k, v in THEME["colors"].items())
st.markdown(
    "<style>\n"
    "@import url('https://fonts.googleapis.com/css2?family=Cinzel:wght@400;600;700&family=Gowun+Batang:wght@400;700&family=Noto+Sans+KR:wght@300;400;500;700&display=swap');\n"
    ":root {\n" + _theme_vars + "\n}\n"
    + THEME["page_css"] + """
.stApp {
    color: #1E293B;
    font-family: 'Noto Sans KR', sans-serif;
}
/* 상단 바는 투명하게 → 페이지 배경이 보이도록 */
[data-testid="stHeader"] { background: transparent !important; }
/* 내용 패널: 페이지 배경 위에 반투명 밝은 패널 */
.main .block-container, [data-testid="stMainBlockContainer"] {
    background: var(--lcw-panel-bg);
    border: 1px solid var(--lcw-panel-border);
    border-radius: 16px;
    padding: 1.2rem 2rem 2rem !important;
    max-width: min(1400px, calc(100% - 4rem)) !important;
    margin: 3.75rem auto 3rem !important;
    box-shadow: var(--lcw-panel-shadow);
}
/* 상단 배너 (시즌 스킨 일러스트) */
/* 배너 높이를 너비에 비례(18:5)시켜 화면 크기와 상관없이 일러스트의 같은 부분(약 절반 높이)이 보이도록 */
/* (width를 100%로 고정해야 min-height가 비율을 따라 너비를 늘리지 않음) */
.lcw-hero { box-sizing: border-box; width: 100%; aspect-ratio: 18 / 5; min-height: 230px; padding: 1.6rem 2.2rem; }
h2, h3 {
    font-family: 'Cinzel', 'Noto Sans KR', sans-serif !important;
    color: var(--lcw-heading) !important;
    letter-spacing: 2px;
}
/* 제목 글씨는 안쪽 span에 들어 있어서, 아래 'p, span …' 글자색 규칙 대신 제목 색을 따르게 함 */
h2 [data-heading-text], h3 [data-heading-text] { color: inherit; }
.stTabs [data-baseweb="tab-list"] {
    background: transparent;
    border-bottom: 2px solid var(--lcw-tab-border);
    gap: 0;
}
.stTabs [data-baseweb="tab"] {
    color: var(--lcw-tab) !important;
    font-family: 'Cinzel', 'Noto Sans KR', sans-serif;
    font-size: 0.8rem;
    letter-spacing: 1.5px;
    text-transform: uppercase;
    padding: 0.65rem 1.4rem;
    border-radius: 0 !important;
    border-bottom: 3px solid transparent;
    background: transparent !important;
    transition: all 0.2s;
}
.stTabs [data-baseweb="tab"]:hover { color: var(--lcw-tab-hover) !important; }
.stTabs [aria-selected="true"] {
    color: var(--lcw-tab-active) !important;
    font-weight: 700;
    background: var(--lcw-tab-active-bg) !important;
}
.stTabs [data-baseweb="tab-highlight"] {
    background: var(--lcw-tab-line) !important;
    height: 3px !important;
}
.stTabs [data-baseweb="tab-panel"] { background: transparent; padding-top: 1rem; }
.stButton > button {
    background: #FFFFFF;
    color: #334155;
    border: 1px solid #E2E8F0;
    border-radius: 6px;
    font-family: 'Noto Sans KR', sans-serif;
    font-size: 0.82rem;
    padding: 0.35rem 0.9rem;
    transition: all 0.18s ease;
    box-shadow: 0 1px 3px rgba(15,23,42,0.05);
}
.stButton > button:hover {
    background: var(--lcw-btn-hover-bg);
    border-color: var(--lcw-btn-hover-border);
    box-shadow: var(--lcw-btn-hover-shadow);
}
.stButton > button[kind="primary"] {
    background: var(--lcw-primary-bg);
    color: #FFFFFF !important;
    font-weight: 700;
    border: none;
    box-shadow: var(--lcw-primary-shadow);
}
.stButton > button[kind="primary"]:hover {
    background: var(--lcw-primary-hover-bg);
    box-shadow: var(--lcw-primary-hover-shadow);
}
.stTextInput input, .stNumberInput input {
    background: #FFFFFF !important;
    color: #1E293B !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 6px !important;
}
.stTextInput input:focus, .stNumberInput input:focus {
    border-color: var(--lcw-focus) !important;
    box-shadow: 0 0 0 2px var(--lcw-focus-ring) !important;
}
.stTextInput input::placeholder { color: #94A3B8 !important; }
.stSelectbox > div > div {
    background: #FFFFFF !important;
    border: 1px solid #E2E8F0 !important;
    border-radius: 6px !important;
    color: #1E293B !important;
}
.stSelectbox > div > div:focus-within { border-color: var(--lcw-focus) !important; }
[data-baseweb="popover"] { background: #FFFFFF !important; border: 1px solid #E2E8F0 !important; }
[data-baseweb="menu"]    { background: #FFFFFF !important; }
[data-baseweb="option"]  { background: #FFFFFF !important; color: #334155 !important; }
[data-baseweb="option"]:hover, [data-baseweb="option"][aria-selected="true"] {
    background: var(--lcw-option-hover-bg) !important; color: var(--lcw-option-hover-text) !important;
}
.stSlider [data-baseweb="slider"] div[role="slider"] { background: var(--lcw-accent) !important; border: 2px solid #FFFFFF !important; }
.stSlider [data-testid="stSliderTrackActive"] { background: var(--lcw-accent-soft) !important; }
.stRadio label { color: #334155 !important; }
.stRadio [data-baseweb="radio"] div { border-color: #CBD5E1 !important; }
.stRadio [aria-checked="true"] div { background: var(--lcw-accent) !important; border-color: var(--lcw-accent) !important; }
.stCheckbox label { color: #334155 !important; }
.stCheckbox [data-baseweb="checkbox"] div { border-color: #CBD5E1 !important; background: #FFFFFF !important; }
.stCheckbox [aria-checked="true"] div { background: var(--lcw-accent) !important; border-color: var(--lcw-accent) !important; }
.stExpander { border: 1px solid var(--lcw-soft-border) !important; border-radius: 8px !important; background: var(--lcw-soft-bg) !important; }
.stExpander summary { color: var(--lcw-summary) !important; font-size: 0.85rem; }
.stExpander summary:hover { color: var(--lcw-summary-hover) !important; }
div[data-testid="stNotification"] {
    background: var(--lcw-soft-bg) !important;
    border: 1px solid var(--lcw-soft-border) !important;
    border-left: 3px solid var(--lcw-note-line) !important;
    color: #1E293B !important;
    border-radius: 6px !important;
}
hr { border-color: var(--lcw-soft-border) !important; margin: 1em 0; }
p, span, label, .stMarkdown { color: #334155; }
.stCaption, small { color: #64748B !important; font-size: 0.78rem; }
.stDataFrame { border: 1px solid #E2E8F0; border-radius: 6px; }
.stDataFrame thead tr th {
    background: var(--lcw-table-head-bg) !important; color: var(--lcw-table-head-text) !important;
    font-family: 'Cinzel', 'Noto Sans KR', sans-serif; font-size: 0.76rem; letter-spacing: 1px;
    border-bottom: 1px solid #E2E8F0 !important;
}
.stDataFrame tbody tr td { background: #FFFFFF !important; color: #1E293B !important; }
.stDataFrame tbody tr:hover td { background: #F8FAFC !important; }
::-webkit-scrollbar { width: 5px; height: 5px; }
::-webkit-scrollbar-track { background: #F1F5F9; }
::-webkit-scrollbar-thumb { background: var(--lcw-scroll); border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: var(--lcw-scroll-hover); }

/* 플레이어 목록 테이블 테두리를 위한 커스텀 스타일 */
div[data-testid="stVerticalBlockBorderWrapper"] {
    border: 1px solid var(--lcw-soft-border) !important;
    border-radius: 8px !important;
    background: #FFFFFF !important;
    padding: 1rem !important;
    overflow: hidden;
    box-shadow: 0 1px 3px rgba(15,23,42,0.03);
}

/* ── 모바일 반응형 ── */
@media (max-width: 768px) {
    .main .block-container, [data-testid="stMainBlockContainer"] {
        padding: 0.6rem 0.8rem 1.5rem !important;
        max-width: calc(100% - 1rem) !important;
        margin: 3.25rem auto 1.5rem !important;
    }
    .lcw-hero { aspect-ratio: auto !important; min-height: 170px !important; padding: 1rem 1.1rem 1.8rem !important; }
    .lcw-hero-credit { font-size: 0.6rem !important; bottom: 6px !important; padding: 1px 7px !important; }
    .lcw-hero:not(.lcw-hero-r) .lcw-hero-credit { right: 8px !important; }
    .lcw-hero-r .lcw-hero-credit { left: 8px !important; }
    /* 좁은 배너에서는 제목 주변 글씨를 줄이고 작은 장식은 숨겨 제목과 겹치지 않게 */
    .lcw-hero-kicker { font-size: 0.58rem !important; letter-spacing: 2.5px !important; margin-bottom: 0.25rem !important; gap: 0.35rem !important; }
    .lcw-hero-kicker-line { width: 12px !important; }
    .lcw-hero-sub { font-size: 0.56rem !important; letter-spacing: 2px !important; }
    .lcw-hero-spark { display: none; }
    /* 컬럼 자동 줄바꿈 */
    [data-testid="stHorizontalBlock"] {
        flex-wrap: wrap !important;
    }
    [data-testid="column"] {
        min-width: min(100%, 280px) !important;
        flex: 1 1 280px !important;
    }
    /* 탭 레이블 크기 축소 */
    .stTabs [data-baseweb="tab"] {
        font-size: 0.62rem !important;
        padding: 0.5rem 0.55rem !important;
        letter-spacing: 0.3px !important;
    }
    /* 타이틀 배너 */
    .lcw-hero-title { font-size: 1.4rem !important; letter-spacing: 2px !important; }
    /* 버튼 */
    .stButton > button { font-size: 0.78rem !important; padding: 0.3rem 0.6rem !important; }
    /* 헤더 */
    h2, h3 { font-size: 1.05rem !important; letter-spacing: 1px !important; }
    p, span, label, .stMarkdown { font-size: 0.82rem !important; }
    /* 슬라이더 레이블 */
    .stSlider label { font-size: 0.78rem !important; }
    /* expander */
    .stExpander summary { font-size: 0.8rem !important; }
}
@media (max-width: 480px) {
    [data-testid="column"] {
        min-width: 100% !important;
        flex: 1 1 100% !important;
    }
    .stTabs [data-baseweb="tab"] {
        font-size: 0.58rem !important;
        padding: 0.45rem 0.4rem !important;
    }
}
</style>
""", unsafe_allow_html=True)

# ─── 상단 배너: 접속할 때마다 테마의 시즌 스킨 중 하나를 랜덤으로 (Riot Data Dragon) ─────
if st.session_state.get("hero_skin") not in THEME["skins"]:  # 세션(접속)마다 한 번만 뽑음 → 새로고침하면 바뀜
    st.session_state.hero_skin = random.choice(THEME["skins"])
HERO_SKIN = st.session_state.hero_skin
_hero_url = SPLASH_URL.format(HERO_SKIN[0], HERO_SKIN[1])

# ─── 타이틀 배너 ──────────────────────────────────────────────────
# 제목이 있는 쪽만 살짝 어둡게, 나머지는 스킨 일러스트가 그대로 보이도록.
# 인물이 왼쪽에 있는 스킨("R")은 제목·어두운 쪽·장식을 오른쪽으로 뒤집어 얼굴을 가리지 않게 함
_H = THEME["hero"]
_hero_r = len(HERO_SKIN) > 4 and HERO_SKIN[4] == "R"
_dir = 270 if _hero_r else 90
_ov = _H["overlay_rgb"]
_hero_bg = (f"linear-gradient({_dir}deg, rgba({_ov},0.84) 0%, rgba({_ov},0.52) 38%, rgba({_ov},0) 65%), "
            f"url('{_hero_url}') center {HERO_SKIN[3]}% / cover no-repeat, {_H['fallback']}")
_sparkles = "".join(
    f"<span class=\"lcw-hero-spark\" style=\"position:absolute; left:{100 - x - 2 if _hero_r else x}%; top:{y}%; font-size:{sz}rem; "
    f"color:{c}; opacity:0.85; text-shadow:0 0 8px {c};\">{_H['icon']}</span>"
    for x, y, sz, c in _H["sparkles"]
)
if _H.get("kicker"):
    if _H.get("kicker_line"):
        _kicker = (
            f"<div class=\"lcw-hero-kicker\" style=\"display:inline-flex; align-items:center; gap:0.55rem; "
            f"font-family:'Cinzel','Noto Sans KR',sans-serif; font-size:0.74rem; font-weight:700; "
            f"color:{_H['kicker_color']}; letter-spacing:4.5px; margin-bottom:0.45rem; "
            f"text-shadow:0 1px 6px rgba(0,0,0,0.8);\">"
            f"<span class=\"lcw-hero-kicker-line\" style=\"display:inline-block; width:18px; height:1px; background:{_H['kicker_line']};\"></span>"
            f"{_H['icon']} {_H['kicker']} {_H['icon']}"
            f"<span class=\"lcw-hero-kicker-line\" style=\"display:inline-block; width:18px; height:1px; background:{_H['kicker_line']};\"></span>"
            f"</div>"
        )
    else:
        _kicker = (
            f"<div class=\"lcw-hero-kicker\" style=\"font-family:'Cinzel','Noto Sans KR',sans-serif; font-size:0.78rem; font-weight:700; "
            f"color:{_H['kicker_color']}; letter-spacing:6px; margin-bottom:0.35rem; "
            f"text-shadow:0 1px 6px rgba(0,0,0,0.75);\">{_H['kicker']}</div>"
        )
else:
    _kicker = ""
_title_font = _H.get("title_font", "'Cinzel','Noto Sans KR',sans-serif")
_title_color = _H.get("title_color", "#FFFFFF")
_title_tracking = _H.get("title_tracking", "6px")
_title_text = f"{_H['icon']} 내전 관리 시스템 {_H['icon']}" if _H.get("title_icons", True) else "내전 관리 시스템"
_sub_tracking = _H.get("subtitle_tracking", "5px")
_credit_side = "left" if _hero_r else "right"
st.html(f"""
<div class="lcw-hero{' lcw-hero-r' if _hero_r else ''}" style="position:relative; border-radius:14px; overflow:hidden; background:{_hero_bg};
     display:flex; flex-direction:column; justify-content:center; align-items:{'flex-end' if _hero_r else 'flex-start'};
     text-align:{'right' if _hero_r else 'left'}; margin-bottom:0.6rem;
     border:1px solid {_H['border']};
     box-shadow:{_H['shadow']};">
    {_sparkles}
    {_kicker}
    <div class="lcw-hero-title" style="font-family:{_title_font}; font-size:2.15rem; font-weight:700; color:{_title_color}; letter-spacing:{_title_tracking}; text-shadow:0 0 16px {_H['title_glow']}, 0 2px 12px rgba(4,12,10,0.85);">
        {_title_text}
    </div>
    <div class="lcw-hero-sub" style="font-family:'Noto Sans KR',sans-serif; font-size:0.72rem; color:{_H['subtitle_color']}; letter-spacing:{_sub_tracking}; margin-top:0.45rem; text-shadow:0 1px 8px rgba(0,0,0,0.8);">
        LEAGUE OF LEGENDS &nbsp;·&nbsp; CUSTOM MATCH SYSTEM
    </div>
    <div style="width:180px; max-width:55%; height:1.5px; margin-top:0.75rem; border-radius:2px; background:linear-gradient({_dir}deg,{_H['line_colors']},transparent);"></div>
    <div class="lcw-hero-credit" style="position:absolute; {_credit_side}:12px; bottom:10px; font-family:'Noto Sans KR',sans-serif; font-size:0.7rem; color:#FFFFFF; background:{_H['credit_bg']}; border:1px solid {_H['credit_border']}; border-radius:999px; padding:2px 10px;">
        {_H['icon']} {html_escape(HERO_SKIN[2])}
    </div>
</div>
""")

# ─── 세션 초기화 ──────────────────────────────────────────────────
if "admin_authed" not in st.session_state:
    st.session_state.admin_authed = False
if "team_result" not in st.session_state:
    st.session_state.team_result = None
# 이전 세션의 4-tuple 형식 호환 처리
if isinstance(st.session_state.team_result, tuple) and len(st.session_state.team_result) == 4:
    st.session_state.team_result = None
if "chk_reset_count" not in st.session_state:
    st.session_state.chk_reset_count = 0
if "chk_all_default" not in st.session_state:
    st.session_state.chk_all_default = False
if "editing_match" not in st.session_state:
    st.session_state.editing_match = None


# ─── matches.json 유틸리티 ────────────────────────────────────────

def _get_repo():
    from github import Github
    token = st.secrets.get("GITHUB_TOKEN", "")
    repo_name = st.secrets.get("REPO_NAME", "")
    return Github(token).get_repo(repo_name)


def sort_matches_by_date(matches: list) -> list:
    """경기 시각(date) 기준 최신 경기가 앞에 오도록 정렬.
    같은 시각이면 기존 순서(나중에 등록한 경기가 앞)를 유지한다."""
    return sorted(matches, key=lambda m: m.get("date", ""), reverse=True)


def load_matches() -> list:
    try:
        repo = _get_repo()
        try:
            contents = repo.get_contents(MATCHES_FILE)
            data = json.loads(contents.decoded_content.decode("utf-8"))
            return sort_matches_by_date(data.get("matches", []))
        except GithubException as e:
            if e.status == 404:
                return []
            raise
    except Exception as e:
        st.error(f"경기 기록 로드 오류: {str(e)}")
        return []


def save_matches(matches: list, commit_msg: str = "update: matches data") -> bool:
    try:
        repo = _get_repo()
        data = json.dumps({"matches": sort_matches_by_date(matches)}, ensure_ascii=False, indent=2)
        try:
            contents = repo.get_contents(MATCHES_FILE)
            repo.update_file(MATCHES_FILE, commit_msg, data, contents.sha)
        except GithubException as e:
            if e.status == 404:
                repo.create_file(MATCHES_FILE, commit_msg, data)
            else:
                raise
        return True
    except Exception as e:
        st.error(f"경기 기록 저장 오류: {str(e)}")
        return False


def save_match_summaries(summaries: dict) -> bool:
    """AI 경기 요약 저장. summaries: {경기 ID: summarize_match() 결과}.
    저장 직전에 최신 경기 기록을 다시 읽어 요약 필드만 바꾼다."""
    matches = load_matches()
    hit = 0
    for m in matches:
        if m.get("id") in summaries:
            m["ai_summary"] = summaries[m["id"]]
            hit += 1
    if not hit:
        return False
    return save_matches(matches, commit_msg=f"feat: AI 경기 요약 {hit}개 저장")


def generate_and_save_summary(match: dict) -> tuple[bool, str]:
    """AI 경기 요약을 만들어 저장 → (성공 여부, 실패 이유)"""
    try:
        summary = summarize_match(match)
    except AIError as e:
        return False, str(e)
    if not save_match_summaries({match["id"]: summary}):
        return False, "요약은 만들었지만 저장하지 못했어요."
    match["ai_summary"] = summary
    return True, ""


def save_players_and_matches(players: list, matches: list, commit_msg: str) -> bool:
    """플레이어 전적(players.json)과 경기 기록(matches.json)을 GitHub 커밋 하나로 함께 저장.
    두 파일을 따로 커밋하면 중간에 실패했을 때 한쪽만 저장될 수 있으므로,
    Git Data API로 두 파일을 한 커밋에 담아 브랜치를 한 번에 옮긴다.
    실패하면 아무 파일도 바뀌지 않는다."""
    from github import InputGitTreeElement
    files = {
        DATA_FILE_PATH: json.dumps({"players": players}, ensure_ascii=False, indent=2),
        MATCHES_FILE: json.dumps({"matches": sort_matches_by_date(matches)}, ensure_ascii=False, indent=2),
    }
    try:
        repo = _get_repo()
        branch = repo.default_branch
        elements = [
            InputGitTreeElement(path, "100644", "blob", sha=repo.create_git_blob(content, "utf-8").sha)
            for path, content in files.items()
        ]
        last_err = None
        for _ in range(3):
            try:
                ref = repo.get_git_ref(f"heads/{branch}")
                base = repo.get_git_commit(ref.object.sha)
                tree = repo.create_git_tree(elements, base.tree)
                commit = repo.create_git_commit(commit_msg, tree, [base])
                ref.edit(commit.sha)  # fast-forward가 아니면 실패 → 브랜치가 그새 움직인 것이므로 다시 시도
                return True
            except GithubException as e:
                if e.status not in (409, 422):
                    raise
                last_err = e
                time.sleep(1)
        raise last_err
    except Exception as e:
        st.error(f"전적 저장 오류: {str(e)} (아무것도 저장되지 않았습니다. 다시 시도해 주세요.)")
        return False


def find_recent_same_match(matches: list, blue_ids, red_ids, winner: str,
                           within_min: int = 30) -> dict | None:
    """같은 10명이 같은 팀 구성으로 같은 쪽이 이긴 경기가 최근 within_min분 안에 등록됐는지 확인.
    (같은 경기를 실수로 두 번 등록하는 것 방지용. 등록 시각이 없는 예전 경기는 경기 시각 기준)"""
    kst = timezone(timedelta(hours=9))
    now = datetime.now(kst)
    teams = {frozenset(blue_ids), frozenset(red_ids)}
    win_ids = frozenset(blue_ids if winner == "blue" else red_ids)
    for m in matches:
        try:
            t = datetime.strptime(m.get("registered_at") or m.get("date", ""), "%Y-%m-%d %H:%M").replace(tzinfo=kst)
        except ValueError:
            continue
        if not timedelta(minutes=-1) <= now - t <= timedelta(minutes=within_min):
            continue
        mb = frozenset(pi.get("puuid") for pi in m.get("blue_team", []))
        mr = frozenset(pi.get("puuid") for pi in m.get("red_team", []))
        if {mb, mr} == teams and (mb if m.get("winner") == "blue" else mr) == win_ids:
            return m
    return None


def record_match_batch(blue_team, red_team, winner, positions,
                       champions=None, bans=None, player_stats=None,
                       match_date=None, extra=None, match_id=None) -> str:
    """
    모든 플레이어 stats 일괄 업데이트 + matches.json 저장 (GitHub 커밋 1회로 함께 저장)
    반환: "ok" | "duplicate"(같은 match_id 경기가 이미 저장됨) | "error"
    positions: {puuid: position_str}
    champions: {puuid: champion_name}  (optional)
    bans: {"blue": [champ,...], "red": [champ,...]}  (optional)
    player_stats: {puuid: {"kills":int,"deaths":int,"assists":int,"damage":int}}  (optional)
    winner: "blue" or "red"
    match_date: "YYYY-MM-DD HH:MM" 실제 경기 시각 (optional, 없으면 등록 시각)
    extra: 경기 기록에 함께 저장할 추가 정보 (optional, 예: {"lcu_game_id": 123})
    match_id: 입력 폼마다 미리 정해 둔 경기 ID (optional). 버튼이 두 번 눌려도
              같은 ID 경기가 이미 있으면 저장하지 않는다.
    """
    if champions is None:
        champions = {}
    if bans is None:
        bans = {"blue": [], "red": []}
    if player_stats is None:
        player_stats = {}
    matches = load_matches()
    if match_id and any(m.get("id") == match_id for m in matches):
        return "duplicate"
    lcu_gid = (extra or {}).get("lcu_game_id")
    if lcu_gid and any(str(m.get("lcu_game_id")) == str(lcu_gid) for m in matches):
        return "duplicate"
    players = load_players()
    if not players:
        return "error"
    player_map = {p["puuid"]: p for p in players}

    match_id = match_id or str(uuid.uuid4())[:8]
    now_str = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")
    match_record = {
        "id": match_id,
        "date": match_date or now_str,
        "registered_at": now_str,
        "blue_team": [],
        "red_team": [],
        "winner": winner,
        "bans": bans,
    }

    # ELO: 게임 전 팀 평균 MMR로 기대 승률 계산
    def _team_avg(team):
        # 솔랭 무관, 순수 내전 성적만으로 기대 승률 계산 (기준 1500)
        mmrs = [1500 + player_map[p["puuid"]].get("inhouse_delta", 0)
                for p in team if p["puuid"] in player_map]
        return sum(mmrs) / len(mmrs) if mmrs else 1500

    blue_avg = _team_avg(blue_team)
    red_avg  = _team_avg(red_team)
    exp_blue = 1 / (1 + 10 ** ((red_avg - blue_avg) / 400))
    elo_exp  = {"blue": exp_blue, "red": 1 - exp_blue}
    played = games_before_counts(matches, match_record["date"])

    for side, team in [("blue", blue_team), ("red", red_team)]:
        is_win = side == winner
        for pi in team:
            puuid = pi["puuid"]
            pos = positions.get(puuid, "TOP")
            if puuid in player_map:
                p = player_map[puuid]
                stats = p.setdefault("inhouse_stats", {
                    "win": 0, "loss": 0,
                    "positions": {x: 0 for x in POSITIONS},
                    "position_wins": {x: 0 for x in POSITIONS},
                })
                stats.setdefault("position_wins", {x: 0 for x in POSITIONS})
                if is_win:
                    stats["win"] = stats.get("win", 0) + 1
                    stats["position_wins"][pos] = stats["position_wins"].get(pos, 0) + 1
                else:
                    stats["loss"] = stats.get("loss", 0) + 1
                stats["positions"][pos] = stats["positions"].get(pos, 0) + 1
                champ = champions.get(puuid, "")
                if champ:
                    pos_champs = stats.setdefault("position_champions", {})
                    pos_champs.setdefault(pos, {})
                    pos_champs[pos][champ] = pos_champs[pos].get(champ, 0) + 1
                solo_mmr = p.get("solo_mmr", calculate_mmr(
                    p["solo_tier"], p.get("solo_rank", ""), p.get("solo_lp", 0), 0, 0
                ))
                # 기존 플레이어 첫 ELO 전환 시 현재 조정치 유지
                if "inhouse_delta" not in p:
                    p["inhouse_delta"] = p.get("mmr", solo_mmr) - solo_mmr
                actual = 1 if is_win else 0
                elo_delta = round(elo_k(played.get(puuid, 0)) * (actual - elo_exp[side]))
                p["inhouse_delta"] += elo_delta
                p["mmr"] = max(0, solo_mmr + p["inhouse_delta"])
            else:
                elo_delta = 0
            entry = {
                "puuid":     puuid,
                "name":      pi["name"],
                "tag":       pi.get("tag", ""),
                "position":  pos,
                "champion":  champions.get(puuid, ""),
                "mmr_delta": elo_delta,
            }
            if puuid in player_stats:
                entry["stats"] = player_stats[puuid]
            match_record[f"{side}_team"].append(entry)

    if extra:
        match_record.update({k: v for k, v in extra.items() if k not in match_record})

    matches.insert(0, match_record)
    ok = save_players_and_matches(list(player_map.values()), matches,
                                  commit_msg=f"feat: add match {match_id}")
    return "ok" if ok else "error"


def _revert_match_stats(player_map: dict, match: dict) -> None:
    """경기 하나의 전적·MMR 변동을 플레이어 데이터에서 차감 (메모리에서만, 저장은 호출한 쪽에서)"""
    for side, team in [("blue", match["blue_team"]), ("red", match["red_team"])]:
        is_win = side == match["winner"]
        for pi in team:
            puuid = pi["puuid"]
            pos = pi.get("position", "TOP")
            if puuid not in player_map:
                continue
            p = player_map[puuid]
            stats = p.get("inhouse_stats", {})
            if not stats:
                continue
            if is_win:
                stats["win"] = max(0, stats.get("win", 0) - 1)
                pw = stats.get("position_wins", {})
                pw[pos] = max(0, pw.get(pos, 0) - 1)
                stats["position_wins"] = pw
            else:
                stats["loss"] = max(0, stats.get("loss", 0) - 1)
            pp = stats.get("positions", {})
            pp[pos] = max(0, pp.get(pos, 0) - 1)
            stats["positions"] = pp
            # 포지션별 챔피언 픽 카운트 차감
            champ = pi.get("champion", "")
            if champ:
                pos_champs = stats.get("position_champions", {})
                if pos_champs.get(pos, {}).get(champ, 0) > 0:
                    pos_champs[pos][champ] -= 1
                    if pos_champs[pos][champ] == 0:
                        del pos_champs[pos][champ]
            solo_mmr = p.get("solo_mmr", calculate_mmr(
                p["solo_tier"], p.get("solo_rank", ""), p.get("solo_lp", 0), 0, 0
            ))
            if "inhouse_delta" not in p:
                p["inhouse_delta"] = p.get("mmr", solo_mmr) - solo_mmr
            elo_delta = pi.get("mmr_delta", 0)
            p["inhouse_delta"] -= elo_delta
            p["mmr"] = max(0, solo_mmr + p["inhouse_delta"])


def delete_match(match: dict) -> bool:
    """경기 삭제: 전적 차감과 경기 기록 삭제를 커밋 하나로 함께 저장"""
    players = load_players()
    if not players:
        return False
    player_map = {p["puuid"]: p for p in players}
    _revert_match_stats(player_map, match)
    matches = [m for m in load_matches() if m.get("id") != match["id"]]
    return save_players_and_matches(list(player_map.values()), matches,
                                    commit_msg=f"delete: match {match['id']}")


def update_match(old_match: dict, new_match: dict) -> bool:
    """경기 수정: 기존 stats 원복 후 새 데이터로 재적용 (커밋 하나로 함께 저장)"""
    players = load_players()
    if not players:
        return False
    player_map = {p["puuid"]: p for p in players}
    _revert_match_stats(player_map, old_match)

    winner = new_match["winner"]

    # ELO: 순수 내전 성적(inhouse_delta)만으로 기대 승률 재계산
    def _avg(side_key):
        mmrs = [1500 + player_map[pi["puuid"]].get("inhouse_delta", 0)
                for pi in new_match[f"{side_key}_team"]
                if pi["puuid"] in player_map]
        return sum(mmrs) / len(mmrs) if mmrs else 1500

    b_avg = _avg("blue")
    r_avg = _avg("red")
    exp_b = 1 / (1 + 10 ** ((r_avg - b_avg) / 400))
    elo_exp = {"blue": exp_b, "red": 1 - exp_b}
    all_matches = load_matches()
    played = games_before_counts(all_matches, new_match["date"], exclude_id=new_match["id"])

    for side in ["blue", "red"]:
        is_win = side == winner
        for pi in new_match[f"{side}_team"]:
            puuid = pi["puuid"]
            pos = pi.get("position", "TOP")
            champ = pi.get("champion", "")
            if puuid not in player_map:
                continue
            p = player_map[puuid]
            stats = p.setdefault("inhouse_stats", {
                "win": 0, "loss": 0,
                "positions": {x: 0 for x in POSITIONS},
                "position_wins": {x: 0 for x in POSITIONS},
            })
            stats.setdefault("position_wins", {x: 0 for x in POSITIONS})
            if is_win:
                stats["win"] = stats.get("win", 0) + 1
                stats["position_wins"][pos] = stats["position_wins"].get(pos, 0) + 1
            else:
                stats["loss"] = stats.get("loss", 0) + 1
            stats["positions"][pos] = stats["positions"].get(pos, 0) + 1
            if champ:
                pos_champs = stats.setdefault("position_champions", {})
                pos_champs.setdefault(pos, {})
                pos_champs[pos][champ] = pos_champs[pos].get(champ, 0) + 1
            solo_mmr = p.get("solo_mmr", calculate_mmr(
                p["solo_tier"], p.get("solo_rank", ""), p.get("solo_lp", 0), 0, 0
            ))
            if "inhouse_delta" not in p:
                p["inhouse_delta"] = p.get("mmr", solo_mmr) - solo_mmr
            actual = 1 if is_win else 0
            elo_delta = round(elo_k(played.get(puuid, 0)) * (actual - elo_exp[side]))
            p["inhouse_delta"] += elo_delta
            p["mmr"] = max(0, solo_mmr + p["inhouse_delta"])
            pi["mmr_delta"] = elo_delta

    updated = [new_match if m["id"] == new_match["id"] else m for m in all_matches]
    return save_players_and_matches(list(player_map.values()), updated,
                                    commit_msg=f"update: edit match {new_match['id']}")


def _norm_inhouse_stats(stats: dict) -> dict:
    """비교용: 0인 값과 빈 항목을 뺀 전적 통계"""
    return {
        "win": stats.get("win", 0),
        "loss": stats.get("loss", 0),
        "positions": {k: v for k, v in stats.get("positions", {}).items() if v},
        "position_wins": {k: v for k, v in stats.get("position_wins", {}).items() if v},
        "position_champions": {
            pos: {c: n for c, n in champs.items() if n}
            for pos, champs in stats.get("position_champions", {}).items()
            if any(champs.values())
        },
    }


def rebuild_inhouse_stats(players: list, matches: list) -> tuple[list, list]:
    """경기 기록(matches)만으로 모든 플레이어의 승패·포지션별 판수/승수·포지션별 챔피언을 다시 계산.
    반환: (새 플레이어 목록, 바뀌는 플레이어 [(플레이어, 기존 통계, 새 통계)]). MMR은 건드리지 않는다."""
    import copy
    rebuilt: dict[str, dict] = {}
    for m in matches:
        for side in ("blue", "red"):
            is_win = side == m.get("winner")
            for pi in m.get(f"{side}_team", []):
                st_ = rebuilt.setdefault(pi.get("puuid"), {
                    "win": 0, "loss": 0,
                    "positions": {x: 0 for x in POSITIONS},
                    "position_wins": {x: 0 for x in POSITIONS},
                    "position_champions": {},
                })
                pos = pi.get("position", "TOP")
                st_["positions"][pos] = st_["positions"].get(pos, 0) + 1
                if is_win:
                    st_["win"] += 1
                    st_["position_wins"][pos] = st_["position_wins"].get(pos, 0) + 1
                else:
                    st_["loss"] += 1
                if pi.get("champion"):
                    pc = st_["position_champions"].setdefault(pos, {})
                    pc[pi["champion"]] = pc.get(pi["champion"], 0) + 1
    new_players, changes = [], []
    for p in players:
        np_ = copy.deepcopy(p)
        old = p.get("inhouse_stats", {})
        new = rebuilt.get(p.get("puuid"), {
            "win": 0, "loss": 0,
            "positions": {x: 0 for x in POSITIONS},
            "position_wins": {x: 0 for x in POSITIONS},
            "position_champions": {},
        })
        if _norm_inhouse_stats(old) != _norm_inhouse_stats(new):
            np_["inhouse_stats"] = new
            changes.append((p, old, new))
        new_players.append(np_)
    return new_players, changes


def replay_inhouse_elo(matches: list, puuids) -> tuple[dict, dict]:
    """경기 기록을 오래된 경기부터 다시 재생해 내전 ELO 변동을 계산 ('ELO 전체 재계산'과 같은 방식).
    matches는 최신 경기가 앞에 오도록 정렬돼 있어야 한다. puuids에 없는 참가자는 계산에서 뺀다.
    반환: (플레이어별 최종 변동 {puuid: 누적 변동},
           플레이어별 경기 기록 {puuid: [(경기, 이번 경기 변동, 누적 변동)]} — 오래된 경기부터)"""
    delta = {pid: 0 for pid in puuids}
    played = {pid: 0 for pid in puuids}
    history: dict[str, list] = {pid: [] for pid in puuids}
    for match in reversed(matches):
        avg = {}
        for side in ("blue", "red"):
            mmrs = [1500 + delta[pi["puuid"]] for pi in match.get(f"{side}_team", [])
                    if pi.get("puuid") in delta]
            avg[side] = sum(mmrs) / len(mmrs) if mmrs else 1500
        exp_b = 1 / (1 + 10 ** ((avg["red"] - avg["blue"]) / 400))
        elo_exp = {"blue": exp_b, "red": 1 - exp_b}
        winner = match.get("winner", "blue")
        for side in ("blue", "red"):
            actual = 1 if side == winner else 0
            for pi in match.get(f"{side}_team", []):
                pid = pi.get("puuid")
                if pid not in delta:
                    continue
                d = round(elo_k(played[pid]) * (actual - elo_exp[side]))
                played[pid] += 1
                delta[pid] += d
                history[pid].append((match, d, delta[pid]))
    return delta, history


def recalculate_all_elo() -> bool:
    """전체 매치 히스토리를 ELO로 재시뮬레이션해 inhouse_delta 재산출.
    경기별 MMR 변동(mmr_delta)도 다시 계산한 값으로 바꿔, 경기 상세의 변동 합이 현재 MMR과 맞도록 함"""
    players = load_players()
    if not players:
        return False
    player_map = {p["puuid"]: p for p in players}
    matches = load_matches()
    final, history = replay_inhouse_elo(matches, player_map)
    for p in player_map.values():
        solo_mmr = p.get("solo_mmr", calculate_mmr(
            p.get("solo_tier", "UNRANKED"), p.get("solo_rank", ""), p.get("solo_lp", 0), 0, 0
        ))
        p["inhouse_delta"] = final[p["puuid"]]
        p["mmr"] = max(0, solo_mmr + p["inhouse_delta"])

    replayed = {(m["id"], pid): d for pid, recs in history.items() for m, d, _ in recs}
    for m in matches:
        for side in ("blue", "red"):
            for pi in m.get(f"{side}_team", []):
                if (m["id"], pi.get("puuid")) in replayed:
                    pi["mmr_delta"] = replayed[(m["id"], pi["puuid"])]

    return save_players_and_matches(
        list(player_map.values()), matches,
        commit_msg="update: recalculate all inhouse ELO from match history",
    )


# ─── 캐시된 로더 ─────────────────────────────────────────────────

@st.cache_data(ttl=300)
def get_players_cached():
    return load_players()


@st.cache_data(ttl=300)
def get_matches_cached():
    return load_matches()


@st.cache_data(ttl=3600 * 24)  # 24시간 캐시 (챔피언 목록은 자주 안 바뀜)
def get_champion_list() -> list[str]:
    """Riot Data Dragon에서 최신 챔피언 목록(한국어)을 가져옴. 실패 시 빈 목록."""
    try:
        import requests as _req
        ver = _req.get(
            "https://ddragon.leagueoflegends.com/api/versions.json", timeout=5
        ).json()[0]
        data = _req.get(
            f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/ko_KR/champion.json",
            timeout=10,
        ).json()
        names = sorted(c["name"] for c in data["data"].values())
        return [""] + names          # 첫 항목 빈 문자열 = 선택 안 함
    except Exception:
        return [""]


@st.cache_data(ttl=3600 * 24)
def get_champion_url_map() -> dict[str, str]:
    """한국어 챔피언 이름 → Data Dragon 이미지 URL 매핑. 실패 시 빈 딕셔너리."""
    try:
        import requests as _req
        ver = _req.get(
            "https://ddragon.leagueoflegends.com/api/versions.json", timeout=5
        ).json()[0]
        data = _req.get(
            f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/ko_KR/champion.json",
            timeout=10,
        ).json()
        base = f"https://ddragon.leagueoflegends.com/cdn/{ver}/img/champion/"
        return {c["name"]: base + c["image"]["full"] for c in data["data"].values()}
    except Exception:
        return {}


@st.cache_data(ttl=3600 * 24)
def get_champion_id_name_map() -> dict[int, str]:
    """챔피언 숫자 ID → 한국어 챔피언 이름 (Data Dragon). 실패 시 빈 딕셔너리."""
    try:
        import requests as _req
        ver = _req.get(
            "https://ddragon.leagueoflegends.com/api/versions.json", timeout=5
        ).json()[0]
        data = _req.get(
            f"https://ddragon.leagueoflegends.com/cdn/{ver}/data/ko_KR/champion.json",
            timeout=10,
        ).json()
        return {int(c["key"]): c["name"] for c in data["data"].values()}
    except Exception:
        return {}


# ─── 롤 클라이언트(LCU) 경기 파일 가져오기 ────────────────────────
# tools/lcu_export.py 가 만든 JSON을 읽어 전적 입력 폼을 자동으로 채운다.

LCU_EXPORT_FORMAT = "lol-civil-war/lcu-custom-game"
SMITE_SPELL_ID = 11
TOOLS_DIR = Path(__file__).resolve().parent / "tools"


def extract_lcu_ext_stats(raw: dict | None) -> dict:
    """롤 클라이언트 원본 선수 통계 → 경기 기록에 저장할 세부 지표 (CS·골드·시야·멀티킬 등)"""
    if not raw:
        return {}

    def g(k: str) -> int:
        try:
            return int(raw.get(k) or 0)
        except (TypeError, ValueError):
            return 0

    return {
        "cs":            g("totalMinionsKilled") + g("neutralMinionsKilled"),
        "gold":          g("goldEarned"),
        "level":         g("champLevel"),
        "damage_taken":  g("totalDamageTaken"),
        "vision_score":  g("visionScore"),
        "wards_placed":  g("wardsPlaced"),
        "wards_killed":  g("wardsKilled"),
        "control_wards": g("visionWardsBoughtInGame"),
        "double_kills":  g("doubleKills"),
        "triple_kills":  g("tripleKills"),
        "quadra_kills":  g("quadraKills"),
        "penta_kills":   g("pentaKills"),
        "first_blood":   bool(raw.get("firstBloodKill")),
    }


def extract_lcu_objectives(team_raw: dict | None) -> dict:
    """롤 클라이언트 원본 팀 기록 → 팀 오브젝트 기록"""
    if not team_raw:
        return {}

    def g(k: str) -> int:
        try:
            return int(team_raw.get(k) or 0)
        except (TypeError, ValueError):
            return 0

    return {
        "towers":          g("towerKills"),
        "inhibitors":      g("inhibitorKills"),
        "dragons":         g("dragonKills"),
        "barons":          g("baronKills"),
        "heralds":         g("riftHeraldKills"),
        "voidgrubs":       g("hordeKills"),
        "first_blood":     bool(team_raw.get("firstBlood")),
        "first_tower":     bool(team_raw.get("firstTower")),
        # 롤 클라이언트 원본 키 이름이 firstDargon(오타)으로 되어 있음
        "first_dragon":    bool(team_raw.get("firstDragon", team_raw.get("firstDargon"))),
        "first_baron":     bool(team_raw.get("firstBaron")),
        "first_inhibitor": bool(team_raw.get("firstInhibitor")),
    }


@st.cache_data(ttl=600, show_spinner=False)
def _lookup_riot_account(game_name: str, tag_line: str) -> dict:
    """Riot ID → 계정 정보 (닉네임이 바뀐 플레이어를 PUUID로 찾기 위해 사용)"""
    return get_puuid(game_name, tag_line)


def infer_team_positions(team: list[dict]) -> list[str]:
    """
    한 팀 5명의 포지션을 추정한다. (내전 기록은 포지션 정보가 부정확함)
    1) 강타 보유자 → 정글  2) 라인/역할 정보  3) 바텀 2명은 CS 많은 쪽이 원딜
    4) 남은 인원: CS가 가장 적은 사람 → 서포터, 나머지는 남은 포지션(주로 탑)
    """
    assigned: list[str | None] = [None] * len(team)
    taken: set[str] = set()

    def _assign(i: int, pos: str) -> None:
        if assigned[i] is None and pos not in taken:
            assigned[i] = pos
            taken.add(pos)

    smiters = [i for i, p in enumerate(team) if SMITE_SPELL_ID in (p.get("spell1Id"), p.get("spell2Id"))]
    if len(smiters) == 1:
        _assign(smiters[0], "JNG")

    lane_map = {"TOP": "TOP", "MIDDLE": "MID", "MID": "MID", "JUNGLE": "JNG"}
    for i, p in enumerate(team):
        lane = str(p.get("lane", "")).upper()
        role = str(p.get("role", "")).upper()
        if lane in lane_map:
            _assign(i, lane_map[lane])
        elif lane in ("BOTTOM", "BOT"):
            if role in ("CARRY", "DUO_CARRY"):
                _assign(i, "ADC")
            elif role in ("SUPPORT", "DUO_SUPPORT"):
                _assign(i, "SUP")

    bottoms = [i for i, p in enumerate(team)
               if assigned[i] is None and str(p.get("lane", "")).upper() in ("BOTTOM", "BOT")]
    for i in sorted(bottoms, key=lambda i: -team[i].get("cs", 0)):
        for pos in ("ADC", "SUP"):
            if pos not in taken:
                _assign(i, pos)
                break

    rest = [i for i in range(len(team)) if assigned[i] is None]
    remaining = [pos for pos in POSITIONS if pos not in taken]
    if rest and "SUP" in remaining:
        i = min(rest, key=lambda i: team[i].get("cs", 0))
        _assign(i, "SUP")
        rest.remove(i)
        remaining.remove("SUP")
    for i, pos in zip(rest, remaining):
        _assign(i, pos)
    return [pos or "TOP" for pos in assigned]


def build_lcu_import_plan(data: dict, players: list, matches: list,
                          overrides: dict | None = None) -> dict:
    """
    LCU 경기 파일 → 전적 입력 폼에 채울 내용(plan)
    overrides: {게임 Riot ID: 등록 플레이어 라벨} — 자동으로 못 찾은 아이디(부캐 등)를
               관리자가 이번 경기에 한해 등록 플레이어로 직접 연결한 것
    반환: {"errors", "warnings", "game_id", "date", "duration_min", "winner",
           "blue": [slot...], "red": [slot...], "bans": {"blue": [...], "red": [...]},
           "manual_candidates": [자동 연결 실패한 Riot ID...]}
    slot: {"riot_id", "player"(등록 플레이어 또는 None), "matched_by"("auto"/"manual"/None),
           "position", "champion", "kills", "deaths", "assists", "damage"}
    """
    plan: dict = {"errors": [], "warnings": [], "blue": [], "red": [],
                  "bans": {"blue": [], "red": []}, "manual_candidates": [],
                  "objectives": {}, "has_ext": False}
    overrides = overrides or {}
    if not isinstance(data, dict) or data.get("format") != LCU_EXPORT_FORMAT:
        plan["errors"].append("롤 클라이언트 내보내기 파일(custom_game_*.json)이 아닙니다.")
        return plan

    plan["game_id"] = data.get("gameId")
    plan["date"] = data.get("date")
    plan["duration_sec"] = int(data.get("gameDuration", 0))
    plan["duration_min"] = plan["duration_sec"] // 60
    plan["winner"] = data.get("winner")
    if plan["winner"] not in ("blue", "red"):
        plan["errors"].append("승리팀 정보를 읽을 수 없습니다.")

    champ_by_id = get_champion_id_name_map()
    if not champ_by_id:
        plan["warnings"].append("챔피언 이름 목록을 불러오지 못해 챔피언/밴은 비워둡니다.")

    by_label = {f"{p['name']}#{p.get('tag', '')}".casefold(): p for p in players}
    by_puuid = {p["puuid"]: p for p in players}

    for side in ("blue", "red"):
        team = [p for p in data.get("players", []) if p.get("team") == side]
        if len(team) != 5:
            plan["errors"].append(f"{'블루' if side == 'blue' else '레드'}팀 인원이 {len(team)}명입니다. (5명 필요)")
            continue
        positions = infer_team_positions(team)
        slots = []
        for lp, pos in zip(team, positions):
            game_name, tag_line = lp.get("gameName", ""), lp.get("tagLine", "")
            riot_id = f"{game_name}#{tag_line}"
            player = by_label.get(riot_id.casefold())
            if player is None and game_name and tag_line:
                acc = _lookup_riot_account(game_name, tag_line)
                if "error" not in acc:
                    player = by_puuid.get(acc["puuid"])
                    if player is not None:
                        plan["warnings"].append(
                            f"닉네임 변경 감지: 등록된 '{player['name']}#{player.get('tag', '')}' → "
                            f"현재 '{riot_id}' (같은 계정으로 연결했습니다)"
                        )
            matched_by = "auto" if player is not None else None
            if player is None:
                plan["manual_candidates"].append(riot_id)
                chosen = overrides.get(riot_id)
                if chosen:
                    player = by_label.get(chosen.casefold())
                    matched_by = "manual" if player is not None else None
            champ_id = lp.get("championId", 0)
            champ = champ_by_id.get(champ_id, "")
            if champ_by_id and not champ:
                plan["warnings"].append(f"{riot_id}: 챔피언(ID {champ_id})을 찾지 못해 비워둡니다.")
            slots.append({
                "riot_id": riot_id, "player": player, "matched_by": matched_by,
                "position": pos, "champion": champ,
                "kills": int(lp.get("kills", 0)), "deaths": int(lp.get("deaths", 0)),
                "assists": int(lp.get("assists", 0)), "damage": int(lp.get("damage", 0)),
                "ext": extract_lcu_ext_stats(lp.get("stats")),
            })
        slots.sort(key=lambda s: POSITIONS.index(s["position"]))
        plan[side] = slots
        plan["bans"][side] = [champ_by_id[c] for c in data.get("bans", {}).get(side, []) if c in champ_by_id]
        plan["objectives"][side] = extract_lcu_objectives(data.get("teams", {}).get(side))

    plan["has_ext"] = any(sl["ext"] for sl in plan["blue"] + plan["red"])
    if (plan["blue"] or plan["red"]) and not plan["has_ext"]:
        plan["warnings"].append(
            "이전 버전 스크립트로 만든 파일이라 CS·골드·시야·오브젝트 기록이 없습니다. "
            "위에서 lcu_export.py를 다시 받아 사용하면 함께 저장됩니다."
        )

    all_slots = plan["blue"] + plan["red"]
    unregistered = [s["riot_id"] for s in all_slots if s["player"] is None]
    if unregistered:
        plan["errors"].append(
            "등록되지 않은 아이디가 있습니다: " + ", ".join(unregistered)
            + " → 위 '등록되지 않은 아이디 연결'에서 플레이어를 고르거나, "
            "'플레이어 등록' 탭에서 먼저 등록해주세요."
        )
    matched = [s["player"]["puuid"] for s in all_slots if s["player"] is not None]
    if len(matched) != len(set(matched)):
        plan["errors"].append("같은 등록 플레이어가 두 자리 이상에 연결되었습니다. 연결을 확인해주세요.")

    gid = plan.get("game_id")
    dup = next((m for m in matches if gid and str(m.get("lcu_game_id")) == str(gid)), None)
    if dup:
        plan["errors"].append(f"이미 등록된 경기입니다. ({dup['date']} · 경기 ID {dup['id']})")
    elif not plan["errors"] and plan.get("date"):
        # 수동으로 먼저 등록한 같은 경기가 있는지 (같은 10명 + 경기 후 12시간 이내 등록)
        try:
            game_dt = datetime.strptime(plan["date"], "%Y-%m-%d %H:%M")
            blue_set = {s["player"]["puuid"] for s in plan["blue"]}
            for m in matches:
                m_dt = datetime.strptime(m["date"], "%Y-%m-%d %H:%M")
                m_sets = ({p["puuid"] for p in m.get("blue_team", [])},
                          {p["puuid"] for p in m.get("red_team", [])})
                if blue_set in m_sets and timedelta(0) <= m_dt - game_dt <= timedelta(hours=12):
                    plan["possible_dup"] = True
                    plan["warnings"].append(
                        f"같은 팀 구성의 경기가 {m['date']}에 이미 등록되어 있습니다 (경기 ID {m['id']}). "
                        "중복 등록이 아닌지 확인해주세요."
                    )
                    break
        except (ValueError, KeyError):
            pass
    return plan


_ADMIN_FORM_EXTRA_KEYS = (
    [f"{t}_{s}_{i}" for t in ("bk", "rk") for s in ("k", "d", "a", "dmg") for i in range(5)]
    + [f"{t}_ban_{i}" for t in ("b", "r") for i in range(5)]
    + [f"lcu_ext_{t}_{i}" for t in ("b", "r") for i in range(5)]
    + ["admin_winner"]
)


def _apply_lcu_plan(plan: dict, champ_options: list) -> None:
    """(버튼 콜백) 불러온 경기 내용을 전적 입력 폼 위젯 상태에 채운다."""
    ss = st.session_state
    valid = set(champ_options)
    ng = ss.get("_pick_gen", 0) + 1  # 새 키 세대로 선수/포지션/챔피언 위젯을 새로 만든다
    for side, pfx, kpfx in (("blue", "b", "bk"), ("red", "r", "rk")):
        for i, slot in enumerate(plan[side]):
            p = slot["player"]
            ss[f"{pfx}_pick_{i}_g{ng}"] = f"{p['name']}#{p['tag']}"
            ss[f"{pfx}_pos_{i}_g{ng}"] = slot["position"]
            ss[f"{pfx}_champ_{i}_g{ng}"] = slot["champion"] if slot["champion"] in valid else ""
            ss[f"{kpfx}_k_{i}"] = min(slot["kills"], 99)
            ss[f"{kpfx}_d_{i}"] = min(slot["deaths"], 99)
            ss[f"{kpfx}_a_{i}"] = min(slot["assists"], 99)
            ss[f"{kpfx}_dmg_{i}"] = min(slot["damage"], 200000)
            ss[f"lcu_ext_{pfx}_{i}"] = slot.get("ext", {})  # CS·골드·시야 등 (등록 시 함께 저장)
        bans = [b for b in plan["bans"][side] if b in valid]
        for i in range(5):
            ss[f"{pfx}_ban_{i}"] = bans[i] if i < len(bans) else ""
    ss["admin_winner"] = "블루팀" if plan["winner"] == "blue" else "레드팀"
    ss["_pick_gen"] = ng
    ss["lcu_import_meta"] = {
        "game_id": plan["game_id"], "date": plan["date"], "duration_min": plan["duration_min"],
        "duration_sec": plan.get("duration_sec", 0), "objectives": plan.get("objectives", {}),
    }


def _register_lcu_plan(plan: dict, champ_options: list) -> tuple[str, str]:
    """불러온 경기를 입력 폼을 거치지 않고 바로 등록. '전적 등록' 버튼과 같은 내용으로 저장한다.
    반환: (record_match_batch 결과, 경기 ID)"""
    valid = set(champ_options)
    positions, champions, stats = {}, {}, {}
    for slot in plan["blue"] + plan["red"]:
        pu = slot["player"]["puuid"]
        positions[pu] = slot["position"]
        if slot["champion"] and slot["champion"] in valid:
            champions[pu] = slot["champion"]
        s = {
            "kills": min(slot["kills"], 99), "deaths": min(slot["deaths"], 99),
            "assists": min(slot["assists"], 99), "damage": min(slot["damage"], 200000),
            **slot.get("ext", {}),
        }
        if any(v > 0 for v in s.values()):
            stats[pu] = s
    bans = {side: [b for b in plan["bans"][side] if b in valid][:5] for side in ("blue", "red")}
    extra = {"lcu_game_id": plan["game_id"]}
    if plan.get("duration_sec"):
        extra["duration"] = plan["duration_sec"]
    if any(plan.get("objectives", {}).values()):
        extra["objectives"] = plan["objectives"]
    match_id = str(uuid.uuid4())[:8]
    result = record_match_batch(
        [s["player"] for s in plan["blue"]], [s["player"] for s in plan["red"]],
        plan["winner"], positions, champions, bans,
        player_stats=stats or None, match_date=plan["date"], extra=extra, match_id=match_id,
    )
    return result, match_id


def _reset_admin_form() -> None:
    """(버튼 콜백) 불러온 경기를 취소하고 전적 입력 폼을 초기 상태로 되돌린다."""
    ss = st.session_state
    ss["_pick_gen"] = ss.get("_pick_gen", 0) + 1
    for k in _ADMIN_FORM_EXTRA_KEYS:
        ss.pop(k, None)
    ss.pop("lcu_import_meta", None)


def objectives_html(obj: dict) -> str:
    """팀 오브젝트 기록 → 작은 칩 HTML (포탑·드래곤·공허 유충·전령·바론·억제기 + 첫 기록)"""
    if not obj:
        return ""
    chip = ("display:inline-block;background:#FFFFFF;border:1px solid #E2E8F0;border-radius:4px;"
            "padding:0 6px;margin-right:4px;font-size:0.72rem;color:#334155;white-space:nowrap;")
    items = [("🗼", "포탑", "towers"), ("🐉", "드래곤", "dragons"), ("🐛", "유충", "voidgrubs"),
             ("🦀", "전령", "heralds"), ("👑", "바론", "barons"), ("🏛️", "억제기", "inhibitors")]
    html = "".join(
        f"<span style='{chip}' title='{label}'>{icon} {label} <b>{obj.get(key, 0)}</b></span>"
        for icon, label, key in items
    )
    firsts = [label for label, key in (("첫 킬", "first_blood"), ("첫 포탑", "first_tower"),
                                       ("첫 드래곤", "first_dragon"), ("첫 바론", "first_baron"))
              if obj.get(key)]
    if firsts:
        html += (f"<span style='font-size:0.7rem;color:#7C3AED;font-weight:600;white-space:nowrap;'>"
                 f"★ {' · '.join(firsts)}</span>")
    return html


def _lcu_preview_html(plan: dict) -> str:
    """불러온 경기 미리보기 표 (팀별 포지션/플레이어/챔피언/KDA/딜량)"""
    th = ("padding:0.35rem 0.5rem;font-size:0.72rem;font-weight:700;color:#475569;"
          "background:#F1F5F9;border-bottom:1px solid #CBD5E1;text-align:left;white-space:nowrap;")
    td = "padding:0.32rem 0.5rem;font-size:0.8rem;border-bottom:1px solid #F1F5F9;white-space:nowrap;"
    html = ""
    for side, title, color in (("blue", "🔵 블루팀", "#2563EB"), ("red", "🔴 레드팀", "#DC2626")):
        win = " · 승리 🏆" if plan.get("winner") == side else ""
        rows = ""
        for s in plan[side]:
            p = s["player"]
            if p is None:
                who = f"<span style='color:#DC2626;font-weight:700;'>❌ {s['riot_id']} (미등록)</span>"
            else:
                label = f"{p['name']}#{p.get('tag', '')}"
                who = f"<b>{label}</b>"
                if s.get("matched_by") == "manual":
                    who += (f" <span style='color:#7C3AED;font-size:0.72rem;'>"
                            f"(수동 연결 · 게임 아이디 {s['riot_id']})</span>")
                elif label.casefold() != s["riot_id"].casefold():
                    who += f" <span style='color:#94A3B8;font-size:0.72rem;'>(현재 {s['riot_id']})</span>"
            ext = s.get("ext") or {}
            ext_cells = (
                f"<td style='{td}text-align:right;'>{ext.get('cs', 0)}</td>"
                f"<td style='{td}text-align:right;'>{ext.get('gold', 0):,}</td>"
                f"<td style='{td}text-align:right;'>{ext.get('vision_score', 0)}</td>"
            ) if plan.get("has_ext") else ""
            rows += (
                f"<tr><td style='{td}'>{POSITION_KR[s['position']]}</td>"
                f"<td style='{td}'>{who}</td>"
                f"<td style='{td}'>{s['champion'] or '-'}</td>"
                f"<td style='{td}text-align:center;'>{s['kills']}/{s['deaths']}/{s['assists']}</td>"
                f"<td style='{td}text-align:right;'>{s['damage']:,}</td>{ext_cells}</tr>"
            )
        bans = ", ".join(plan["bans"].get(side, [])) or "-"
        ext_heads = (
            f"<th style='{th}text-align:right;'>CS</th><th style='{th}text-align:right;'>골드</th>"
            f"<th style='{th}text-align:right;'>시야</th>"
        ) if plan.get("has_ext") else ""
        obj_html = objectives_html(plan.get("objectives", {}).get(side, {}))
        html += (
            f"<div style='font-weight:700;color:{color};margin:0.6rem 0 0.25rem;'>{title}{win}</div>"
            f"<div style='overflow-x:auto;border:1px solid #E2E8F0;border-radius:6px;'>"
            f"<table style='border-collapse:collapse;width:100%;min-width:480px;'>"
            f"<thead><tr><th style='{th}'>포지션(추정)</th><th style='{th}'>플레이어</th>"
            f"<th style='{th}'>챔피언</th><th style='{th}text-align:center;'>K/D/A</th>"
            f"<th style='{th}text-align:right;'>딜량</th>{ext_heads}</tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
            f"<div style='font-size:0.75rem;color:#64748B;margin-top:0.25rem;'>"
            f"{obj_html + '&nbsp; ' if obj_html else ''}밴: {bans}</div>"
        )
    return html


def _lcu_map_key(gid, rid: str) -> str:
    """관리자가 직접 연결한 아이디(부캐 등) 선택칸의 위젯 키"""
    return f"lcu_map_{gid}_{rid}"


def _render_lcu_plan_detail(plan: dict, players: list, champ_list: list) -> None:
    """경기 하나: 미리보기 + 미등록 아이디 연결 + 오류/경고 + 입력 폼 불러오기 버튼"""
    ss = st.session_state
    gid = plan.get("game_id")
    if plan["blue"] or plan["red"]:
        st.markdown(_lcu_preview_html(plan), unsafe_allow_html=True)
    if plan["manual_candidates"]:
        st.markdown("**🔗 등록되지 않은 아이디 연결**")
        st.caption(
            "등록된 플레이어가 다른 아이디(부캐 등)로 플레이한 경우, "
            "이번 경기에 한해 그 플레이어로 연결해 등록할 수 있습니다."
        )
        auto_labels = {
            f"{sl['player']['name']}#{sl['player'].get('tag', '')}"
            for sl in plan["blue"] + plan["red"]
            if sl["player"] is not None and sl["matched_by"] == "auto"
        }
        map_options = [""] + [
            f"{p['name']}#{p.get('tag', '')}" for p in players
            if f"{p['name']}#{p.get('tag', '')}" not in auto_labels
        ]
        for rid in plan["manual_candidates"]:
            if ss.get(_lcu_map_key(gid, rid)) not in map_options:
                ss.pop(_lcu_map_key(gid, rid), None)
            st.selectbox(
                f"게임 아이디 {rid} →", map_options, key=_lcu_map_key(gid, rid),
                format_func=lambda x: x or "연결할 플레이어 선택",
            )
    for e in plan["errors"]:
        st.error(e)
    for w in plan["warnings"]:
        st.warning(w)
    st.button(
        "✏️ 입력 폼으로 불러오기 (포지션 등을 고쳐서 등록)",
        disabled=bool(plan["errors"]),
        on_click=_apply_lcu_plan, args=(plan, champ_list),
        key=f"lcu_apply_{gid}",
    )


def _clear_lcu_uploads() -> None:
    """(버튼 콜백) 올린 경기 파일 목록 비우기"""
    st.session_state["lcu_uploader_gen"] = st.session_state.get("lcu_uploader_gen", 0) + 1


def _bulk_register_lcu(plans: list, champ_list: list) -> None:
    """확인이 끝난 경기들을 오래된 경기부터 차례로 등록 (MMR 변동이 경기 순서대로 쌓이도록)"""
    msgs, new_ids = [], []
    bar = st.progress(0.0, text="전적 등록 중... (경기마다 GitHub 저장에 몇 초씩 걸려요)")
    for i, plan in enumerate(plans):
        result, mid = _register_lcu_plan(plan, champ_list)
        if result == "ok":
            new_ids.append(mid)
        elif result == "duplicate":
            msgs.append(("warn", f"{plan['date']} 경기는 이미 등록되어 있어 건너뛰었어요."))
        else:
            left = len(plans) - i
            msgs.append(("error", f"{plan['date']} 경기 등록 중 오류가 발생했어요. 이 경기부터 {left}경기는 "
                                  "저장되지 않았으니 다시 시도해 주세요."))
            break
        bar.progress((i + 1) / len(plans), text=f"전적 등록 중... ({i + 1}/{len(plans)})")
    bar.empty()
    st.cache_data.clear()
    if new_ids:
        msgs.insert(0, ("ok", f"✅ {len(new_ids)}경기를 등록했어요!"))
        for mid in new_ids:
            auto_summarize_new_match(mid)
    st.session_state["lcu_bulk_flash"] = msgs
    st.rerun()


def _render_lcu_games(files: list, players: list, champ_list: list) -> None:
    """올린 경기 파일들 → 경기별 상태·미리보기 + 한 번에 등록"""
    ss = st.session_state
    games: dict[str, dict] = {}  # 같은 경기 파일을 두 번 올려도 한 번만
    for f in files:
        try:
            data = json.loads(f.getvalue().decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            st.error(f"{f.name}: JSON 파일을 읽을 수 없습니다.")
            continue
        if not isinstance(data, dict) or data.get("format") != LCU_EXPORT_FORMAT:
            st.error(f"{f.name}: 롤 클라이언트 내보내기 파일(custom_game_*.json)이 아닙니다.")
            continue
        games.setdefault(str(data.get("gameId")), data)
    if not games:
        return

    matches = get_matches_cached()
    registered = {str(m["lcu_game_id"]) for m in matches if m.get("lcu_game_id")}
    loaded = str((ss.get("lcu_import_meta") or {}).get("game_id"))
    rows = []  # (gid, data, plan, status)
    with st.spinner("플레이어 확인 중..."):
        for gid, data in sorted(games.items(), key=lambda kv: kv[1].get("gameCreation") or 0):
            if gid in registered:
                rows.append((gid, data, None, "done"))
                continue
            rids = [f"{lp.get('gameName', '')}#{lp.get('tagLine', '')}" for lp in data.get("players", [])]
            overrides = {r: ss[_lcu_map_key(gid, r)] for r in rids if ss.get(_lcu_map_key(gid, r))}
            plan = build_lcu_import_plan(data, players, matches, overrides)
            if gid == loaded:
                status = "loaded"
            elif plan["errors"] or plan.get("possible_dup"):
                status = "check"
            else:
                status = "ready"
            rows.append((gid, data, plan, status))

    labels = {"ready": ("🟢", "바로 등록 가능"), "check": ("⚠️", "확인 필요"),
              "loaded": ("📝", "입력 폼에 불러옴"), "done": ("✅", "이미 등록됨")}
    counts = {s: sum(1 for r in rows if r[3] == s) for s in labels}
    st.markdown(" · ".join(
        [f"올린 경기 **{len(rows)}개**"]
        + [f"{icon} {text} {counts[s]}" for s, (icon, text) in labels.items() if counts[s]]
    ))

    winner_kr = {"blue": "블루 승", "red": "레드 승"}
    for gid, data, plan, status in rows:
        icon, text = labels[status]
        with st.container(border=True):
            st.markdown(
                f"{icon} **{data.get('date', '-')}** · {int(data.get('gameDuration') or 0) // 60}분 · "
                f"{winner_kr.get(data.get('winner'), '승패 ?')} — {text}"
            )
            if status == "done":
                st.caption(f"게임 ID {gid} · 이미 등록된 경기라 건너뜁니다.")
            elif status == "loaded":
                st.caption(f"게임 ID {gid} · 아래 입력 폼에서 확인한 뒤 '전적 등록'을 눌러주세요.")
            else:
                st.caption(f"게임 ID {gid}")
                _render_lcu_plan_detail(plan, players, champ_list)

    ready = [r[2] for r in rows if r[3] == "ready"]
    c_bulk, c_clear = st.columns([3, 1])
    clicked = ready and c_bulk.button(
        f"⚡ 바로 등록 가능한 {len(ready)}경기 한 번에 등록", type="primary",
        use_container_width=True, key="lcu_bulk",
    )
    c_clear.button("🧹 올린 파일 비우기", on_click=_clear_lcu_uploads,
                   use_container_width=True, key="lcu_clear")
    if ready:
        st.caption("포지션은 추정값이에요. 틀린 경기는 '✏️ 입력 폼으로 불러오기'로 고쳐서 등록하거나, "
                   "등록 후 '📋 경기 기록' 탭에서 수정할 수 있어요.")
    if clicked:
        _bulk_register_lcu(ready, champ_list)


def render_lcu_import(players: list, champ_list: list) -> None:
    """관리자 전적 입력 상단: 롤 클라이언트 경기 파일 업로드 → 미리보기 → 폼 자동 채우기"""
    ss = st.session_state
    with st.expander("🎮 롤 클라이언트 경기 파일로 자동 입력", expanded=True):
        st.markdown(
            "1. **처음 한 번:** 아래 두 파일을 받아 같은 폴더에 둡니다. (PC에 Python 3 필요)\n"
            "2. 내전이 끝나면 **롤 클라이언트에 로그인된 상태**에서 `export_custom_game.bat`을 더블클릭 → "
            "경기 번호 입력 (여러 경기는 `1-4`, `1,3,5`처럼) → 다운로드 폴더에 `custom_game_<번호>.json` 파일들이 생깁니다.\n"
            "3. 그 파일들을 아래에 **한꺼번에** 올리고 내용을 확인한 뒤 **⚡ 한 번에 등록** "
            "(포지션을 고쳐야 하는 경기는 **✏️ 입력 폼으로 불러오기**)"
        )
        st.caption("※ 예전에 받은 lcu_export.py는 한 번에 한 경기만 저장돼요. 여러 경기를 저장하려면 아래에서 다시 받아주세요.")
        d1, d2, _ = st.columns([1.3, 1.6, 3])
        script_path = TOOLS_DIR / "lcu_export.py"
        bat_path = TOOLS_DIR / "export_custom_game.bat"
        if script_path.exists():
            d1.download_button(
                "⬇️ lcu_export.py", script_path.read_bytes(),
                file_name="lcu_export.py", mime="text/x-python", use_container_width=True,
            )
        if bat_path.exists():
            bat = bat_path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
            d2.download_button(
                "⬇️ export_custom_game.bat", bat.encode("utf-8"),
                file_name="export_custom_game.bat", mime="application/octet-stream",
                use_container_width=True,
            )

        files = st.file_uploader(
            "경기 파일 (custom_game_*.json) — 여러 개를 한 번에 올릴 수 있어요", type=["json"],
            accept_multiple_files=True, key=f"lcu_file_{ss.get('lcu_uploader_gen', 0)}",
        )
        for kind, msg in ss.pop("lcu_bulk_flash", []):
            {"ok": st.success, "warn": st.warning}.get(kind, st.error)(msg)
        if files:
            _render_lcu_games(files, players, champ_list)

    meta = ss.get("lcu_import_meta")
    if meta:
        c_info, c_cancel = st.columns([5, 1])
        c_info.info(
            f"🎮 롤 클라이언트 경기를 불러왔습니다: **{meta['date']}** · {meta['duration_min']}분 · "
            f"게임 ID {meta['game_id']}  \n"
            "포지션은 추정값입니다. 아래 내용을 확인한 뒤 **전적 등록**을 눌러주세요."
        )
        c_cancel.button("불러오기 취소", on_click=_reset_admin_form, use_container_width=True,
                        key="lcu_cancel")


# ─── UI 헬퍼 ─────────────────────────────────────────────────────

_TIER_BADGE_COLORS = {
    "IRON":        ("#6B7280", "#F3F4F6"),
    "BRONZE":      ("#92400E", "#FEF3C7"),
    "SILVER":      ("#475569", "#F1F5F9"),
    "GOLD":        ("#854D0E", "#FEF9C3"),
    "PLATINUM":    ("#0F766E", "#CCFBF1"),
    "EMERALD":     ("#166534", "#DCFCE7"),
    "DIAMOND":     ("#1D4ED8", "#DBEAFE"),
    "MASTER":      ("#7C3AED", "#EDE9FE"),
    "GRANDMASTER": ("#B91C1C", "#FEE2E2"),
    "CHALLENGER":  ("#92400E", "#FEF3C7"),
    "UNRANKED":    ("#64748B", "#F8FAFC"),
}


def tier_badge_html(tier: str, rank: str = "", lp: int = 0, font_size: str = "0.75rem") -> str:
    """티어를 색상 배지 HTML로 반환"""
    text_color, bg_color = _TIER_BADGE_COLORS.get(tier.upper(), ("#64748B", "#F8FAFC"))
    label = tier_label(tier, rank, lp)
    emoji = tier_emoji(tier)
    return (
        f"<span style='background:{bg_color};color:{text_color};"
        f"border:1px solid {text_color}33;border-radius:4px;"
        f"padding:2px 7px;font-size:{font_size};font-weight:600;"
        f"white-space:nowrap;display:inline-block;'>{emoji} {label}</span>"
    )


def with_pure_mmr(players: list) -> list:
    """솔랭 MMR만으로 팀 구성할 때 사용하는 복사본 반환 (내전 보정치 제외)"""
    result = []
    for p in players:
        copy = dict(p)
        copy["mmr"] = p.get("solo_mmr", calculate_mmr(
            p.get("solo_tier", "UNRANKED"),
            p.get("solo_rank", ""),
            p.get("solo_lp", 0),
            0, 0,
        ))
        result.append(copy)
    return result


def with_inhouse_only_mmr(players: list) -> list:
    """내전 성적만으로 팀 구성할 때 사용하는 복사본 반환 (솔랭 무시)
    기준 MMR 1500에서 ELO 누적 inhouse_delta를 더해 사용.
    """
    result = []
    for p in players:
        copy = dict(p)
        copy["mmr"] = max(0, 1500 + p.get("inhouse_delta", 0))
        result.append(copy)
    return result


def show_player_detail(player: dict, key_suffix: str = "", show_summary: bool = True):
    """플레이어 상세 정보 렌더링 (포지션별 / 챔피언별 탭)
    key_suffix: 같은 플레이어 상세를 한 화면에 여러 번 그릴 때 위젯 키 충돌 방지용
    show_summary: 맨 위 요약 한 줄(티어·MMR·승률) 표시 여부
    """
    import pandas as pd

    stats = player.get("inhouse_stats", {})
    win = stats.get("win", 0)
    loss = stats.get("loss", 0)
    total = win + loss
    wr = f"{win / total * 100:.1f}%" if total > 0 else "-"
    most = get_most_played_position(player)
    solo_mmr = player.get("solo_mmr", player.get("mmr", 0))
    final_mmr = player.get("mmr", solo_mmr)
    adj = final_mmr - solo_mmr
    adj_str = f" ({'+' if adj >= 0 else ''}{adj:,})" if adj != 0 else ""
    badge = tier_badge_html(player["solo_tier"], player.get("solo_rank", ""), player.get("solo_lp", 0))

    # 요약 한 줄
    if show_summary:
        st.markdown(
            f"{badge}&ensp;"
            f"솔랭 MMR **{solo_mmr:,}**&ensp;|&ensp;"
            f"내전 MMR **{final_mmr:,}**{adj_str}&ensp;|&ensp;"
            f"승률 **{wr}** ({win}승 {loss}패 {total}판)&ensp;|&ensp;"
            f"모스트 **{POSITION_KR.get(most, most)}**",
            unsafe_allow_html=True,
        )

    if total == 0:
        return

    # ── 포지션별 / 챔피언별 탭 ────────────────────────────────────
    puuid = player["puuid"]
    view = st.radio(
        "통계 보기",
        ["포지션별 승률", "챔피언별 승률", "세부 지표"],
        horizontal=True,
        key=f"detail_view_{puuid}{key_suffix}",
        label_visibility="collapsed",
    )

    if view == "포지션별 승률":
        pos_champs = stats.get("position_champions", {})
        rows = []
        for pos in POSITIONS:
            played = stats.get("positions", {}).get(pos, 0)
            wins = stats.get("position_wins", {}).get(pos, 0)
            champ_counts = pos_champs.get(pos, {})
            most_champ = max(champ_counts, key=champ_counts.get) if champ_counts else "-"
            rows.append({
                "포지션": POSITION_KR[pos],
                "판수": played,
                "승": wins,
                "패": played - wins,
                "승률": f"{wins / played * 100:.1f}%" if played > 0 else "-",
                "모스트 챔피언": most_champ,
            })
        st.dataframe(
            pd.DataFrame(rows),
            use_container_width=True,
            hide_index=True,
            height=210,
        )

    elif view == "챔피언별 승률":
        matches = get_matches_cached()
        url_map = get_champion_url_map()

        # matches에서 이 플레이어의 챔피언별 승/패 집계
        champ_stats: dict[str, dict] = {}
        for m in matches:
            winner = m["winner"]
            for side in ["blue", "red"]:
                for pi in m.get(f"{side}_team", []):
                    if pi.get("puuid") != puuid:
                        continue
                    champ = pi.get("champion", "")
                    if not champ:
                        continue
                    if champ not in champ_stats:
                        champ_stats[champ] = {"win": 0, "loss": 0}
                    if side == winner:
                        champ_stats[champ]["win"] += 1
                    else:
                        champ_stats[champ]["loss"] += 1

        if not champ_stats:
            st.caption("챔피언 기록이 없습니다. (전적 입력 시 챔피언을 선택해야 집계됩니다)")
            return

        # 판수 내림차순 정렬
        sorted_champs = sorted(
            champ_stats.items(),
            key=lambda x: -(x[1]["win"] + x[1]["loss"]),
        )

        # 전체 카드를 하나의 스크롤 박스로 렌더링 (4~5줄 고정 높이)
        cards_html = ""
        for champ, s in sorted_champs:
            w, l = s["win"], s["loss"]
            t = w + l
            wr_val = w / t * 100
            wr_color = "#10B981" if wr_val >= 60 else "#EF4444" if wr_val < 40 else "#64748B"
            img_url = url_map.get(champ, "")
            img_html = (
                f"<div style='width:32px;height:32px;min-width:32px;border-radius:50%;"
                f"border:2px solid #E2E8F0;background:url({img_url}) center/cover no-repeat;"
                f"flex-shrink:0;display:inline-block;'></div>"
                if img_url else
                f"<div style='width:32px;height:32px;min-width:32px;border-radius:50%;"
                f"background:#F1F5F9;border:2px solid #E2E8F0;"
                f"display:flex;align-items:center;justify-content:center;"
                f"font-size:0.7rem;color:#94A3B8;flex-shrink:0;'>?</div>"
            )
            cards_html += (
                f"<div style='display:flex;align-items:center;gap:9px;"
                f"padding:0.32rem 0.5rem;border-bottom:1px solid #F1F5F9;'>"
                f"{img_html}"
                f"<div style='flex:1;font-weight:700;font-size:0.85rem;color:#1E293B;'>{champ}</div>"
                f"<div style='text-align:right;'>"
                f"<span style='font-size:0.78rem;color:#475569;'>{t}판 &nbsp;{w}승 {l}패</span><br>"
                f"<span style='font-size:0.85rem;font-weight:700;color:{wr_color};'>{wr_val:.1f}%</span>"
                f"</div>"
                f"</div>"
            )

        st.markdown(
            f"<div style='height:230px;overflow-y:auto;"
            f"border:1px solid #E2E8F0;border-radius:6px;"
            f"background:#FFFFFF;'>"
            f"{cards_html}"
            f"</div>",
            unsafe_allow_html=True,
        )

    else:  # 세부 지표
        render_player_ext_stats(player)


def render_player_ext_stats(player: dict) -> None:
    """롤 클라이언트 파일로 등록한 경기의 세부 지표(CS·골드·시야·멀티킬·팀 오브젝트) 평균"""
    puuid = player["puuid"]
    rows = []  # (선수 stats, 경기 분, 소속 팀 오브젝트)
    for m in get_matches_cached():
        for side in ("blue", "red"):
            for pi in m.get(f"{side}_team", []):
                if pi.get("puuid") == puuid and "cs" in pi.get("stats", {}):
                    rows.append((pi["stats"], m.get("duration", 0) / 60,
                                 m.get("objectives", {}).get(side, {})))
    if not rows:
        st.caption(
            "세부 지표가 없습니다. 관리자 페이지에서 '롤 클라이언트 경기 파일'로 등록한 경기부터 "
            "CS·골드·시야 등이 집계됩니다."
        )
        return

    n = len(rows)

    def avg(key: str) -> float:
        return sum(r[0].get(key, 0) for r in rows) / n

    def per_min(key: str) -> float | None:
        timed = [r for r in rows if r[1] > 0]
        total_min = sum(r[1] for r in timed)
        return sum(r[0].get(key, 0) for r in timed) / total_min if total_min else None

    def total(key: str) -> int:
        return sum(int(r[0].get(key, 0)) for r in rows)

    def pm_text(key: str, fmt: str) -> str:
        v = per_min(key)
        return f"분당 {v:{fmt}}" if v is not None else ""

    obj_rows = [r[2] for r in rows if r[2]]

    def obj_avg(key: str) -> str:
        return f"{sum(o.get(key, 0) for o in obj_rows) / len(obj_rows):.1f}" if obj_rows else "-"

    fb = sum(1 for r in rows if r[0].get("first_blood"))
    cards = [
        ("CS", f"{avg('cs'):.0f}", pm_text("cs", ".1f")),
        ("골드", f"{avg('gold'):,.0f}", pm_text("gold", ",.0f")),
        ("챔피언 딜량", f"{avg('damage'):,.0f}", pm_text("damage", ",.0f")),
        ("받은 피해", f"{avg('damage_taken'):,.0f}", pm_text("damage_taken", ",.0f")),
        ("시야 점수", f"{avg('vision_score'):.1f}", pm_text("vision_score", ".2f")),
        ("와드 설치 / 제거", f"{avg('wards_placed'):.1f} / {avg('wards_killed'):.1f}",
         f"제어 와드 {avg('control_wards'):.1f}개 구매"),
        ("멀티킬 (누적)",
         f"{total('double_kills')} · {total('triple_kills')} · {total('quadra_kills')} · {total('penta_kills')}",
         "더블 · 트리플 · 쿼드라 · 펜타"),
        ("퍼스트 블러드", f"{fb}회", f"{fb / n * 100:.0f}% 경기"),
        ("소속 팀 오브젝트 (평균)",
         f"🐉 {obj_avg('dragons')} · 👑 {obj_avg('barons')} · 🗼 {obj_avg('towers')}",
         f"공허 유충 {obj_avg('voidgrubs')} · 억제기 {obj_avg('inhibitors')}"),
    ]
    st.markdown(stat_cards_html(cards), unsafe_allow_html=True)
    st.caption(f"※ 롤 클라이언트 경기 파일로 등록한 {n}경기 기준 평균입니다.")


def stat_cards_html(cards: list) -> str:
    """요약 카드 격자 HTML. cards: [(제목, 값, 보조 설명[, 값 색상])]"""
    card_html = "".join(
        f"<div style='border:1px solid #E2E8F0;border-radius:8px;background:#FFFFFF;padding:0.5rem 0.7rem;'>"
        f"<div style='font-size:0.7rem;color:#64748B;'>{c[0]}</div>"
        f"<div style='font-size:1.05rem;font-weight:700;color:{c[3] if len(c) > 3 else '#1E293B'};"
        f"white-space:nowrap;'>{c[1]}</div>"
        f"<div style='font-size:0.7rem;color:#94A3B8;min-height:1em;'>{c[2]}</div></div>"
        for c in cards
    )
    return (f"<div style='display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:0.5rem;'>"
            f"{card_html}</div>")


@st.dialog("플레이어 상세 정보", width="large")
def show_player_detail_dialog(player: dict):
    """플레이어 상세 정보를 팝업(모달)으로 표시"""
    st.markdown(
        f"<div style='font-size:1.15rem;font-weight:700;color:#1E293B;margin-bottom:0.4rem;'>"
        f"{player['name']}<span style='color:#94A3B8;font-weight:500;'>#{player.get('tag', '')}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )
    show_player_detail(player, key_suffix="_dlg")


def _most_played_champ_for(player: dict, pos: str = "") -> str:
    """플레이어의 (포지션별) 모스트 챔피언 한국어 이름 반환. 없으면 빈 문자열."""
    pos_champs = player.get("inhouse_stats", {}).get("position_champions", {})
    if pos and pos_champs.get(pos):
        return max(pos_champs[pos], key=pos_champs[pos].get)
    # 포지션 미지정 시 전체 합산
    combined: dict[str, int] = {}
    for champ_dict in pos_champs.values():
        for champ, cnt in champ_dict.items():
            combined[champ] = combined.get(champ, 0) + cnt
    return max(combined, key=combined.get) if combined else ""


def show_team_result(result: dict, with_positions: bool):
    """팀 구성 결과를 블루/레드 2열로 카드 렌더링 (챔피언 초상화 포함)"""
    url_map = get_champion_url_map()
    col_b, col_r = st.columns(2)
    team_styles = [
        (col_b, "blue",  "🔵 블루팀", "#3B82F6", "#EFF6FF"),
        (col_r, "red",   "🔴 레드팀", "#EF4444", "#FFF5F5"),
    ]
    for col, side, label, border, bg in team_styles:
        with col:
            total_mmr = result[f"{side}_mmr"]
            st.markdown(
                f"<div style='background:{bg};border:2px solid {border};"
                f"border-radius:10px;padding:0.75rem 1rem 0.6rem;"
                f"margin-bottom:0.5rem;'>"
                f"<div style='font-size:1rem;font-weight:700;color:#1E293B;'>{label}</div>"
                f"<div style='font-size:0.75rem;color:#64748B;margin-top:2px;'>"
                f"총 MMR <b>{total_mmr:,}</b></div>"
                f"</div>",
                unsafe_allow_html=True,
            )
            for p in result[side]:
                badge = tier_badge_html(p["solo_tier"], p.get("solo_rank", ""), p.get("solo_lp", 0))

                pos = ""
                pos_html = ""
                if with_positions:
                    pos = result.get(f"{side}_positions", {}).get(p["name"], "")
                    if pos:
                        pos_html = (
                            f"<span style='background:#F1F5F9;color:#475569;"
                            f"border-radius:4px;padding:1px 6px;font-size:0.7rem;"
                            f"font-weight:600;margin-left:5px;'>"
                            f"{POSITION_KR.get(pos, pos)}</span>"
                        )

                # 챔피언 초상화
                champ = _most_played_champ_for(p, pos)
                champ_url = url_map.get(champ, "") if champ else ""
                if champ_url:
                    champ_img_html = (
                        f"<div style='width:44px;height:44px;min-width:44px;border-radius:50%;"
                        f"border:2px solid #E2E8F0;background:url({champ_url}) center/cover no-repeat;"
                        f"flex-shrink:0;' title='{champ}'></div>"
                    )
                    champ_name_html = (
                        f"<div style='font-size:0.68rem;color:#94A3B8;"
                        f"text-align:center;margin-top:2px;white-space:nowrap;"
                        f"overflow:hidden;text-overflow:ellipsis;max-width:48px;'>"
                        f"{champ}</div>"
                    )
                    left_section = (
                        f"<div style='display:flex;flex-direction:column;"
                        f"align-items:center;margin-right:10px;flex-shrink:0;'>"
                        f"{champ_img_html}{champ_name_html}</div>"
                    )
                else:
                    left_section = (
                        f"<div style='width:44px;height:44px;border-radius:50%;"
                        f"background:#F1F5F9;border:2px solid #E2E8F0;"
                        f"display:flex;align-items:center;justify-content:center;"
                        f"margin-right:10px;flex-shrink:0;font-size:1.1rem;'>?</div>"
                    )

                st.markdown(
                    f"<div style='background:#FFFFFF;border:1px solid #E2E8F0;"
                    f"border-radius:8px;padding:0.55rem 0.85rem;"
                    f"margin-bottom:0.35rem;display:flex;"
                    f"align-items:center;'>"
                    f"{left_section}"
                    f"<div style='flex:1;min-width:0;'>"
                    f"<div style='font-weight:700;font-size:0.9rem;color:#1E293B;'>"
                    f"{p['name']}{pos_html}</div>"
                    f"<div style='margin-top:4px;'>{badge}</div>"
                    f"</div>"
                    f"<div style='text-align:right;flex-shrink:0;margin-left:8px;'>"
                    f"<div style='font-size:0.68rem;color:#94A3B8;'>MMR</div>"
                    f"<div style='font-size:0.95rem;font-weight:700;color:#334155;'>"
                    f"{p['mmr']:,}</div>"
                    f"</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

    diff = result["diff"]
    diff_color = "#10B981" if diff <= 100 else "#F59E0B" if diff <= 250 else "#EF4444"
    st.markdown(
        f"<div style='text-align:center;padding:0.55rem 1rem;"
        f"background:#F8FAFC;border:1px solid #E2E8F0;"
        f"border-radius:8px;margin-top:0.4rem;'>"
        f"<span style='color:{diff_color};font-weight:700;font-size:0.9rem;'>"
        f"MMR 차이: {diff:,}점</span>"
        f"</div>",
        unsafe_allow_html=True,
    )


def ai_summary_html(match: dict, names: dict) -> str:
    """경기 기록에 저장된 AI 경기 요약 → 카드 HTML (요약이 없으면 빈 문자열).
    요약에는 닉네임 대신 {B1}·{R1} 표기가 저장돼 있어서, 보여줄 때 현재 닉네임으로 바꾼다."""
    summary = match.get("ai_summary") or {}
    if not summary.get("text"):
        return ""
    token_names = match_token_names(match, names)
    title, body = split_summary(summary["text"])

    def fmt(text: str) -> str:
        return restore_names(html_escape(text).replace("~", "&#126;"), token_names,
                             wrap=lambda n: f"<b>{html_escape(n)}</b>")

    title_html = (f"<div style='font-weight:800;color:#3B0764;font-size:0.95rem;margin:0.15rem 0 0.2rem;'>"
                  f"{fmt(title)}</div>" if title else "")
    return (
        f"<div style='border:1px solid #DDD6FE;background:linear-gradient(135deg,#FAF5FF,#FDF2F8);"
        f"border-radius:10px;padding:0.6rem 0.85rem;margin-bottom:0.6rem;'>"
        f"<div style='font-size:0.7rem;color:#7C3AED;font-weight:700;'>🤖 AI 경기 요약</div>"
        f"{title_html}"
        f"<div style='font-size:0.85rem;color:#334155;line-height:1.6;'>{fmt(body)}</div>"
        f"</div>"
    )


AI_BATCH_DELAY_SEC = 4  # 일괄 요약 때 경기 사이 쉬는 시간 (Gemini 무료 등급의 분당 요청 한도 대비)


def auto_summarize_new_match(match_id: str) -> None:
    """(관리자) 경기 등록 직후 AI 경기 요약을 만들어 저장하고 화면에 보여줌. 실패해도 등록에는 영향 없음."""
    if not match_id or not ai_status()[0]:
        return
    match = next((m for m in load_matches() if m.get("id") == match_id), None)
    if not match or not can_summarize(match):
        return
    with st.spinner("🤖 Gemini가 경기 요약을 쓰는 중..."):
        ok, why = generate_and_save_summary(match)
    if ok:
        st.cache_data.clear()
        st.markdown(ai_summary_html(match, build_name_by_puuid([match], get_players_cached())),
                    unsafe_allow_html=True)
    else:
        st.warning(f"AI 경기 요약은 만들지 못했어요. {why} (관리자 › 경기 기록에서 다시 만들 수 있어요)")


def show_ai_flash(where: str) -> None:
    """버튼을 누른 뒤 화면을 다시 그려도 결과 메시지가 그 자리에 보이도록 (한 번만 표시)"""
    flash = st.session_state.get("ai_flash")
    if flash and flash.get("where") == where:
        st.session_state.pop("ai_flash")
        (st.success if flash["kind"] == "success" else st.warning)(flash["msg"])


def show_match_scoreboard(match: dict, highlight_puuid: str = "", names: dict | None = None) -> None:
    """한 경기 스코어보드를 OP.GG 스타일로 렌더링
    names: {PUUID: 현재 닉네임} (AI 경기 요약 표시용, 여러 경기를 그릴 때 한 번만 만들어 넘김)"""
    if names is None:
        names = build_name_by_puuid(get_matches_cached(), get_players_cached())
    summary_html = ai_summary_html(match, names)
    if summary_html:
        st.markdown(summary_html, unsafe_allow_html=True)
    url_map = get_champion_url_map()
    winner  = match.get("winner", "blue")

    # 전체 딜량 최대값 (딜량 바 계산용)
    all_dmg = [
        pi.get("stats", {}).get("damage", 0)
        for side in ["blue", "red"]
        for pi in match.get(f"{side}_team", [])
        if pi.get("stats", {}).get("damage", 0) > 0
    ]
    max_dmg = max(all_dmg) if all_dmg else 0

    # 롤 클라이언트 파일로 등록한 경기만 CS·골드·시야 등 세부 지표가 있음
    has_ext = any(
        "cs" in pi.get("stats", {})
        for side in ["blue", "red"] for pi in match.get(f"{side}_team", [])
    )
    minutes = match.get("duration", 0) / 60
    objectives = match.get("objectives", {})
    th_c = ("padding:0.28rem 0.5rem;font-size:0.73rem;font-weight:600;color:#64748B;"
            "background:#F8FAFC;white-space:nowrap;")

    def _ext_cells(s: dict) -> str:
        if not has_ext:
            return ""
        if "cs" not in s:
            return "<td></td>" * 3
        cs = s.get("cs", 0)
        cs_pm = (f"<div style='font-size:0.68rem;color:#94A3B8;'>{cs / minutes:.1f}/분</div>"
                 if minutes > 0 else "")
        gold = s.get("gold", 0)
        wards = (f"설치 {s.get('wards_placed', 0)} · 제거 {s.get('wards_killed', 0)}"
                 f" · 제어 {s.get('control_wards', 0)}")
        return (
            f"<td style='padding:0.35rem 0.5rem;text-align:right;white-space:nowrap;'>"
            f"<b style='color:#1E293B;font-size:0.82rem;'>{cs}</b>{cs_pm}</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:right;white-space:nowrap;"
            f"font-size:0.82rem;color:#B45309;font-weight:700;'>{gold / 1000:.1f}k</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:right;white-space:nowrap;' title='{wards}'>"
            f"<b style='color:#1E293B;font-size:0.82rem;'>{s.get('vision_score', 0)}</b>"
            f"<div style='font-size:0.66rem;color:#94A3B8;'>{wards}</div></td>"
        )

    def _highlight_badges(s: dict) -> str:
        badge = ("display:inline-block;border-radius:4px;padding:0 5px;margin-left:4px;"
                 "font-size:0.66rem;font-weight:700;vertical-align:middle;")
        out = ""
        for key, label, color, bg in (("penta_kills", "펜타킬", "#B91C1C", "#FEE2E2"),
                                      ("quadra_kills", "쿼드라킬", "#C2410C", "#FFEDD5"),
                                      ("triple_kills", "트리플킬", "#A16207", "#FEF9C3")):
            if s.get(key, 0) > 0:
                cnt = s[key]
                out += f"<span style='{badge}color:{color};background:{bg};'>{label}{' x' + str(cnt) if cnt > 1 else ''}</span>"
                break
        if s.get("first_blood"):
            out += f"<span style='{badge}color:#BE123C;background:#FFE4E6;'>🩸 퍼블</span>"
        if s.get("level"):
            out += f"<span style='margin-left:4px;font-size:0.68rem;color:#94A3B8;'>Lv.{s['level']}</span>"
        return out

    def _player_row(pi: dict, side: str) -> str:
        puuid = pi.get("puuid", "")
        name  = pi.get("name", "")
        tag   = pi.get("tag", "")
        pos   = pi.get("position", "")
        champ = pi.get("champion", "")
        s     = pi.get("stats", {})
        k, d, a = s.get("kills"), s.get("deaths"), s.get("assists")
        dmg   = s.get("damage")
        tc    = "#3B82F6" if side == "blue" else "#EF4444"
        is_hl = puuid == highlight_puuid
        row_bg = "#EFF6FF" if (is_hl and side == "blue") else "#FFF5F5" if (is_hl and side == "red") else "transparent"

        img_url = url_map.get(champ, "")
        champ_html = (
            f"<div style='width:32px;height:32px;min-width:32px;border-radius:50%;"
            f"border:2px solid #E2E8F0;background:url({img_url}) center/cover no-repeat;"
            f"display:inline-block;vertical-align:middle;' title='{champ}'></div>"
            if img_url else
            f"<span style='display:inline-flex;width:32px;height:32px;min-width:32px;border-radius:50%;"
            f"background:#F1F5F9;border:2px solid #E2E8F0;align-items:center;"
            f"justify-content:center;font-size:0.65rem;color:#94A3B8;'>?</span>"
        )

        if k is not None and d is not None and a is not None:
            kda_str = (
                f"<b style='color:#1E293B;'>{k}</b>"
                f"<span style='color:#94A3B8;'> / </span>"
                f"<b style='color:#EF4444;'>{d}</b>"
                f"<span style='color:#94A3B8;'> / </span>"
                f"<b style='color:#1E293B;'>{a}</b>"
            )
            ratio = (k + a) / max(d, 1)
            r_color = "#10B981" if ratio >= 4 else "#F59E0B" if ratio >= 2 else "#64748B"
            kda_ratio = f"<b style='color:{r_color};'>{ratio:.2f}</b>"
        else:
            kda_str = kda_ratio = "<span style='color:#CBD5E1;'>-</span>"

        if dmg and dmg > 0:
            bar_w = int(dmg / max_dmg * 100) if max_dmg > 0 else 0
            dmg_html = (
                f"<div style='text-align:right;min-width:70px;'>"
                f"<div style='font-weight:700;color:#1E293B;font-size:0.82rem;'>{dmg:,}</div>"
                f"<div style='height:4px;background:#F1F5F9;border-radius:2px;margin-top:2px;'>"
                f"<div style='width:{bar_w}%;height:100%;background:{tc};border-radius:2px;'></div>"
                f"</div></div>"
            )
        else:
            dmg_html = "<span style='color:#CBD5E1;'>-</span>"

        md = pi.get("mmr_delta")
        if md is None:
            mmr_html = "<span style='color:#CBD5E1;'>-</span>"
        else:
            m_color = "#16A34A" if md > 0 else "#DC2626" if md < 0 else "#64748B"
            md_txt = f"{md:+d}" if md else "0"
            mmr_html = f"<b style='color:{m_color};'>{md_txt}</b>"

        name_w = "font-weight:800;" if is_hl else "font-weight:600;"
        pos_kr = POSITION_KR.get(pos, pos)
        return (
            f"<tr style='background:{row_bg};border-bottom:1px solid #F1F5F9;'>"
            f"<td style='padding:0.35rem 0.5rem;width:36px;'>{champ_html}</td>"
            f"<td style='padding:0.35rem 0.5rem;{name_w}color:#1E293B;white-space:nowrap;'>"
            f"{name}<span style='color:#94A3B8;font-size:0.75rem;font-weight:400;'>#{tag}</span>"
            f"{_highlight_badges(s)}</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:center;color:#64748B;white-space:nowrap;'>{pos_kr}</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:center;white-space:nowrap;'>{mmr_html}</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:center;white-space:nowrap;'>{kda_str}</td>"
            f"<td style='padding:0.35rem 0.5rem;text-align:center;'>{kda_ratio}</td>"
            f"<td style='padding:0.35rem 0.8rem;text-align:right;'>{dmg_html}</td>"
            f"{_ext_cells(s)}"
            f"</tr>"
        )

    def _team_block(side: str) -> str:
        is_win   = side == winner
        tc       = "#3B82F6" if side == "blue" else "#EF4444"
        bg       = "#EFF6FF" if side == "blue" else "#FFF5F5"
        label    = "🔵 블루팀" if side == "blue" else "🔴 레드팀"
        wl_color = "#10B981" if is_win else "#EF4444"
        wl_label = "WIN" if is_win else "LOSE"
        th = (
            "style='padding:0.28rem 0.5rem;text-align:left;font-size:0.73rem;"
            "font-weight:600;color:#64748B;background:#F8FAFC;'"
        )
        rows = "".join(_player_row(pi, side) for pi in match.get(f"{side}_team", []))
        return (
            f"<div style='margin-bottom:0.6rem;border:1px solid #E2E8F0;border-radius:8px;overflow:hidden;'>"
            f"<div style='padding:0.4rem 0.7rem;background:{bg};border-left:4px solid {tc};"
            f"display:flex;align-items:center;gap:0.5rem;flex-wrap:wrap;row-gap:0.3rem;'>"
            f"<span style='font-weight:700;color:#1E293B;'>{label}</span>"
            f"<span style='font-weight:800;color:{wl_color};font-size:0.82rem;'>{wl_label}</span>"
            f"<span style='margin-left:auto;'>{objectives_html(objectives.get(side, {}))}</span>"
            f"</div>"
            f"<div style='overflow-x:auto;'>"
            f"<table style='width:100%;border-collapse:collapse;min-width:{790 if has_ext else 530}px;'>"
            f"<thead><tr>"
            f"<th {th}></th>"
            f"<th {th}>플레이어</th>"
            f"<th style='padding:0.28rem 0.5rem;text-align:center;font-size:0.73rem;font-weight:600;color:#64748B;background:#F8FAFC;'>포지션</th>"
            f"<th style='{th_c}text-align:center;' title='이 경기로 오르거나 내린 내전 MMR 점수'>MMR 변동</th>"
            f"<th style='padding:0.28rem 0.5rem;text-align:center;font-size:0.73rem;font-weight:600;color:#64748B;background:#F8FAFC;'>K / D / A</th>"
            f"<th style='padding:0.28rem 0.5rem;text-align:center;font-size:0.73rem;font-weight:600;color:#64748B;background:#F8FAFC;'>KDA</th>"
            f"<th style='padding:0.28rem 0.8rem;text-align:right;font-size:0.73rem;font-weight:600;color:#64748B;background:#F8FAFC;'>딜량</th>"
            + (f"<th style='{th_c}text-align:right;'>CS</th>"
               f"<th style='{th_c}text-align:right;'>골드</th>"
               f"<th style='{th_c}text-align:right;'>시야</th>" if has_ext else "")
            + f"</tr></thead>"
            f"<tbody>{rows}</tbody>"
            f"</table></div></div>"
        )

    bans = match.get("bans", {})
    b_bans = [b for b in bans.get("blue", []) if b]
    r_bans = [b for b in bans.get("red", []) if b]
    ban_html = ""
    if b_bans or r_bans:
        ban_html = (
            f"<div style='font-size:0.75rem;color:#64748B;margin-top:0.3rem;padding:0.3rem 0.6rem;"
            f"background:#F8FAFC;border-radius:4px;border:1px solid #F1F5F9;'>"
            f"🚫 밴 — 블루: {', '.join(b_bans) or '없음'}&nbsp;&nbsp;|&nbsp;&nbsp;"
            f"레드: {', '.join(r_bans) or '없음'}</div>"
        )

    dur_html = ""
    if match.get("duration"):
        d = int(match["duration"])
        dur_html = (f"<div style='font-size:0.75rem;color:#64748B;margin-bottom:0.35rem;'>"
                    f"⏱ 경기 시간 {d // 60}분 {d % 60:02d}초</div>")

    st.markdown(
        f"{dur_html}{_team_block('blue')}{_team_block('red')}{ban_html}",
        unsafe_allow_html=True,
    )
    if not any("mmr_delta" in pi for side in ("blue", "red") for pi in match.get(f"{side}_team", [])):
        st.caption("※ 경기별 MMR 변동을 기록하기 전에 등록된 경기라 MMR 변동이 비어 있어요. "
                   "(관리자 화면의 'ELO 전체 재계산'을 하면 채워져요)")


# ══════════════════════════════════════════════════════════════════
# 나의 통계
# ══════════════════════════════════════════════════════════════════
MY_MIN_DUO_GAMES = 3    # 듀오(같은 팀) 승률 순위에 넣을 최소 판수
MY_MIN_OPP_GAMES = 3    # 상대 전적 순위에 넣을 최소 판수
MY_MIN_LANE_GAMES = 3   # 맞라인 상대 순위에 넣을 최소 판수
MY_MIN_CHAMP_GAMES = 3  # 상대 챔피언 순위에 넣을 최소 판수
# 경기 시간 구간 (제목, 이상(분), 미만(분))
MY_DURATION_BUCKETS = [("25분 미만", 0, 25), ("25~30분", 25, 30), ("30~35분", 30, 35), ("35분 이상", 35, 10**9)]
MMR_LINE_COLOR = "#257de0"
MY_RECENT_GAMES = 10    # 최근 경기 흐름에 보여줄 경기 수
MY_RANK_LIMIT = 5       # 각 순위에 보여줄 인원
_MY_MEDALS = ["🥇", "🥈", "🥉", "4위", "5위"]


def build_name_by_puuid(matches: list, players: list) -> dict[str, str]:
    """PUUID → 표시할 닉네임.
    등록된 플레이어는 현재 닉네임, 삭제된 플레이어는 경기 기록에 남은 가장 최근 닉네임."""
    names: dict[str, str] = {}
    for m in reversed(matches):  # 오래된 경기 → 최신 경기 순 (최신 이름이 남도록)
        for side in ("blue", "red"):
            for pi in m.get(f"{side}_team", []):
                if pi.get("puuid") and pi.get("name"):
                    names[pi["puuid"]] = pi["name"]
    for p in players:  # 등록된 플레이어는 현재 닉네임 우선
        if p.get("puuid"):
            names[p["puuid"]] = p["name"]
    return names


def _match_pid(pi: dict) -> str:
    """경기 참가자 식별키 (PUUID 우선, 없으면 이름)"""
    return pi.get("puuid") or pi.get("name", "")


def compute_my_stats(puuid: str, matches: list) -> dict:
    """한 플레이어 기준 경기 통계. matches는 최신 경기가 앞에 오도록 정렬돼 있어야 한다.
    duo / opp / lane 값은 {상대 식별키: [승, 패]}, vs_champ는 {상대 팀 챔피언: [승, 패]} (승패는 이 플레이어 기준)."""
    games: list[dict] = []
    duo: dict[str, list] = {}
    opp: dict[str, list] = {}
    lane: dict[str, list] = {}
    vs_champ: dict[str, list] = {}
    side_rec = {"blue": [0, 0], "red": [0, 0]}
    pos_cnt: dict[str, int] = {}
    champ_cnt: dict[str, int] = {}

    def add(rec: dict, pid: str, win: bool) -> None:
        rec.setdefault(pid, [0, 0])[0 if win else 1] += 1

    for m in matches:
        me, my_side = None, None
        for side in ("blue", "red"):
            me = next((pi for pi in m.get(f"{side}_team", []) if pi.get("puuid") == puuid), None)
            if me:
                my_side = side
                break
        if not me:
            continue
        win = m.get("winner") == my_side
        enemy_side = "red" if my_side == "blue" else "blue"
        my_pos = me.get("position", "")
        games.append({"match": m, "entry": me, "win": win})
        add(side_rec, my_side, win)
        if my_pos:
            pos_cnt[my_pos] = pos_cnt.get(my_pos, 0) + 1
        if me.get("champion"):
            champ_cnt[me["champion"]] = champ_cnt.get(me["champion"], 0) + 1
        for pi in m.get(f"{my_side}_team", []):
            pid = _match_pid(pi)
            if pid and pid != puuid:
                add(duo, pid, win)
        for pi in m.get(f"{enemy_side}_team", []):
            pid = _match_pid(pi)
            if not pid:
                continue
            add(opp, pid, win)
            if my_pos and pi.get("position") == my_pos:
                add(lane, pid, win)
            if pi.get("champion"):
                add(vs_champ, pi["champion"], win)

    results = [g["win"] for g in games]  # 최신 경기 우선
    cur = 0
    for r in results:
        if r != results[0]:
            break
        cur += 1
    max_win = max_loss = run = 0
    prev = None
    for r in results:
        run = run + 1 if r == prev else 1
        prev = r
        if r:
            max_win = max(max_win, run)
        else:
            max_loss = max(max_loss, run)
    wins = sum(results)
    return {
        "games": games,
        "wins": wins,
        "losses": len(results) - wins,
        "streak": cur,
        "streak_win": results[0] if results else None,
        "max_win_streak": max_win,
        "max_loss_streak": max_loss,
        "side": side_rec,
        "positions": pos_cnt,
        "champions": champ_cnt,
        "duo": duo,
        "opp": opp,
        "lane": lane,
        "vs_champ": vs_champ,
    }


def rank_records(rec: dict, min_games: int, lowest: bool = False,
                 exclude=(), limit: int = MY_RANK_LIMIT) -> list:
    """{식별키: [승, 패]} → [(식별키, 승, 판수, 승률)]
    최소 판수 이상만, 승률 높은 순(lowest면 낮은 순). 승률이 같으면 판수 많은 순."""
    rows = [(pid, w, w + l, w / (w + l)) for pid, (w, l) in rec.items()
            if w + l >= min_games and pid not in exclude]
    rows.sort(key=lambda r: (r[3] if lowest else -r[3], -r[2]))
    return rows[:limit]


def _my_rank_block(title: str, desc: str, rows: list, names: dict, empty_text: str,
                   header: tuple = ("플레이어", "전적", "승률"), medals: bool = True,
                   icons: dict | None = None) -> None:
    """나의 통계 순위 목록 (순위 · 닉네임 · 승패 · 승률)
    desc: 제목 아래 한 줄 설명 (무엇을 기준으로 줄 세웠는지)
    header: 열 제목 (닉네임, 전적, 승률) — 누구 기준 전적인지 드러나게
    icons: {이름: 이미지 URL} (챔피언 순위에서 아이콘 표시용)"""
    st.markdown(f"**{title}**")
    st.caption(desc)
    if not rows:
        st.caption(empty_text)
        return
    head_style = "font-size:0.7rem;color:#94A3B8;white-space:nowrap;"
    icon_gap = "<span style='width:24px;flex-shrink:0;'></span>" if icons is not None else ""
    body = (
        f"<div style='display:flex;align-items:center;padding:0 0 0.2rem;"
        f"border-bottom:1px solid #E2E8F0;gap:6px;'>"
        f"<span style='width:28px;flex-shrink:0;'></span>{icon_gap}"
        f"<span style='flex:1;{head_style}'>{header[0]}</span>"
        f"<span style='{head_style}margin-right:8px;'>{header[1]}</span>"
        f"<span style='{head_style}min-width:48px;text-align:right;'>{header[2]}</span>"
        f"</div>"
    )
    for i, (pid, w, t, wr) in enumerate(rows):
        label = _MY_MEDALS[i] if medals and i < len(_MY_MEDALS) else f"{i + 1}위"
        wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
        icon = ""
        if icons is not None:
            url = icons.get(pid, "")
            icon = (f"<span style='width:24px;height:24px;border-radius:50%;flex-shrink:0;"
                    f"border:1px solid #E2E8F0;"
                    f"{f'background:url({url}) center/cover no-repeat;' if url else 'background:#F1F5F9;'}'></span>")
        body += (
            f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
            f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
            f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{label}</span>{icon}"
            f"<span style='flex:1;min-width:0;font-weight:700;font-size:0.88rem;color:#1E293B;"
            f"white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'>"
            f"{html_escape(names.get(pid, pid))}</span>"
            f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;white-space:nowrap;'>"
            f"{w}승 {t - w}패</span>"
            f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};white-space:nowrap;"
            f"min-width:48px;text-align:right;'>{wr * 100:.1f}%</span>"
            f"</div>"
        )
    st.markdown(f"<div>{body}</div>", unsafe_allow_html=True)


def _my_recent_html(games: list, url_map: dict) -> str:
    """최근 경기 흐름: 챔피언 아이콘 + 승/패 + K/D/A (왼쪽이 가장 최근 경기)"""
    chips = ""
    for g in games:
        e, m = g["entry"], g["match"]
        color = "#16A34A" if g["win"] else "#DC2626"
        champ = e.get("champion", "")
        url = url_map.get(champ, "")
        icon = (f"background:url({url}) center/cover no-repeat;" if url else "background:#F1F5F9;")
        s = e.get("stats", {})
        kda = f"{s.get('kills', 0)}/{s.get('deaths', 0)}/{s.get('assists', 0)}" if s else "-"
        tip = html_escape(
            f"{m.get('date', '')} · {POSITION_KR.get(e.get('position', ''), '')} · {champ} · {kda}",
            quote=True,
        )
        chips += (
            f"<div title='{tip}' style='display:flex;flex-direction:column;align-items:center;"
            f"gap:2px;width:52px;'>"
            f"<div style='width:36px;height:36px;border-radius:50%;border:3px solid {color};{icon}'></div>"
            f"<span style='font-size:0.72rem;font-weight:800;color:{color};'>"
            f"{'승' if g['win'] else '패'}</span>"
            f"<span style='font-size:0.66rem;color:#64748B;white-space:nowrap;'>{kda}</span>"
            f"</div>"
        )
    return f"<div style='display:flex;flex-wrap:wrap;gap:4px 2px;'>{chips}</div>"


def _fmt_minutes(mins: float) -> str:
    return f"{int(mins)}분 {round((mins - int(mins)) * 60):02d}초"


def _render_mmr_history(player: dict, matches: list, players: list) -> None:
    """경기마다 내전 MMR이 어떻게 오르내렸는지 선 그래프 (경기 기록을 경기 시각 순으로 다시 계산)"""
    import altair as alt
    import pandas as pd

    puuid = player["puuid"]
    final, hist = replay_inhouse_elo(matches, {p["puuid"] for p in players if p.get("puuid")})
    games = hist.get(puuid, [])
    if not games:
        st.caption("MMR 변화를 그릴 경기가 없습니다.")
        return
    solo = player.get("solo_mmr", player.get("mmr", 0))
    rows = [{"n": 0, "mmr": solo, "date": "첫 경기 전", "champ": "-", "result": "-", "change": "-"}]
    for i, (m, d, cum) in enumerate(games, start=1):
        side, entry = next((sd, pi) for sd in ("blue", "red")
                           for pi in m.get(f"{sd}_team", []) if pi.get("puuid") == puuid)
        rows.append({
            "n": i, "mmr": max(0, solo + cum), "date": m.get("date", ""),
            "champ": entry.get("champion") or "-",
            "result": "승" if m.get("winner") == side else "패", "change": f"{d:+d}",
        })
    df = pd.DataFrame(rows)
    last_n = len(rows) - 1

    x_scale = alt.Scale(domain=[0, last_n], nice=False)
    x = alt.X("n:Q", title="경기 순서 (왼쪽이 첫 경기)", scale=x_scale,
              axis=alt.Axis(format="d", tickMinStep=1, grid=False))
    y = alt.Y("mmr:Q", title=None, scale=alt.Scale(zero=False, padding=14),
              axis=alt.Axis(format=",d", tickCount=5, gridColor="#e7e7e7", gridWidth=1))
    hover = alt.selection_point(fields=["n"], nearest=True, on="pointerover",
                                empty=False, clear="pointerout")
    tooltip = [
        alt.Tooltip("mmr:Q", title="MMR", format=",d"),
        alt.Tooltip("change:N", title="이번 경기 변동"),
        alt.Tooltip("result:N", title="결과"),
        alt.Tooltip("champ:N", title="챔피언"),
        alt.Tooltip("date:N", title="경기 시각"),
        alt.Tooltip("n:Q", title="경기 순서"),
    ]
    base = alt.Chart(df).encode(x=x, y=y)
    line = base.mark_line(color=MMR_LINE_COLOR, strokeWidth=2, strokeJoin="round", strokeCap="round")
    rule = alt.Chart(df).mark_rule(color="#c2c2c2", strokeWidth=1).encode(
        x=x, opacity=alt.condition(hover, alt.value(1), alt.value(0)))
    dot = base.mark_point(filled=True, size=90, color=MMR_LINE_COLOR, stroke="white", strokeWidth=2).encode(
        opacity=alt.condition(hover, alt.value(1), alt.value(0)))
    end = base.transform_filter(alt.datum.n == last_n)
    end_dot = end.mark_point(filled=True, size=90, color=MMR_LINE_COLOR, stroke="white", strokeWidth=2, opacity=1)
    end_label = end.mark_text(align="right", dx=-6, dy=-14, fontSize=12, fontWeight="bold", color="#334155").encode(
        text=alt.Text("mmr:Q", format=",d"))
    # 마우스가 어느 경기 근처에 있든 그 경기 정보가 뜨도록 경기마다 보이지 않는 세로 칸을 깔아 둠
    hit = alt.Chart(df).transform_calculate(x0="datum.n - 0.5", x1="datum.n + 0.5").mark_rect(
        opacity=0, clip=True).encode(x=alt.X("x0:Q", scale=x_scale), x2="x1:Q", tooltip=tooltip).add_params(hover)
    chart = (
        alt.layer(line, rule, dot, end_dot, end_label, hit)
        .properties(height=260)
        .configure_view(strokeWidth=0)
        .configure_axis(labelColor="#666666", titleColor="#666666", domainColor="#c2c2c2",
                        tickColor="#c2c2c2", labelFontSize=11, titleFontSize=11, titleFontWeight="normal")
    )
    st.altair_chart(chart, use_container_width=True, theme=None)

    peak = max(rows[1:], key=lambda r: r["mmr"])
    low = min(rows[1:], key=lambda r: r["mmr"])
    st.caption(
        f"첫 경기 전 {solo:,} → 최근 {rows[-1]['mmr']:,} · "
        f"최고 {peak['mmr']:,} ({peak['date']}) · 최저 {low['mmr']:,} ({low['date']})"
    )
    diff = player.get("inhouse_delta", 0) - final.get(puuid, 0)
    note = ("※ 현재 솔랭 점수에 경기마다의 내전 MMR 변동을 더해 그렸어요. "
            "경기 기록을 경기 시각 순서대로 다시 계산한 값이에요.")
    if diff:
        note += (f" 지금 내전 MMR({player.get('mmr', 0):,})과 {abs(diff)}점 차이가 나는데, 지난 경기를 나중에 "
                 "등록했거나 MMR 계산 방식이 바뀐 뒤 아직 다시 계산하지 않았기 때문이에요. "
                 "관리자 화면의 'ELO 전체 재계산'을 누르면 같아져요.")
    st.caption(note)
    with st.expander("경기별 MMR 표로 보기"):
        st.dataframe(
            pd.DataFrame([{
                "경기 순서": r["n"], "경기 시각": r["date"], "챔피언": r["champ"],
                "결과": r["result"], "변동": r["change"], "MMR": r["mmr"],
            } for r in reversed(rows[1:])]),
            hide_index=True, use_container_width=True, height=280,
        )


def _render_duration_stats(s: dict) -> None:
    """경기 시간 구간별 승률 (경기 시간이 기록된 경기만)"""
    timed = [(g, g["match"]["duration"] / 60) for g in s["games"] if g["match"].get("duration")]
    if not timed:
        st.caption("경기 시간이 기록된 경기가 아직 없어요. 관리자 페이지에서 '롤 클라이언트 경기 파일'로 "
                   "등록한 경기부터 집계돼요.")
        return
    cards = []
    for label, lo, hi in MY_DURATION_BUCKETS:
        bucket = [g for g, mins in timed if lo <= mins < hi]
        w = sum(1 for g in bucket if g["win"])
        if bucket:
            cards.append((label, f"{w / len(bucket) * 100:.0f}%", f"{w}승 {len(bucket) - w}패",
                          "#16A34A" if w * 2 >= len(bucket) else "#DC2626"))
        else:
            cards.append((label, "-", "경기 없음"))
    st.markdown(stat_cards_html(cards), unsafe_allow_html=True)
    win_m = [mins for g, mins in timed if g["win"]]
    loss_m = [mins for g, mins in timed if not g["win"]]
    avg_txt = " · ".join(
        f"{label} 평균 {_fmt_minutes(sum(v) / len(v))}"
        for label, v in (("이긴 경기", win_m), ("진 경기", loss_m)) if v
    )
    st.caption(f"※ 경기 시간이 기록된 {len(timed)}경기 기준이에요. (롤 클라이언트 경기 파일로 등록한 경기) {avg_txt}")


def _rate_summary(entries: list) -> dict:
    """[(선수 stats, 경기 분)] → 분당 CS·골드·딜량·받은 피해·시야 점수 (롤 클라이언트 파일 경기만)"""
    timed = [(st_, mins) for st_, mins in entries if mins > 0 and "cs" in st_]
    total_min = sum(mins for _, mins in timed)
    keys = ("cs", "gold", "damage", "damage_taken", "vision_score")
    if not total_min:
        return {}
    return {k: sum(st_.get(k, 0) for st_, _ in timed) / total_min for k in keys}


def _kda_summary(stats_list: list) -> tuple | None:
    """[선수 stats] → (평균 K, D, A) (K/D/A가 기록된 경기만)"""
    rows = [x for x in stats_list if {"kills", "deaths", "assists"} <= set(x)]
    if not rows:
        return None
    n = len(rows)
    return tuple(sum(r[k] for r in rows) / n for k in ("kills", "deaths", "assists"))


def build_player_ai_prompt(player: dict, s: dict, matches: list) -> tuple[str, dict]:
    """나의 통계 → Gemini에 보낼 통계 글. 다른 플레이어는 닉네임 대신 {P1} 표기.
    반환: (글, {puuid: "P1"})"""
    tokens: dict[str, str] = {}

    def tok(pid: str) -> str:
        if pid not in tokens:
            tokens[pid] = f"P{len(tokens) + 1}"
        return "{" + tokens[pid] + "}"

    def rec(w: int, t: int) -> str:
        return f"{t}판 {w}승 {t - w}패 (승률 {w / t * 100:.0f}%)" if t else "기록 없음"

    puuid = player["puuid"]
    total = s["wins"] + s["losses"]
    solo = player.get("solo_mmr", player.get("mmr", 0))
    mmr = player.get("mmr", solo)
    recent = s["games"][:MY_RECENT_GAMES]
    r_w = sum(1 for g in recent if g["win"])
    (b_w, b_l), (r_w2, r_l2) = s["side"]["blue"], s["side"]["red"]
    L = [
        "[기본 정보]",
        f"솔로 랭크: {player.get('solo_tier', 'UNRANKED')} {player.get('solo_rank', '')} {player.get('solo_lp', 0)}LP",
        f"내전 전체: {rec(s['wins'], total)}",
        f"내전 MMR {mmr:,} (솔랭 기준 {solo:,}에서 내전 성적으로 {mmr - solo:+,})",
        f"최근 {len(recent)}경기: {r_w}승 {len(recent) - r_w}패, 현재 {s['streak']}{'연승' if s['streak_win'] else '연패'}, "
        f"최다 연승 {s['max_win_streak']}, 최다 연패 {s['max_loss_streak']}",
        f"진영별: 블루팀 {rec(b_w, b_w + b_l)}, 레드팀 {rec(r_w2, r_w2 + r_l2)}",
    ]

    pos_rec: dict[str, list] = {}
    champ_rec: dict[str, list] = {}
    for g in s["games"]:
        e = g["entry"]
        if e.get("position"):
            r = pos_rec.setdefault(e["position"], [0, 0])
            r[0] += g["win"]
            r[1] += 1
        if e.get("champion"):
            r = champ_rec.setdefault(e["champion"], [0, 0, {}])
            r[0] += g["win"]
            r[1] += 1
            r[2][e.get("position", "")] = r[2].get(e.get("position", ""), 0) + 1
    L.append("\n[포지션별 성적] (판수 많은 순)")
    for pos, (w, t) in sorted(pos_rec.items(), key=lambda x: -x[1][1]):
        L.append(f"- {POSITION_KR.get(pos, pos)}: {rec(w, t)}")
    if champ_rec:
        L.append("\n[챔피언별 성적] (판수 많은 순, 최대 8개)")
        for champ, (w, t, poss) in sorted(champ_rec.items(), key=lambda x: -x[1][1])[:8]:
            main_pos = POSITION_KR.get(max(poss, key=poss.get), "")
            L.append(f"- {champ}{f' ({main_pos})' if main_pos else ''}: {rec(w, t)}")

    def ranked(title: str, rows: list, label: str) -> None:
        if rows:
            L.append(f"\n[{title}]")
            for pid, w, t, _ in rows:
                L.append(f"- {label(pid)}: {rec(w, t)}")

    duo_best = rank_records(s["duo"], MY_MIN_DUO_GAMES, limit=3)
    ranked("같은 팀일 때 우리 팀 승률이 높은 플레이어 (3판 이상)", duo_best, tok)
    ranked("같은 팀일 때 우리 팀 승률이 낮은 플레이어 (3판 이상)",
           rank_records(s["duo"], MY_MIN_DUO_GAMES, lowest=True, exclude={r[0] for r in duo_best}, limit=3), tok)
    opp_best = rank_records(s["opp"], MY_MIN_OPP_GAMES, limit=3)
    ranked("상대 팀일 때 내가 잘 이긴 플레이어 (내 기준 승률)", opp_best, tok)
    ranked("상대 팀일 때 나를 잘 이긴 플레이어 (내 기준 승률)",
           rank_records(s["opp"], MY_MIN_OPP_GAMES, lowest=True, exclude={r[0] for r in opp_best}, limit=3), tok)
    lane_best = rank_records(s["lane"], MY_MIN_LANE_GAMES, limit=3)
    ranked("같은 포지션으로 맞붙었을 때 내가 잘 이긴 상대 (경기 최종 승패 기준)", lane_best, tok)
    ranked("같은 포지션으로 맞붙었을 때 나를 잘 이긴 상대 (경기 최종 승패 기준)",
           rank_records(s["lane"], MY_MIN_LANE_GAMES, lowest=True, exclude={r[0] for r in lane_best}, limit=3), tok)
    champ_hard = rank_records(s["vs_champ"], MY_MIN_CHAMP_GAMES, lowest=True, limit=3)
    ranked("상대 팀에 있을 때 내 승률이 낮은 챔피언", champ_hard, str)
    ranked("상대 팀에 있을 때 내 승률이 높은 챔피언",
           rank_records(s["vs_champ"], MY_MIN_CHAMP_GAMES, exclude={r[0] for r in champ_hard}, limit=3), str)

    # 세부 지표: 내 평균과 내전 전체 평균·주 포지션 평균 비교
    main_pos = max(s["positions"], key=s["positions"].get) if s["positions"] else ""
    mine, everyone, same_pos = [], [], []
    my_stats, all_stats = [], []
    for m in matches:
        mins = (m.get("duration") or 0) / 60
        for side in ("blue", "red"):
            for pi in m.get(f"{side}_team", []):
                st_ = pi.get("stats") or {}
                if not st_:
                    continue
                all_stats.append(st_)
                everyone.append((st_, mins))
                if pi.get("position") == main_pos:
                    same_pos.append((st_, mins))
                if pi.get("puuid") == puuid:
                    my_stats.append(st_)
                    mine.append((st_, mins))
    my_kda, all_kda = _kda_summary(my_stats), _kda_summary(all_stats)
    if my_kda:
        n_kda = sum(1 for x in my_stats if {"kills", "deaths", "assists"} <= set(x))
        ratio = (my_kda[0] + my_kda[2]) / max(my_kda[1], 0.1)
        L.append(f"\n[K/D/A] 기록된 {n_kda}경기 평균 {my_kda[0]:.1f}/{my_kda[1]:.1f}/{my_kda[2]:.1f} (KDA {ratio:.2f})"
                 + (f" (내전 전체 평균 {all_kda[0]:.1f}/{all_kda[1]:.1f}/{all_kda[2]:.1f})" if all_kda else ""))
    my_rate = _rate_summary(mine)
    if my_rate:
        all_rate, pos_rate = _rate_summary(everyone), _rate_summary(same_pos)
        ext = [x for x, _ in mine if "cs" in x]
        pos_kr = POSITION_KR.get(main_pos, main_pos)
        L.append(f"\n[세부 지표] 롤 클라이언트 파일로 등록한 {len(ext)}경기 기준 "
                 f"(괄호: 내전 전체 평균 · {pos_kr} 포지션 평균)")
        for key, label, fmt_ in (("cs", "분당 CS", ".1f"), ("gold", "분당 골드", ",.0f"),
                                 ("damage", "분당 챔피언 딜량", ",.0f"), ("damage_taken", "분당 받은 피해", ",.0f"),
                                 ("vision_score", "분당 시야 점수", ".2f")):
            L.append(f"- {label} {my_rate[key]:{fmt_}} ({all_rate.get(key, 0):{fmt_}} · {pos_rate.get(key, 0):{fmt_}})")
        n = len(ext)
        L.append(f"- 경기당 와드 설치 {sum(x.get('wards_placed', 0) for x in ext) / n:.1f}, "
                 f"제거 {sum(x.get('wards_killed', 0) for x in ext) / n:.1f}, "
                 f"제어 와드 구매 {sum(x.get('control_wards', 0) for x in ext) / n:.1f}")
        L.append(f"- 퍼스트 블러드 {sum(1 for x in ext if x.get('first_blood'))}회, 멀티킬 누적 "
                 + ", ".join(f"{lab} {sum(int(x.get(k, 0)) for x in ext)}" for lab, k in
                             (("더블킬", "double_kills"), ("트리플킬", "triple_kills"),
                              ("쿼드라킬", "quadra_kills"), ("펜타킬", "penta_kills"))))

    timed = [(g, g["match"]["duration"] / 60) for g in s["games"] if g["match"].get("duration")]
    if timed:
        L.append("\n[경기 시간별 승률]")
        for label, lo, hi in MY_DURATION_BUCKETS:
            bucket = [g for g, mins in timed if lo <= mins < hi]
            if bucket:
                L.append(f"- {label}: {rec(sum(1 for g in bucket if g['win']), len(bucket))}")
    return "\n".join(L), tokens


def render_ai_analysis(player: dict, s: dict, matches: list, names: dict) -> None:
    """나의 통계 › AI 분석: 버튼을 누르면 Gemini가 통계를 보고 강점·약점·추천을 정리"""
    ok, why = ai_status()
    if not ok:
        st.caption(f"관리자가 Gemini API 키를 설정하면 AI가 통계를 보고 강점·약점을 정리해 줘요. ({why})")
        return
    prompt, tokens = build_player_ai_prompt(player, s, matches)
    key = f"ai_analysis_{player['puuid']}"
    h = prompt_hash(prompt)
    saved = st.session_state.get(key)
    if not (saved and saved.get("hash") == h):
        intro = st.empty()  # 분석이 나오면 안내·버튼을 지움
        with intro.container():
            st.caption("AI가 이 플레이어의 통계를 보고 강점·약점과 추천을 정리해요. "
                       "닉네임은 가리고 통계만 보내요.")
            clicked = st.button("🤖 AI 분석 보기", key=f"ai_btn_{player['puuid']}")
        if not clicked:
            return
        with st.spinner("🤖 Gemini가 통계를 분석하는 중... (10초 정도 걸려요)"):
            try:
                text = analyze_player(prompt)
            except AIError as e:
                st.warning(f"AI 분석을 만들지 못했어요. {e}")
                return
        intro.empty()
        saved = {"hash": h, "text": text}
        st.session_state[key] = saved
    token_names = {t: names.get(pid, "?") for pid, t in tokens.items()}
    with st.container(border=True):
        # 물결표(~) 두 개가 취소선으로 바뀌지 않도록 (예: '3~4판')
        st.markdown(restore_names(saved["text"], token_names).replace("~", "\\~"))
    st.caption("※ Gemini가 위 통계를 보고 쓴 글이라 틀린 내용이 있을 수 있어요. "
               "새 경기가 등록되면 다시 분석할 수 있어요.")


def render_my_stats(player: dict, matches: list, players: list) -> None:
    """나의 통계 탭 본문"""
    puuid = player["puuid"]
    s = compute_my_stats(puuid, matches)
    names = build_name_by_puuid(matches, players)

    solo_mmr = player.get("solo_mmr", player.get("mmr", 0))
    final_mmr = player.get("mmr", solo_mmr)
    badge = tier_badge_html(player.get("solo_tier", "UNRANKED"), player.get("solo_rank", ""),
                            player.get("solo_lp", 0))
    st.markdown(
        f"<div style='display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0.4rem 0 0.6rem;'>"
        f"<span style='font-size:1.3rem;font-weight:800;color:#1E293B;'>{html_escape(player['name'])}"
        f"<span style='color:#94A3B8;font-weight:500;'>#{html_escape(player.get('tag', ''))}</span></span>"
        f"{badge}</div>",
        unsafe_allow_html=True,
    )

    total = s["wins"] + s["losses"]
    if total == 0:
        st.info("아직 내전 경기 기록이 없습니다.")
        return

    def pct(w: int, t: int) -> str:
        return f"{w / t * 100:.0f}%" if t else "-"

    win_color, loss_color = "#16A34A", "#DC2626"
    recent = s["games"][:MY_RECENT_GAMES]
    r_w = sum(1 for g in recent if g["win"])
    (b_w, b_l), (r_side_w, r_side_l) = s["side"]["blue"], s["side"]["red"]
    most_pos = max(s["positions"], key=s["positions"].get) if s["positions"] else ""
    most_champ = max(s["champions"], key=s["champions"].get) if s["champions"] else ""
    adj = final_mmr - solo_mmr
    cards = [
        ("승률", f"{s['wins'] / total * 100:.1f}%", f"{s['wins']}승 {s['losses']}패 · {total}경기",
         win_color if s["wins"] * 2 >= total else loss_color),
        (f"최근 {len(recent)}경기", f"{r_w}승 {len(recent) - r_w}패", f"승률 {pct(r_w, len(recent))}"),
        ("현재 연속 기록", f"{s['streak']}{'연승' if s['streak_win'] else '연패'}",
         f"최다 연승 {s['max_win_streak']} · 최다 연패 {s['max_loss_streak']}",
         win_color if s["streak_win"] else loss_color),
        ("진영별 승률", f"블루 {pct(b_w, b_w + b_l)} · 레드 {pct(r_side_w, r_side_w + r_side_l)}",
         f"블루 {b_w + b_l}판 · 레드 {r_side_w + r_side_l}판"),
        ("모스트 포지션", POSITION_KR.get(most_pos, most_pos or "-"),
         f"{s['positions'].get(most_pos, 0)}판 ({pct(s['positions'].get(most_pos, 0), total)})"),
        ("모스트 챔피언", html_escape(most_champ) or "-", f"{s['champions'].get(most_champ, 0)}판"),
        ("내전 MMR", f"{final_mmr:,}", f"솔랭 {solo_mmr:,} · 내전 변동 {adj:+,}"),
    ]
    st.markdown(stat_cards_html(cards), unsafe_allow_html=True)

    st.markdown(f"<div style='margin-top:0.9rem;font-weight:700;'>최근 {len(recent)}경기 흐름 "
                f"<span style='font-size:0.75rem;color:#94A3B8;font-weight:400;'>"
                f"(왼쪽이 가장 최근 · 아이콘에 마우스를 올리면 경기 정보)</span></div>",
                unsafe_allow_html=True)
    st.markdown(_my_recent_html(recent, get_champion_url_map()), unsafe_allow_html=True)

    # ── AI 분석 ────────────────────────────────────────────────
    st.markdown("---")
    st.subheader("🤖 AI 분석")
    render_ai_analysis(player, s, matches, names)

    # ── MMR 변화 ───────────────────────────────────────────────
    st.markdown("---")
    st.subheader("📈 MMR 변화")
    _render_mmr_history(player, matches, players)

    # ── 듀오 (같은 팀) ─────────────────────────────────────────
    st.markdown("---")
    st.subheader("🤝 나와 함께한 듀오")
    duo_best = rank_records(s["duo"], MY_MIN_DUO_GAMES)
    duo_worst = rank_records(s["duo"], MY_MIN_DUO_GAMES, lowest=True,
                             exclude={r[0] for r in duo_best})
    duo_most = sorted(
        [(pid, w, w + l, w / (w + l)) for pid, (w, l) in s["duo"].items()],
        key=lambda r: (-r[2], -r[3]),
    )[:MY_RANK_LIMIT]
    short = f"{MY_MIN_DUO_GAMES}판 이상 함께한 플레이어가 부족합니다."
    duo_head = ("같은 팀 플레이어", "함께한 전적", "승률")
    c1, c2, c3 = st.columns(3)
    with c1:
        _my_rank_block("😊 함께하면 잘 이기는 듀오", "같은 팀일 때 우리 팀 승률이 높은 순",
                       duo_best, names, short, duo_head)
    with c2:
        _my_rank_block("😢 함께하면 자주 지는 듀오", "같은 팀일 때 우리 팀 승률이 낮은 순",
                       duo_worst, names, short, duo_head, medals=False)
    with c3:
        _my_rank_block("🎮 가장 많이 함께한 플레이어", "같은 팀으로 함께한 판수가 많은 순",
                       duo_most, names, "데이터 없음", duo_head)
    st.caption(f"※ 같은 팀으로 {MY_MIN_DUO_GAMES}판 이상 함께한 플레이어만 승률 순위에 들어가요.")

    # ── 상대 전적 (상대 팀) ────────────────────────────────────
    st.markdown("---")
    st.subheader("⚔️ 상대 전적")
    opp_best = rank_records(s["opp"], MY_MIN_OPP_GAMES)
    opp_worst = rank_records(s["opp"], MY_MIN_OPP_GAMES, lowest=True,
                             exclude={r[0] for r in opp_best})
    short = f"{MY_MIN_OPP_GAMES}판 이상 상대한 플레이어가 부족합니다."
    vs_head = ("상대 플레이어", "내 전적", "내 승률")
    c1, c2 = st.columns(2)
    with c1:
        _my_rank_block("😎 내가 잘 이기는 상대", "이 플레이어가 상대 팀일 때 내가 이긴 비율이 높은 순",
                       opp_best, names, short, vs_head)
    with c2:
        _my_rank_block("😈 나를 잘 이기는 상대 (천적)", "이 플레이어가 상대 팀일 때 내가 진 비율이 높은 순",
                       opp_worst, names, short, vs_head, medals=False)
    st.caption(f"※ 상대 팀으로 {MY_MIN_OPP_GAMES}판 이상 만난 플레이어만 집계해요. "
               "전적·승률은 모두 내 기준이에요. (예: 3승 1패 = 그 플레이어와 상대로 만나 내가 3번 이기고 1번 졌어요)")

    # ── 맞라인 상대 전적 ───────────────────────────────────────
    st.markdown("---")
    st.subheader("🎯 맞라인 상대 전적")
    lane_best = rank_records(s["lane"], MY_MIN_LANE_GAMES)
    lane_worst = rank_records(s["lane"], MY_MIN_LANE_GAMES, lowest=True,
                              exclude={r[0] for r in lane_best})
    short = f"{MY_MIN_LANE_GAMES}판 이상 맞라인으로 만난 플레이어가 부족합니다."
    lane_head = ("맞라인 상대", "내 전적", "내 승률")
    c1, c2 = st.columns(2)
    with c1:
        _my_rank_block("😎 맞라인에서 내가 잘 이기는 상대", "같은 포지션으로 맞붙었을 때 내 승률이 높은 순",
                       lane_best, names, short, lane_head)
    with c2:
        _my_rank_block("😈 맞라인에서 나를 잘 이기는 상대 (맞라인 천적)",
                       "같은 포지션으로 맞붙었을 때 내 승률이 낮은 순",
                       lane_worst, names, short, lane_head, medals=False)
    st.caption(f"※ 같은 포지션으로 {MY_MIN_LANE_GAMES}판 이상 맞붙은 상대만 집계해요. "
               "전적·승률은 내 기준이고, 라인전이 아니라 그 경기의 최종 승패로 계산해요.")

    # ── 상대 챔피언 전적 ───────────────────────────────────────
    st.markdown("---")
    st.subheader("🧩 상대 챔피언 전적")
    champ_hard = rank_records(s["vs_champ"], MY_MIN_CHAMP_GAMES, lowest=True)
    champ_easy = rank_records(s["vs_champ"], MY_MIN_CHAMP_GAMES, exclude={r[0] for r in champ_hard})
    short = f"상대 팀에서 {MY_MIN_CHAMP_GAMES}판 이상 만난 챔피언이 부족합니다."
    champ_head = ("상대 팀 챔피언", "내 전적", "내 승률")
    url_map = get_champion_url_map()
    c1, c2 = st.columns(2)
    with c1:
        _my_rank_block("😈 상대하기 어려운 챔피언", "이 챔피언이 상대 팀에 있을 때 내 승률이 낮은 순",
                       champ_hard, {}, short, champ_head, medals=False, icons=url_map)
    with c2:
        _my_rank_block("😎 상대하기 쉬운 챔피언", "이 챔피언이 상대 팀에 있을 때 내 승률이 높은 순",
                       champ_easy, {}, short, champ_head, icons=url_map)
    st.caption(f"※ 상대 팀에서 {MY_MIN_CHAMP_GAMES}판 이상 만난 챔피언만 집계해요. 전적·승률은 내 기준이에요. "
               "(맞라인 상대만이 아니라 상대 팀 5명 모두의 챔피언 기준)")

    # ── 경기 시간별 승률 ───────────────────────────────────────
    st.markdown("---")
    st.subheader("⏱ 경기 시간별 승률")
    _render_duration_stats(s)

    # ── 기존 상세 정보 ─────────────────────────────────────────
    st.markdown("---")
    st.subheader("📋 포지션 · 챔피언 · 세부 지표")
    show_player_detail(player, key_suffix="_my", show_summary=False)


# ══════════════════════════════════════════════════════════════════
# 메인 앱
# ══════════════════════════════════════════════════════════════════

tab1, tab4, tab_my, tab5, tab2, tab3 = st.tabs([
    "🏠 플레이어 & 팀 구성", "🏆 리더보드", "🙋 나의 통계", "📊 전적 조회", "➕ 플레이어 등록", "🔧 관리자"
])


# ══════════════════════════════════════════════════════════════════
# TAB 1: 플레이어 리스트 (기능 1·2·3) + 팀 구성 (기능 4·5)
# ══════════════════════════════════════════════════════════════════
with tab1:
    hdr_col, refresh_col = st.columns([5, 1])
    with hdr_col:
        st.subheader("플레이어 목록")
    with refresh_col:
        if st.button("🔄 새로고침", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

    players = get_players_cached()

    if not players:
        st.info("등록된 플레이어가 없습니다. '플레이어 등록' 탭에서 먼저 추가해주세요.")
    else:
        # ── 기능 1·2·3: 리스트 + 티어 + 상세 정보 ─────────────────
        # ── 정렬 옵션 ─────────────────────────────────────────────
        sort_col, _ = st.columns([2, 5])
        with sort_col:
            sort_by = st.selectbox(
                "정렬 기준",
                ["내전 MMR 높은순", "내전 MMR 낮은순", "솔랭 MMR 높은순", "솔랭 MMR 낮은순",
                 "이름순", "승률 높은순", "승률 낮은순", "내전 판수 많은순"],
                label_visibility="collapsed",
                key="player_sort",
            )

        def _sort_key(p):
            stats = p.get("inhouse_stats", {})
            win = stats.get("win", 0)
            loss = stats.get("loss", 0)
            total = win + loss
            wr = win / total if total > 0 else 0.0
            smr = p.get("solo_mmr", p.get("mmr", 0))
            mmr = p.get("mmr", smr)
            name = p.get("name", "")
            if sort_by == "내전 MMR 높은순":   return -mmr
            if sort_by == "내전 MMR 낮은순":   return mmr
            if sort_by == "솔랭 MMR 높은순":   return -smr
            if sort_by == "솔랭 MMR 낮은순":   return smr
            if sort_by == "이름순":            return name
            if sort_by == "승률 높은순":        return -wr
            if sort_by == "승률 낮은순":        return wr
            if sort_by == "내전 판수 많은순":   return -total
            return -mmr

        players = sorted(players, key=_sort_key)

        with st.container(border=True):
            # 헤더 행
            h_chk, h_name, h_tier, h_solo, h_inhouse, h_record = st.columns([0.5, 2.2, 1.8, 1.4, 1.4, 1.8])
            with h_chk:
                select_all = st.checkbox(
                    "전체",
                    value=st.session_state.chk_all_default,
                    key=f"chk_all_{st.session_state.chk_reset_count}",
                    label_visibility="collapsed",
                )
                if select_all != st.session_state.chk_all_default:
                    st.session_state.chk_reset_count += 1
                    st.session_state.chk_all_default = select_all
                    st.rerun()
            h_name.markdown("**닉네임**")
            h_tier.markdown("**솔랭 티어**")
            h_solo.markdown("**솔랭 MMR**")
            h_inhouse.markdown("**내전 MMR**")
            h_record.markdown("**내전 전적**")

            hr_html = "<hr style='margin: 0.5rem 0; padding: 0; border: none; border-bottom: 1px solid #E2E8F0;'>"

            for player in players:
                st.markdown(hr_html, unsafe_allow_html=True)
                stats = player.get("inhouse_stats", {})
                win = stats.get("win", 0)
                loss = stats.get("loss", 0)
                total = win + loss
                wr_str = f"{win / total * 100:.0f}%" if total > 0 else "-"

                # 솔랭 MMR (solo_mmr 필드 없는 기존 데이터 호환)
                solo_mmr = player.get("solo_mmr", calculate_mmr(
                    player.get("solo_tier", "UNRANKED"),
                    player.get("solo_rank", ""),
                    player.get("solo_lp", 0), 0, 0,
                ))
                final_mmr = player.get("mmr", solo_mmr)
                adj = final_mmr - solo_mmr
                adj_str = f" ({'+' if adj >= 0 else ''}{adj:,})" if adj != 0 else ""

                # 요약 행
                c_chk, c_name, c_tier, c_solo, c_inhouse, c_rec = st.columns([0.5, 2.2, 1.8, 1.4, 1.4, 1.8])
                with c_chk:
                    st.checkbox(
                        "선택",
                        key=f"chk_{player['puuid']}_{st.session_state.chk_reset_count}",
                        value=st.session_state.chk_all_default,
                        label_visibility="collapsed",
                    )
                c_name.markdown(f"**{player['name']}**#{player.get('tag', '')}")
                c_tier.markdown(tier_badge_html(player["solo_tier"], player.get("solo_rank",""), player.get("solo_lp",0)), unsafe_allow_html=True)
                c_solo.markdown(f"**{solo_mmr:,}**")
                c_inhouse.markdown(f"**{final_mmr:,}**{adj_str}")
                c_rec.markdown(f"{win}승 {loss}패 ({total}판) {wr_str}")

                # 상세 정보 - 전체 너비 expander (컬럼 밖에 배치)
                with st.expander(f"📊 {player['name']} 상세 정보"):
                    show_player_detail(player)

        st.markdown("<br>", unsafe_allow_html=True)

        # ── 기능 4·5: 팀 구성 ───────────────────────────────────
        st.subheader("팀 구성")

        selected_players = [
            p for p in players
            if st.session_state.get(f"chk_{p['puuid']}_{st.session_state.chk_reset_count}", False)
        ]
        selected_count = len(selected_players)

        tolerance = st.slider(
            "MMR 오차 허용 범위 (Tolerance)",
            min_value=0, max_value=500, value=100, step=50,
            help="이 값 이내의 MMR 차이를 가진 조합들 중 랜덤으로 팀을 구성합니다.",
        )

        mmr_mode = st.radio(
            "MMR 계산 방식",
            [
                "📊 내전 성적 반영 (솔랭 + 내전 승률 가중치)",
                "🎮 솔랭 MMR만 반영 (내전 성적 무시)",
                "🏆 내전 성적만 반영 (솔랭 무시)",
            ],
            horizontal=True,
            help=(
                "내전 성적 반영: 솔랭 MMR + 승률 가중치 / "
                "솔랭 MMR만: 티어·랭크·LP만 사용 / "
                "내전 성적만: 솔랭 무시, 내전 승률 기준 (5판 미만은 동일 처리)"
            ),
        )
        if mmr_mode.startswith("🎮"):
            mmr_mode_key = "solo"
        elif mmr_mode.startswith("🏆"):
            mmr_mode_key = "inhouse"
        else:
            mmr_mode_key = "combined"

        col_btn1, col_btn2, col_reset = st.columns([2, 2, 1])
        with col_reset:
            if st.button("선택 초기화", use_container_width=True):
                st.session_state.chk_reset_count += 1
                st.session_state.chk_all_default = False
                st.session_state.team_result = None
                st.rerun()

        if selected_count != 10:
            st.warning(
                f"{selected_count}/10명 선택됨. 정확히 10명을 선택해야 팀 구성이 가능합니다."
            )
        else:
            # ── 팀 고정 설정 ─────────────────────────────────
            with st.expander("🔒 팀 고정 설정 (선택 사항)"):
                st.caption("같은 팀이 되어야 하는 플레이어들에게 같은 그룹을 지정하세요. 묶인 그룹이 블루팀이 될지 레드팀이 될지는 밸런스에 따라 자동으로 정해집니다.")
                GROUP_OPTIONS = ["자동", "그룹 A", "그룹 B", "그룹 C", "그룹 D", "그룹 E"]
                group_assigns = {}  # puuid → "A".."E"
                left_col, right_col = st.columns(2)
                for idx, p in enumerate(selected_players):
                    label = f"{p['name']}#{p.get('tag', '')}"
                    with (left_col if idx % 2 == 0 else right_col):
                        val = st.selectbox(
                            label,
                            GROUP_OPTIONS,
                            key=f"fix_{p['puuid']}_{st.session_state.chk_reset_count}",
                        )
                        if val != "자동":
                            group_assigns[p["puuid"]] = val[-1]

            groups_map = {}
            for p in selected_players:
                g = group_assigns.get(p["puuid"])
                if g:
                    groups_map.setdefault(g, []).append(p)
            groups_sel = list(groups_map.values())

            fix_err = None
            for g_label, members in groups_map.items():
                if len(members) > 5:
                    fix_err = f"그룹 {g_label}의 인원이 {len(members)}명입니다. 5명 이하로 설정해주세요."
                    break
            if fix_err:
                st.error(fix_err)

            if not fix_err:
                if mmr_mode_key == "solo":
                    target_players = with_pure_mmr(selected_players)
                elif mmr_mode_key == "inhouse":
                    target_players = with_inhouse_only_mmr(selected_players)
                else:
                    target_players = selected_players

                # 그룹 멤버를 target_players 기준으로 재구성 (MMR 변환 반영)
                target_map = {p["puuid"]: p for p in target_players}
                groups_t = [[target_map[p["puuid"]] for p in grp] for grp in groups_sel]

                with col_btn1:
                    if st.button("⚡ 팀 구성하기", type="primary", use_container_width=True):
                        try:
                            result = find_balanced_teams(
                                target_players, tolerance=tolerance, groups=groups_t,
                            )
                            st.session_state.team_result = (
                                "random", result, selected_players, tolerance,
                                mmr_mode_key, group_assigns,
                            )
                        except Exception as e:
                            st.error(str(e))

                with col_btn2:
                    if st.button("📌 고정 포지션 팀 구성하기", use_container_width=True):
                        try:
                            result = find_balanced_teams_with_positions(
                                target_players, tolerance=tolerance, groups=groups_t,
                            )
                            st.session_state.team_result = (
                                "position", result, selected_players, tolerance,
                                mmr_mode_key, group_assigns,
                            )
                        except Exception as e:
                            st.error(str(e))

        # 팀 구성 결과 표시
        if st.session_state.team_result:
            saved = st.session_state.team_result
            mode, result, saved_players, saved_tol, saved_mode_key = saved[:5]
            saved_fix = saved[5] if len(saved) > 5 else {}

            st.markdown("---")
            st.subheader("팀 구성 결과")

            mode_labels = {
                "combined": "📊 내전 성적 반영 기준",
                "solo":     "🎮 솔랭 MMR 기준",
                "inhouse":  "🏆 내전 성적만 기준",
            }
            caption_parts = [mode_labels.get(saved_mode_key, "📊 내전 성적 반영 기준")]
            n_groups = len(set(saved_fix.values())) if saved_fix else 0
            if n_groups:
                caption_parts.append(f"🔒 {n_groups}개 그룹({len(saved_fix)}명) 팀 고정 적용")
            st.caption("  |  ".join(caption_parts))

            show_team_result(result, with_positions=(mode == "position"))

            if st.button("🔀 다시 구성하기"):
                if saved_mode_key == "solo":
                    t = with_pure_mmr(saved_players)
                elif saved_mode_key == "inhouse":
                    t = with_inhouse_only_mmr(saved_players)
                else:
                    t = saved_players
                t_map = {p["puuid"]: p for p in t}
                regroup = {}
                for pu, g in saved_fix.items():
                    if pu in t_map:
                        regroup.setdefault(g, []).append(t_map[pu])
                groups_t2 = list(regroup.values())
                try:
                    if mode == "position":
                        new_result = find_balanced_teams_with_positions(
                            t, tolerance=saved_tol, groups=groups_t2)
                    else:
                        new_result = find_balanced_teams(
                            t, tolerance=saved_tol, groups=groups_t2)
                    st.session_state.team_result = (
                        mode, new_result, saved_players, saved_tol, saved_mode_key, saved_fix)
                    st.rerun()
                except Exception as e:
                    st.error(str(e))


# ══════════════════════════════════════════════════════════════════
# TAB: 나의 통계
# ══════════════════════════════════════════════════════════════════
with tab_my:
    st.subheader("나의 통계")
    my_players = get_players_cached()
    if not my_players:
        st.info("등록된 플레이어가 없습니다.")
    else:
        my_player_map = {p["puuid"]: p for p in my_players if p.get("puuid")}
        my_options = sorted(my_player_map, key=lambda pid: my_player_map[pid]["name"].casefold())
        sel_col, _ = st.columns([2, 3])
        with sel_col:
            my_sel = st.selectbox(
                "플레이어 선택",
                my_options,
                index=None,
                format_func=lambda pid: f"{my_player_map[pid]['name']}#{my_player_map[pid].get('tag', '')}",
                placeholder="닉네임을 선택하거나 입력하세요",
                key="my_stats_player",
            )
        if my_sel is None:
            st.caption("플레이어를 선택하면 그 플레이어의 통계만 모아서 보여줍니다.")
        else:
            render_my_stats(my_player_map[my_sel], get_matches_cached(), my_players)


# ══════════════════════════════════════════════════════════════════
# TAB 5: 전적 조회
# ══════════════════════════════════════════════════════════════════
with tab5:
    st.subheader("전적 조회")

    hist_matches = get_matches_cached()
    hist_players = load_players()

    if not hist_matches:
        st.info("등록된 경기 기록이 없습니다.")
    else:
        # ── 필터 ─────────────────────────────────────────────
        all_names = ["전체"] + [f"{p['name']}#{p.get('tag','')}" for p in hist_players]
        hf_col1, hf_col2 = st.columns([2, 1])
        with hf_col1:
            selected_name = st.selectbox("플레이어 필터", all_names, key="hist_player_filter")
        with hf_col2:
            show_count = st.selectbox("표시 경기 수", [10, 20, 50, 100], index=1, key="hist_show_count")

        # 필터링
        if selected_name == "전체":
            filtered = hist_matches[:show_count]
            hl_puuid = ""
        else:
            name_part, tag_part = selected_name.rsplit("#", 1)
            hl_player = next(
                (p for p in hist_players if p["name"] == name_part and p.get("tag", "") == tag_part),
                None,
            )
            hl_puuid = hl_player["puuid"] if hl_player else ""
            filtered = [
                m for m in hist_matches
                if any(
                    pi.get("puuid") == hl_puuid
                    for side in ["blue", "red"]
                    for pi in m.get(f"{side}_team", [])
                )
            ][:show_count]

        st.caption(f"총 {len(hist_matches)}경기 중 {len(filtered)}경기 표시")
        st.markdown("<br>", unsafe_allow_html=True)

        # ── 경기 카드 목록 ────────────────────────────────────
        history_names = build_name_by_puuid(hist_matches, get_players_cached())
        for m in filtered:
            winner  = m.get("winner", "blue")
            date    = m.get("date", "")
            mid     = m.get("id", "")

            # 플레이어 필터 선택 시 해당 플레이어의 승패 표시
            if hl_puuid:
                hl_side = next(
                    (side for side in ["blue", "red"]
                     if any(pi.get("puuid") == hl_puuid for pi in m.get(f"{side}_team", []))),
                    None,
                )
                is_win = hl_side == winner if hl_side else None
                wl_label = "🔵 WIN" if is_win else "🔴 LOSE"
                wl_color = "#10B981" if is_win else "#EF4444"

                # 해당 플레이어의 챔피언/KDA 요약
                pi_self = next(
                    (pi for pi in m.get(f"{hl_side}_team", []) if pi.get("puuid") == hl_puuid),
                    None,
                ) if hl_side else None
                champ_summary = ""
                if pi_self:
                    champ = pi_self.get("champion", "")
                    s = pi_self.get("stats", {})
                    k, d, a = s.get("kills"), s.get("deaths"), s.get("assists")
                    url_map_h = get_champion_url_map()
                    img_url = url_map_h.get(champ, "")
                    img_tag = (
                        f"<img src='{img_url}' width='20' height='20' "
                        f"style='border-radius:50%;vertical-align:middle;margin-right:4px;'>"
                        if img_url else ""
                    )
                    kda_text = f"&nbsp;{k}/{d}/{a}" if k is not None else ""
                    champ_summary = f"{img_tag}<b>{champ}</b>{kda_text}" if champ else ""

                expander_label = (
                    f":{('green' if is_win else 'red')}[{wl_label}]"
                    f"&ensp;{date}&ensp;#{mid}"
                )
            else:
                blue_win = winner == "blue"
                expander_label = (
                    f":blue[🔵 블루팀 WIN]" if blue_win else ":red[🔴 레드팀 WIN]"
                )
                expander_label += f"&ensp;{date}&ensp;#{mid}"

            with st.expander(f"{date}  |  {'🔵 블루팀 WIN' if winner == 'blue' else '🔴 레드팀 WIN'}  |  #{mid}"):
                show_match_scoreboard(m, highlight_puuid=hl_puuid, names=history_names)


# ══════════════════════════════════════════════════════════════════
# TAB 2: 플레이어 등록 (기능 6)
# ══════════════════════════════════════════════════════════════════
with tab2:
    st.subheader("플레이어 등록")
    st.markdown(
        "닉네임#태그를 입력하면 Riot API에서 솔랭 티어와 MMR을 자동으로 가져와 등록합니다."
    )

    with st.form("register_form"):
        riot_id = st.text_input("Riot ID", placeholder="Hide on bush#KR1")
        submitted = st.form_submit_button("등록하기", type="primary", use_container_width=True)

    if submitted:
        if not riot_id or "#" not in riot_id:
            st.error("닉네임과 태그를 '#'으로 구분하여 정확히 입력해주세요. (예: Hide on bush#KR1)")
        else:
            name_part, tag_part = riot_id.rsplit("#", 1)
            with st.spinner(f"{name_part}#{tag_part} 조회 중..."):
                player_data = fetch_player_data(name_part.strip(), tag_part.strip())

            if "error" in player_data:
                st.error(player_data["error"])
            else:
                with st.spinner("GitHub에 저장 중..."):
                    ok = add_player(player_data)

                if ok:
                    emoji = tier_emoji(player_data["solo_tier"])
                    tier_str = tier_label(
                        player_data["solo_tier"],
                        player_data.get("solo_rank", ""),
                        player_data.get("solo_lp", 0),
                    )
                    st.success(f"✅ **{player_data['name']}#{player_data['tag']}** 등록 완료!")
                    st.info(f"{emoji} {tier_str} | MMR {player_data['mmr']:,}")
                    st.cache_data.clear()
                else:
                    st.error("저장 중 오류가 발생했습니다.")


# ══════════════════════════════════════════════════════════════════
# TAB 3: 관리자 (기능 7·8)
# ══════════════════════════════════════════════════════════════════
with tab3:
    st.subheader("관리자 메뉴")

    # ── 관리자 인증 ───────────────────────────────────────────────
    if not st.session_state.admin_authed:
        with st.form("admin_login"):
            pw = st.text_input("관리자 비밀번호", type="password")
            login_ok = st.form_submit_button("인증", type="primary")
            if login_ok:
                if pw == st.secrets.get("ADMIN_PASSWORD", ""):
                    st.session_state.admin_authed = True
                    st.rerun()
                else:
                    st.error("비밀번호가 틀렸습니다.")
    else:
        if st.button("🔓 로그아웃"):
            st.session_state.admin_authed = False
            st.rerun()

        admin_tab1, admin_tab2, admin_tab3 = st.tabs(
            ["📝 전적 입력", "📋 경기 기록", "👤 플레이어 관리"]
        )

        # ── 기능 7: 전적 입력 ─────────────────────────────────────
        with admin_tab1:
            st.markdown("내전 종료 후 결과를 입력하세요.")
            admin_players = load_players()

            if len(admin_players) < 10:
                st.warning(
                    f"현재 {len(admin_players)}명 등록됨. 전적 입력에는 10명 이상이 필요합니다."
                )
            else:
                label_to_player = {
                    f"{p['name']}#{p['tag']}": p for p in admin_players
                }
                labels = list(label_to_player.keys())

                champ_list = get_champion_list()

                # ── 롤 클라이언트 경기 파일로 자동 입력 ─────────────
                render_lcu_import(admin_players, champ_list)

                # 버전 키 방식: 스왑 시 새 키 세대로 위젯을 새로 만들어
                # 브라우저 캐시 상태가 덮어쓰는 문제를 근본 해결
                _g = st.session_state.get("_pick_gen", 0)
                if st.session_state.pop("_swap_teams", False):
                    _ng = _g + 1
                    for i in range(5):
                        st.session_state[f"b_pick_{i}_g{_ng}"]  = st.session_state.get(f"r_pick_{i}_g{_g}",  labels[0])
                        st.session_state[f"r_pick_{i}_g{_ng}"]  = st.session_state.get(f"b_pick_{i}_g{_g}",  labels[0])
                        st.session_state[f"b_pos_{i}_g{_ng}"]   = st.session_state.get(f"r_pos_{i}_g{_g}",   POSITIONS[i])
                        st.session_state[f"r_pos_{i}_g{_ng}"]   = st.session_state.get(f"b_pos_{i}_g{_g}",   POSITIONS[i])
                        st.session_state[f"b_champ_{i}_g{_ng}"] = st.session_state.get(f"r_champ_{i}_g{_g}", "")
                        st.session_state[f"r_champ_{i}_g{_ng}"] = st.session_state.get(f"b_champ_{i}_g{_g}", "")
                        # KDA/딜량도 선수와 함께 이동
                        for _s in ("k", "d", "a", "dmg"):
                            _bv = st.session_state.get(f"bk_{_s}_{i}", 0)
                            st.session_state[f"bk_{_s}_{i}"] = st.session_state.get(f"rk_{_s}_{i}", 0)
                            st.session_state[f"rk_{_s}_{i}"] = _bv
                        _be = st.session_state.get(f"lcu_ext_b_{i}", {})
                        st.session_state[f"lcu_ext_b_{i}"] = st.session_state.get(f"lcu_ext_r_{i}", {})
                        st.session_state[f"lcu_ext_r_{i}"] = _be
                    _meta = st.session_state.get("lcu_import_meta")
                    if _meta and _meta.get("objectives"):
                        _obj = _meta["objectives"]
                        _meta["objectives"] = {"blue": _obj.get("red", {}), "red": _obj.get("blue", {})}
                    st.session_state["_pick_gen"] = _ng
                    _g = _ng

                st.markdown("**🔵 블루팀 (5명)**")
                blue_picks, blue_pos_picks, blue_champ_picks = [], [], []
                for i in range(5):
                    c1, c2, c3 = st.columns([2.5, 1, 1.5])
                    blue_picks.append(
                        c1.selectbox(f"블루팀 {i+1}번", labels, key=f"b_pick_{i}_g{_g}")
                    )
                    blue_pos_picks.append(
                        c2.selectbox(
                            "포지션", POSITIONS,
                            index=i,
                            format_func=lambda x: POSITION_KR[x],
                            key=f"b_pos_{i}_g{_g}",
                        )
                    )
                    blue_champ_picks.append(
                        c3.selectbox(
                            "챔피언", champ_list, key=f"b_champ_{i}_g{_g}",
                            format_func=lambda x: x if x else "선택 안 함",
                        )
                    )

                swap_col, _ = st.columns([1, 4])
                if swap_col.button("🔄 팀 교체", help="블루팀↔레드팀 선수를 서로 바꿉니다", use_container_width=True):
                    st.session_state["_swap_teams"] = True
                    st.rerun()

                st.markdown("**🔴 레드팀 (5명)**")
                red_picks, red_pos_picks, red_champ_picks = [], [], []
                for i in range(5):
                    c1, c2, c3 = st.columns([2.5, 1, 1.5])
                    red_picks.append(
                        c1.selectbox(f"레드팀 {i+1}번", labels, key=f"r_pick_{i}_g{_g}")
                    )
                    red_pos_picks.append(
                        c2.selectbox(
                            "포지션", POSITIONS,
                            index=i,
                            format_func=lambda x: POSITION_KR[x],
                            key=f"r_pos_{i}_g{_g}",
                        )
                    )
                    red_champ_picks.append(
                        c3.selectbox(
                            "챔피언", champ_list, key=f"r_champ_{i}_g{_g}",
                            format_func=lambda x: x if x else "선택 안 함",
                        )
                    )

                st.markdown("---")
                st.markdown("**🚫 밴 정보** *(선택 사항)*")
                ban_col_b, ban_col_r = st.columns(2)
                blue_bans, red_bans = [], []
                with ban_col_b:
                    st.caption("🔵 블루팀 밴 (5개)")
                    for i in range(5):
                        blue_bans.append(st.selectbox(
                            f"블루 밴 {i+1}", champ_list, key=f"b_ban_{i}",
                            format_func=lambda x: x if x else "선택 안 함",
                        ))
                with ban_col_r:
                    st.caption("🔴 레드팀 밴 (5개)")
                    for i in range(5):
                        red_bans.append(st.selectbox(
                            f"레드 밴 {i+1}", champ_list, key=f"r_ban_{i}",
                            format_func=lambda x: x if x else "선택 안 함",
                        ))

                st.markdown("---")
                # ── KDA / 딜량 입력 (선택) ────────────────────────
                with st.expander("📊 KDA / 딜량 입력 (선택 사항)"):
                    st.caption("입력하지 않아도 전적 등록이 가능합니다.")
                    kda_col_b, kda_col_r = st.columns(2)
                    kda_inputs: dict = {}   # puuid → {kills, deaths, assists, damage}
                    with kda_col_b:
                        st.caption("🔵 블루팀")
                        for i, label in enumerate(blue_picks):
                            p_obj = label_to_player[label]
                            puuid = p_obj["puuid"]
                            st.markdown(f"**{label}**")
                            kc1, kc2, kc3, kc4 = st.columns(4)
                            k = kc1.number_input("K", min_value=0, max_value=99, value=0, key=f"bk_k_{i}")
                            d = kc2.number_input("D", min_value=0, max_value=99, value=0, key=f"bk_d_{i}")
                            a = kc3.number_input("A", min_value=0, max_value=99, value=0, key=f"bk_a_{i}")
                            dmg = kc4.number_input("딜량", min_value=0, max_value=200000, value=0, step=1000, key=f"bk_dmg_{i}")
                            kda_inputs[puuid] = {"kills": k, "deaths": d, "assists": a, "damage": dmg}
                    with kda_col_r:
                        st.caption("🔴 레드팀")
                        for i, label in enumerate(red_picks):
                            p_obj = label_to_player[label]
                            puuid = p_obj["puuid"]
                            st.markdown(f"**{label}**")
                            kc1, kc2, kc3, kc4 = st.columns(4)
                            k = kc1.number_input("K", min_value=0, max_value=99, value=0, key=f"rk_k_{i}")
                            d = kc2.number_input("D", min_value=0, max_value=99, value=0, key=f"rk_d_{i}")
                            a = kc3.number_input("A", min_value=0, max_value=99, value=0, key=f"rk_a_{i}")
                            dmg = kc4.number_input("딜량", min_value=0, max_value=200000, value=0, step=1000, key=f"rk_dmg_{i}")
                            kda_inputs[puuid] = {"kills": k, "deaths": d, "assists": a, "damage": dmg}

                st.markdown("---")
                winner = st.radio("승리팀", ["블루팀", "레드팀"], horizontal=True, key="admin_winner")
                winner_key = "blue" if winner == "블루팀" else "red"

                # ── 같은 경기 중복 등록 방지 ──
                # 1) 입력 폼마다 경기 ID를 미리 정해 둠 → 버튼이 두 번 눌려도 같은 ID는 한 번만 저장
                if "admin_submit_id" not in st.session_state:
                    st.session_state.admin_submit_id = str(uuid.uuid4())[:8]
                # 2) 같은 10명·같은 팀 구성·같은 승리팀 경기가 최근 30분 안에 등록됐으면 확인 받기
                dup_match = None
                if len(set(blue_picks + red_picks)) == 10:
                    dup_match = find_recent_same_match(
                        get_matches_cached(),
                        [label_to_player[l]["puuid"] for l in blue_picks],
                        [label_to_player[l]["puuid"] for l in red_picks],
                        winner_key,
                    )
                dup_confirmed = True
                if dup_match:
                    st.warning(
                        f"⚠️ 같은 10명·같은 팀 구성·같은 승리팀 경기가 방금 전에 등록돼 있어요 "
                        f"({dup_match.get('registered_at') or dup_match.get('date')} 등록 · ID {dup_match['id']}). "
                        "같은 경기를 두 번 등록하는 건 아닌지 '📋 경기 기록' 탭에서 확인해 주세요."
                    )
                    dup_confirmed = st.checkbox("다른 경기가 맞아요. 그래도 등록할게요",
                                                key=f"dup_ok_{dup_match['id']}")

                if st.button("전적 등록", type="primary"):
                    all_picks = blue_picks + red_picks
                    if len(set(all_picks)) < 10:
                        st.error("10명이 모두 달라야 합니다. 중복 선택을 확인해주세요.")
                    elif not dup_confirmed:
                        st.error("방금 등록한 경기와 같은 구성이에요. 다른 경기가 맞다면 위 확인란을 체크한 뒤 다시 눌러 주세요.")
                    else:
                        blue_team = [label_to_player[l] for l in blue_picks]
                        red_team  = [label_to_player[l] for l in red_picks]
                        positions = {}
                        champions = {}
                        for p, pos, champ in zip(blue_team, blue_pos_picks, blue_champ_picks):
                            positions[p["puuid"]] = pos
                            if champ.strip():
                                champions[p["puuid"]] = champ.strip()
                        for p, pos, champ in zip(red_team, red_pos_picks, red_champ_picks):
                            positions[p["puuid"]] = pos
                            if champ.strip():
                                champions[p["puuid"]] = champ.strip()
                        bans = {
                            "blue": [b for b in blue_bans if b],
                            "red":  [b for b in red_bans  if b],
                        }
                        # 롤 클라이언트에서 불러온 세부 지표(CS·골드·시야 등)를 해당 자리 선수 기록에 합침
                        lcu_meta = st.session_state.get("lcu_import_meta")
                        if lcu_meta:
                            for _pfx, _picks in (("b", blue_picks), ("r", red_picks)):
                                for _i, _label in enumerate(_picks):
                                    _ext = st.session_state.get(f"lcu_ext_{_pfx}_{_i}") or {}
                                    _pu = label_to_player[_label]["puuid"]
                                    if _ext and _pu in kda_inputs:
                                        kda_inputs[_pu] = {**kda_inputs[_pu], **_ext}
                        # KDA가 모두 0이면 저장 안 함
                        final_stats = {
                            puuid: s for puuid, s in kda_inputs.items()
                            if any(v > 0 for v in s.values())
                        }

                        lcu_extra = None
                        if lcu_meta:
                            lcu_extra = {"lcu_game_id": lcu_meta["game_id"]}
                            if lcu_meta.get("duration_sec"):
                                lcu_extra["duration"] = lcu_meta["duration_sec"]
                            if any(lcu_meta.get("objectives", {}).values()):
                                lcu_extra["objectives"] = lcu_meta["objectives"]
                        with st.spinner("전적 등록 중... (GitHub 저장에 잠시 시간이 걸릴 수 있습니다)"):
                            result = record_match_batch(
                                blue_team, red_team, winner_key,
                                positions, champions, bans,
                                player_stats=final_stats if final_stats else None,
                                match_date=lcu_meta["date"] if lcu_meta else None,
                                extra=lcu_extra,
                                match_id=st.session_state.admin_submit_id,
                            )

                        if result == "ok":
                            st.success("✅ 전적이 등록되었습니다!")
                            _new_match_id = st.session_state.get("admin_submit_id")
                            st.session_state.pop("lcu_import_meta", None)
                            st.session_state.pop("admin_submit_id", None)  # 다음 경기는 새 ID
                            st.cache_data.clear()
                            auto_summarize_new_match(_new_match_id)
                        elif result == "duplicate":
                            st.warning("이 입력 내용은 이미 등록되었습니다. (버튼이 두 번 눌려 한 번만 저장했어요)")
                            st.session_state.pop("lcu_import_meta", None)
                            st.session_state.pop("admin_submit_id", None)
                            st.cache_data.clear()
                        else:
                            st.error("등록 중 오류가 발생했습니다. 아무것도 저장되지 않았으니 다시 시도해 주세요.")

        # ── 기능 8: 경기 기록 조회·수정·삭제 ────────────────────────
        with admin_tab2:
            matches = load_matches()
            edit_champ_list = get_champion_list()

            ai_on = ai_status()[0]
            if not matches:
                st.info("등록된 경기 기록이 없습니다.")
            else:
                st.caption(f"총 {len(matches)}경기 기록됨")
                admin_names = build_name_by_puuid(matches, get_players_cached())
                if not ai_on:
                    st.caption("🤖 secrets에 GEMINI_API_KEY를 넣으면 경기마다 AI 경기 요약을 만들 수 있어요.")
                show_ai_flash("batch")
                missing_summary = [m for m in matches if not m.get("ai_summary") and can_summarize(m)]
                if ai_on and missing_summary:
                    with st.expander(f"🤖 AI 경기 요약 일괄 만들기 · 요약 없는 경기 {len(missing_summary)}개"):
                        st.caption(
                            "최근 경기부터 차례로 만들어요. Gemini 무료 사용량 한도 때문에 경기 사이에 몇 초씩 쉬고, "
                            "한도에 걸리면 그때까지 만든 요약만 저장해요."
                        )
                        batch_n = st.number_input(
                            "만들 경기 수", min_value=1, max_value=min(20, len(missing_summary)),
                            value=min(5, len(missing_summary)), key="ai_batch_n",
                        )
                        if st.button("🤖 요약 만들기", key="ai_batch_go"):
                            done, stop_reason = {}, ""
                            bar = st.progress(0.0, text="요약을 만드는 중...")
                            for i, m in enumerate(missing_summary[:batch_n]):
                                if i:
                                    time.sleep(AI_BATCH_DELAY_SEC)
                                try:
                                    done[m["id"]] = summarize_match(m)
                                except AIError as e:
                                    stop_reason = str(e)
                                    break
                                bar.progress((i + 1) / batch_n, text=f"{i + 1} / {batch_n}경기 완료")
                            if done and not save_match_summaries(done):
                                stop_reason, done = "요약은 만들었지만 저장하지 못했어요.", {}
                            st.session_state["ai_flash"] = {
                                "where": "batch", "kind": "warning" if stop_reason else "success",
                                "msg": f"AI 경기 요약 {len(done)}개를 저장했어요."
                                       + (f" 중간에 멈췄어요: {stop_reason}" if stop_reason else ""),
                            }
                            st.cache_data.clear()
                            st.rerun()
                for match in matches:
                    mid = match["id"]
                    winner_str = "🔵 블루팀" if match["winner"] == "blue" else "🔴 레드팀"
                    with st.expander(
                        f"{match['date']} | {winner_str} 승리 | ID: {mid}"
                    ):
                        # ── 일반 조회 뷰 ──────────────────────────────
                        if st.session_state.editing_match != mid:
                            cb, cr = st.columns(2)
                            with cb:
                                st.markdown("**🔵 블루팀**")
                                for pm in match["blue_team"]:
                                    pos_kr = POSITION_KR.get(pm.get("position", ""), "")
                                    champ = pm.get("champion", "")
                                    champ_str = f" · {champ}" if champ else ""
                                    st.markdown(f"- {pm['name']}#{pm.get('tag','')} ({pos_kr}{champ_str})")
                            with cr:
                                st.markdown("**🔴 레드팀**")
                                for pm in match["red_team"]:
                                    pos_kr = POSITION_KR.get(pm.get("position", ""), "")
                                    champ = pm.get("champion", "")
                                    champ_str = f" · {champ}" if champ else ""
                                    st.markdown(f"- {pm['name']}#{pm.get('tag','')} ({pos_kr}{champ_str})")

                            # 밴 표시
                            bans = match.get("bans", {})
                            b_bans = [b for b in bans.get("blue", []) if b]
                            r_bans = [b for b in bans.get("red",  []) if b]
                            if b_bans or r_bans:
                                st.caption(
                                    f"🚫 밴 — 블루: {', '.join(b_bans) or '없음'}  |  "
                                    f"레드: {', '.join(r_bans) or '없음'}"
                                )

                            summary_html = ai_summary_html(match, admin_names)
                            if summary_html:
                                st.markdown(summary_html, unsafe_allow_html=True)
                            show_ai_flash(mid)

                            st.markdown("---")
                            btn_edit, btn_del, btn_ai, _ = st.columns([1, 1, 1.6, 1.4])
                            with btn_ai:
                                ai_label = "🤖 AI 요약 다시 만들기" if match.get("ai_summary") else "🤖 AI 요약 만들기"
                                if ai_on and can_summarize(match) and st.button(ai_label, key=f"ai_sum_{mid}"):
                                    with st.spinner("🤖 Gemini가 경기 요약을 쓰는 중..."):
                                        s_ok, why = generate_and_save_summary(match)
                                    st.session_state["ai_flash"] = {
                                        "where": mid, "kind": "success" if s_ok else "warning",
                                        "msg": "AI 경기 요약을 저장했어요." if s_ok else f"AI 요약을 만들지 못했어요. {why}",
                                    }
                                    st.cache_data.clear()
                                    st.rerun()
                            with btn_edit:
                                if st.button("✏️ 수정", key=f"edit_btn_{mid}"):
                                    st.session_state.editing_match = mid
                                    st.rerun()
                            with btn_del:
                                if st.button("🗑️ 삭제", key=f"del_match_{mid}"):
                                    with st.spinner("삭제 중..."):
                                        ok = delete_match(match)
                                    if ok:
                                        st.success("삭제 완료!")
                                        st.cache_data.clear()
                                        st.rerun()
                                    else:
                                        st.error("삭제 중 오류가 발생했습니다.")

                        # ── 수정 폼 ───────────────────────────────────
                        else:
                            st.markdown("#### ✏️ 경기 수정")
                            new_winner = st.radio(
                                "승리팀",
                                ["블루팀", "레드팀"],
                                index=0 if match["winner"] == "blue" else 1,
                                horizontal=True,
                                key=f"edit_winner_{mid}",
                            )
                            new_winner_key = "blue" if new_winner == "블루팀" else "red"

                            new_blue, new_red = [], []
                            for side_label, team_key, new_list in [
                                ("🔵 블루팀", "blue_team", new_blue),
                                ("🔴 레드팀", "red_team", new_red),
                            ]:
                                st.markdown(f"**{side_label}**")
                                for i, pm in enumerate(match[team_key]):
                                    ec1, ec2, ec3 = st.columns([2, 1, 1.5])
                                    ec1.markdown(f"**{pm['name']}**#{pm.get('tag','')}")
                                    new_pos = ec2.selectbox(
                                        "포지션", POSITIONS,
                                        index=POSITIONS.index(pm.get("position", "TOP")),
                                        format_func=lambda x: POSITION_KR[x],
                                        key=f"edit_{mid}_{team_key}_pos_{i}",
                                        label_visibility="collapsed",
                                    )
                                    cur_champ = pm.get("champion", "")
                                    champ_idx = edit_champ_list.index(cur_champ) if cur_champ in edit_champ_list else 0
                                    new_champ = ec3.selectbox(
                                        "챔피언", edit_champ_list,
                                        index=champ_idx,
                                        format_func=lambda x: x if x else "선택 안 함",
                                        key=f"edit_{mid}_{team_key}_champ_{i}",
                                        label_visibility="collapsed",
                                    )
                                    # KDA / 딜량
                                    cur_s = pm.get("stats", {})
                                    kc1, kc2, kc3, kc4, _ = st.columns([0.6, 0.6, 0.6, 0.9, 1.7])
                                    new_k = kc1.number_input(
                                        "K", min_value=0, max_value=99,
                                        value=cur_s.get("kills", 0),
                                        key=f"edit_{mid}_{team_key}_k_{i}",
                                    )
                                    new_d = kc2.number_input(
                                        "D", min_value=0, max_value=99,
                                        value=cur_s.get("deaths", 0),
                                        key=f"edit_{mid}_{team_key}_d_{i}",
                                    )
                                    new_a = kc3.number_input(
                                        "A", min_value=0, max_value=99,
                                        value=cur_s.get("assists", 0),
                                        key=f"edit_{mid}_{team_key}_a_{i}",
                                    )
                                    new_dmg = kc4.number_input(
                                        "딜량", min_value=0, max_value=200000,
                                        value=cur_s.get("damage", 0),
                                        step=1000,
                                        key=f"edit_{mid}_{team_key}_dmg_{i}",
                                    )
                                    new_stats = {
                                        "kills": new_k, "deaths": new_d,
                                        "assists": new_a, "damage": new_dmg,
                                    }
                                    has_stats = any(v > 0 for v in new_stats.values())
                                    had_stats = bool(cur_s)
                                    entry = {**pm, "position": new_pos, "champion": new_champ}
                                    if has_stats or had_stats:
                                        # CS·골드·시야 등 세부 지표는 유지하고 KDA/딜량만 갱신
                                        entry["stats"] = {**cur_s, **new_stats}
                                    new_list.append(entry)

                            # 밴 수정
                            st.markdown("**🚫 밴**")
                            cur_bans = match.get("bans", {"blue": [], "red": []})
                            eb1, eb2 = st.columns(2)
                            new_b_bans, new_r_bans = [], []
                            with eb1:
                                st.caption("블루 밴")
                                for i in range(5):
                                    cur = cur_bans.get("blue", [""] * 5)
                                    cur_val = cur[i] if i < len(cur) else ""
                                    idx = edit_champ_list.index(cur_val) if cur_val in edit_champ_list else 0
                                    new_b_bans.append(st.selectbox(
                                        f"블루 밴 {i+1}", edit_champ_list, index=idx,
                                        format_func=lambda x: x if x else "선택 안 함",
                                        key=f"edit_{mid}_bban_{i}",
                                        label_visibility="collapsed",
                                    ))
                            with eb2:
                                st.caption("레드 밴")
                                for i in range(5):
                                    cur = cur_bans.get("red", [""] * 5)
                                    cur_val = cur[i] if i < len(cur) else ""
                                    idx = edit_champ_list.index(cur_val) if cur_val in edit_champ_list else 0
                                    new_r_bans.append(st.selectbox(
                                        f"레드 밴 {i+1}", edit_champ_list, index=idx,
                                        format_func=lambda x: x if x else "선택 안 함",
                                        key=f"edit_{mid}_rban_{i}",
                                        label_visibility="collapsed",
                                    ))

                            st.markdown("---")
                            save_col, cancel_col, _ = st.columns([1, 1, 3])
                            with save_col:
                                if st.button("💾 저장", type="primary", key=f"edit_save_{mid}"):
                                    new_match = {
                                        # 예전 AI 요약은 수정 전 내용이라 빼고, 저장 후 다시 만든다
                                        **{k: v for k, v in match.items() if k != "ai_summary"},
                                        "winner": new_winner_key,
                                        "blue_team": new_blue,
                                        "red_team":  new_red,
                                        "bans": {
                                            "blue": [b for b in new_b_bans if b],
                                            "red":  [b for b in new_r_bans if b],
                                        },
                                    }
                                    with st.spinner("수정 중..."):
                                        ok = update_match(match, new_match)
                                    if ok:
                                        st.success("수정 완료!")
                                        st.session_state.editing_match = None
                                        st.cache_data.clear()
                                        if ai_on and can_summarize(new_match):
                                            with st.spinner("🤖 수정한 내용으로 AI 경기 요약을 다시 쓰는 중..."):
                                                s_ok, why = generate_and_save_summary(new_match)
                                            if not s_ok:
                                                st.session_state["ai_flash"] = {
                                                    "where": mid, "kind": "warning",
                                                    "msg": f"경기는 수정했지만 AI 요약은 다시 만들지 못했어요. {why}",
                                                }
                                            st.cache_data.clear()
                                        st.rerun()
                                    else:
                                        st.error("수정 중 오류가 발생했습니다.")
                            with cancel_col:
                                if st.button("취소", key=f"edit_cancel_{mid}"):
                                    st.session_state.editing_match = None
                                    st.rerun()

        # ── 플레이어 관리 (MMR 수정 / 삭제) ─────────────────────────
        with admin_tab3:
            st.markdown("등록된 플레이어를 관리합니다.")

            # ── 경기 기록 기준 전적 점검·재계산 ──
            with st.expander("🧮 전적 점검: 플레이어 전적이 경기 기록과 맞는지 확인", expanded=False):
                st.caption(
                    "플레이어 목록·리더보드의 승패와 포지션별 통계를 경기 기록과 비교해요. "
                    "다르면 경기 기록을 기준으로 다시 계산할 수 있어요. (MMR은 바꾸지 않아요)"
                )
                _chk_players, _chk_changes = rebuild_inhouse_stats(get_players_cached(), get_matches_cached())
                if not _chk_changes:
                    st.success("✅ 모든 플레이어의 전적이 경기 기록과 일치해요.")
                else:
                    st.warning(f"경기 기록과 다른 플레이어가 {len(_chk_changes)}명 있어요.")
                    st.dataframe(
                        [{
                            "플레이어": f"{p['name']}#{p.get('tag', '')}",
                            "현재 전적": f"{o.get('win', 0)}승 {o.get('loss', 0)}패",
                            "경기 기록 기준": f"{n['win']}승 {n['loss']}패",
                        } for p, o, n in _chk_changes],
                        hide_index=True, use_container_width=True,
                    )
                    if st.button("경기 기록 기준으로 전적 맞추기", key="rebuild_stats_btn"):
                        with st.spinner("다시 계산하는 중..."):
                            _fresh, _changes = rebuild_inhouse_stats(load_players(), load_matches())
                            ok = bool(_fresh) and (not _changes or save_players(
                                _fresh, commit_message=f"fix: rebuild inhouse stats from matches ({len(_changes)} players)"))
                        if ok:
                            st.success(f"✅ {len(_changes)}명의 전적을 경기 기록에 맞췄어요.")
                            st.cache_data.clear()
                            st.rerun()
                        else:
                            st.error("저장 중 오류가 발생했습니다.")


            c_sync, c_recalc, c_elo = st.columns([2, 2, 2])
            with c_recalc:
                if st.button("⚡ MMR 전체 재계산 (600배율)", use_container_width=True):
                    recalc_players = load_players()
                    if not recalc_players:
                        st.warning("플레이어가 없습니다.")
                    else:
                        for p in recalc_players:
                            s = p.get("inhouse_stats", {})
                            w = s.get("win", 0)
                            l = s.get("loss", 0)
                            t = w + l
                            solo_mmr = p.get("solo_mmr", calculate_mmr(
                                p.get("solo_tier", "UNRANKED"),
                                p.get("solo_rank", ""), p.get("solo_lp", 0), 0, 0,
                            ))
                            p["mmr"] = max(0, solo_mmr + p.get("inhouse_delta", 0))
                        if save_players(recalc_players, commit_message="update: recalculate all MMR with 600x multiplier"):
                            st.success(f"✅ {len(recalc_players)}명 MMR 재계산 완료!")
                            st.cache_data.clear()
                            st.rerun()
                        else:
                            st.error("저장 중 오류가 발생했습니다.")
            with c_elo:
                if st.button("🎯 ELO 전체 재계산", use_container_width=True,
                             help="전체 매치 기록을 처음부터 ELO로 재시뮬레이션합니다. "
                                  "경기 상세에 표시되는 경기별 MMR 변동도 다시 계산한 값으로 바뀝니다"):
                    with st.spinner("ELO 재계산 중..."):
                        ok = recalculate_all_elo()
                    if ok:
                        st.success("✅ ELO 재계산 완료!")
                        st.cache_data.clear()
                        st.rerun()
                    else:
                        st.error("저장 중 오류가 발생했습니다.")
            with c_sync:
                if st.button("🔄 플레이어 티어 전체 동기화", use_container_width=True):
                    mgmt_players = load_players()
                    if not mgmt_players:
                        st.warning("동기화할 플레이어가 없습니다.")
                    else:
                        success_count = 0
                        error_count = 0
                        progress_bar = st.progress(0)
                        status_text = st.empty()
                        
                        for idx, p in enumerate(mgmt_players):
                            status_text.text(f"동기화 중... {p['name']} ({idx+1}/{len(mgmt_players)})")
                            # 닉네임/태그 갱신
                            account_res = get_account_by_puuid(p["puuid"])
                            if "error" not in account_res:
                                new_name = account_res.get("gameName", p["name"])
                                new_tag  = account_res.get("tagLine",  p["tag"])
                                if new_name != p["name"] or new_tag != p.get("tag", ""):
                                    p["name"] = new_name
                                    p["tag"]  = new_tag
                            # 티어 갱신
                            league_res = get_league_entries_by_puuid(p["puuid"])
                            if "error" not in league_res:
                                solo = league_res.get("solo")
                                flex = league_res.get("flex")
                                if solo and solo["tier"] != "UNRANKED":
                                    target_league = solo
                                elif flex and flex["tier"] != "UNRANKED":
                                    target_league = flex
                                else:
                                    target_league = {"tier": "UNRANKED", "rank": "", "lp": 0}

                                p["solo_tier"] = target_league["tier"]
                                p["solo_rank"] = target_league["rank"]
                                p["solo_lp"] = target_league["lp"]
                                p["solo_mmr"] = calculate_mmr(p["solo_tier"], p["solo_rank"], p["solo_lp"])

                                stats = p.get("inhouse_stats", {})
                                win = stats.get("win", 0)
                                loss = stats.get("loss", 0)
                                total = win + loss
                                p["mmr"] = max(0, p["solo_mmr"] + p.get("inhouse_delta", 0))

                                success_count += 1
                                time.sleep(0.1)  # API Rate Limit (최소한의 간격)
                            else:
                                error_count += 1

                            progress_bar.progress((idx + 1) / len(mgmt_players))
                        
                        status_text.text("데이터를 GitHub에 최종 저장하는 중...")
                        if save_players(mgmt_players, commit_message=f"update: sync {success_count} players from Riot API"):
                            st.success(f"동기화 완료! (성공: {success_count}명, 실패: {error_count}명)")
                            st.cache_data.clear()
                            time.sleep(1)
                            st.rerun()
                        else:
                            st.error("저장 중 오류가 발생했습니다.")
            
            st.markdown("---")
            
            mgmt_players = load_players()

            if not mgmt_players:
                st.info("등록된 플레이어가 없습니다.")
            else:
                for player in mgmt_players:
                    puuid = player["puuid"]
                    stats = player.get("inhouse_stats", {})
                    win = stats.get("win", 0)
                    loss = stats.get("loss", 0)
                    tier_key = f"mmr_tier_{puuid}"
                    num_key  = f"mmr_num_{puuid}"

                    # 처음 렌더링 시 현재 MMR로 number_input 초기화
                    if num_key not in st.session_state:
                        st.session_state[num_key] = player.get("mmr", 800)

                    # 요약 행
                    c1, c2, c3, c4 = st.columns([2.5, 2, 1.5, 1])
                    c1.markdown(f"**{player['name']}**#{player.get('tag', '')}")
                    c2.markdown(
                        f"{tier_emoji(player['solo_tier'])} "
                        f"{tier_label(player['solo_tier'], player.get('solo_rank',''), player.get('solo_lp',0))}"
                    )
                    c3.markdown(f"{win}승 {loss}패 / MMR **{player.get('mmr',0):,}**")
                    with c4:
                        if st.button("삭제", key=f"del_p_{puuid}"):
                            with st.spinner("삭제 중..."):
                                ok = delete_player(puuid)
                            if ok:
                                st.success(f"{player['name']} 삭제 완료!")
                                st.cache_data.clear()
                                st.rerun()
                            else:
                                st.error("삭제 실패")

                    # MMR 수동 수정 expander
                    with st.expander(f"⚙️ {player['name']} MMR 수동 수정"):
                        st.caption(
                            "솔로/자유 랭크가 모두 없는 경우 이전 시즌 기준 티어를 선택해 MMR을 설정하세요."
                        )

                        # 현재 플레이어 tier+rank 기반 기본 인덱스
                        cur_tier = player.get("solo_tier", "SILVER")
                        cur_rank = player.get("solo_rank", "II")
                        default_idx = _TIER_RANK_INDEX.get(
                            (cur_tier, cur_rank),
                            _TIER_RANK_INDEX.get((cur_tier, ""), 10),  # 마스터+ fallback
                        )

                        def _on_tier_rank_change(tk=tier_key, nk=num_key):
                            idx = st.session_state[tk]
                            st.session_state[nk] = TIER_RANK_OPTIONS[idx][3]

                        st.selectbox(
                            "기준 티어 / 랭크",
                            options=range(len(TIER_RANK_OPTIONS)),
                            index=default_idx,
                            format_func=lambda i: (
                                f"{tier_emoji(TIER_RANK_OPTIONS[i][1])} "
                                f"{TIER_RANK_OPTIONS[i][0]}"
                                f"  —  MMR {TIER_RANK_OPTIONS[i][3]:,}"
                            ),
                            key=tier_key,
                            on_change=_on_tier_rank_change,
                        )

                        new_mmr = st.number_input(
                            "적용할 MMR (직접 조정 가능)",
                            min_value=0,
                            max_value=6000,
                            step=50,
                            key=num_key,
                        )

                        if st.button("💾 MMR 저장", key=f"mmr_save_{puuid}", type="primary"):
                            all_players = load_players()
                            for p in all_players:
                                if p["puuid"] == puuid:
                                    p["solo_mmr"] = int(new_mmr)
                                    # 내전 보정치 재적용하여 최종 mmr 계산
                                    s = p.get("inhouse_stats", {})
                                    w = s.get("win", 0)
                                    l = s.get("loss", 0)
                                    t = w + l
                                    p["mmr"] = max(0, int(new_mmr) + p.get("inhouse_delta", 0))
                                    break
                            ok = save_players(
                                all_players,
                                commit_message=f"update: manual solo_mmr {player['name']} → {int(new_mmr)}",
                            )
                            if ok:
                                adj_msg = f" (내전 보정 적용 시 최종 {max(0, int(new_mmr) + (int((w/t-0.5)*300) if t >= 5 else 0)):,})" if t >= 5 else ""
                                st.success(f"솔랭 MMR {int(new_mmr):,} 저장 완료!{adj_msg}")
                                st.cache_data.clear()
                            else:
                                st.error("저장 실패")

                    # 닉네임/태그 변경 expander
                    with st.expander(f"✏️ {player['name']} 닉네임 변경"):
                        st.caption(
                            "플레이어가 Riot 닉네임을 변경한 경우 새 Riot ID를 입력하세요. "
                            "PUUID가 일치하면 기존 전적이 그대로 이어집니다."
                        )
                        new_riot_id = st.text_input(
                            "새 Riot ID",
                            placeholder="NewName#KR1",
                            key=f"new_rid_{puuid}",
                        )
                        if st.button("🔍 확인 및 변경", key=f"rename_{puuid}", type="primary"):
                            if not new_riot_id or "#" not in new_riot_id:
                                st.error("닉네임#태그 형식으로 입력해주세요. (예: NewName#KR1)")
                            else:
                                new_name_part, new_tag_part = new_riot_id.rsplit("#", 1)
                                with st.spinner("Riot API 조회 중..."):
                                    from riot_api import get_puuid as _get_puuid
                                    acc = _get_puuid(new_name_part.strip(), new_tag_part.strip())
                                if "error" in acc:
                                    st.error(acc["error"])
                                elif acc["puuid"] != puuid:
                                    st.error(
                                        "⚠️ PUUID가 일치하지 않습니다. 다른 계정입니다. "
                                        "같은 계정의 변경된 닉네임인지 확인해주세요."
                                    )
                                else:
                                    all_players = load_players()
                                    for p in all_players:
                                        if p["puuid"] == puuid:
                                            old_display = f"{p['name']}#{p.get('tag','')}"
                                            p["name"] = acc["gameName"]
                                            p["tag"]  = acc["tagLine"]
                                            break
                                    ok = save_players(
                                        all_players,
                                        commit_message=(
                                            f"update: rename {old_display} → "
                                            f"{acc['gameName']}#{acc['tagLine']}"
                                        ),
                                    )
                                    if ok:
                                        st.success(
                                            f"✅ {old_display} → "
                                            f"**{acc['gameName']}#{acc['tagLine']}** 변경 완료!"
                                        )
                                        st.cache_data.clear()
                                        st.rerun()
                                    else:
                                        st.error("저장 실패")


# ══════════════════════════════════════════════════════════════════
# TAB 4: 리더보드
# ══════════════════════════════════════════════════════════════════
with tab4:
    import pandas as pd

    lb_players = get_players_cached()

    if not lb_players:
        st.info("등록된 플레이어가 없습니다.")
    else:
        # ── 전체 통계 요약 배너 ───────────────────────────────────
        total_games_all = sum(
            (p.get("inhouse_stats", {}).get("win", 0) + p.get("inhouse_stats", {}).get("loss", 0))
            for p in lb_players
        ) // 10  # 경기 수 = 총 참여 합산 / 10

        players_with_games = [
            p for p in lb_players
            if (p.get("inhouse_stats", {}).get("win", 0) + p.get("inhouse_stats", {}).get("loss", 0)) > 0
        ]

        # 승률왕 (최소 10판)
        qualified = [
            p for p in lb_players
            if (p.get("inhouse_stats", {}).get("win", 0) + p.get("inhouse_stats", {}).get("loss", 0)) >= 10
        ]
        wr_king = max(
            qualified,
            key=lambda p: p["inhouse_stats"]["win"] / (p["inhouse_stats"]["win"] + p["inhouse_stats"]["loss"]),
        ) if qualified else None

        # 최다 경기
        most_played = max(
            players_with_games,
            key=lambda p: p["inhouse_stats"].get("win", 0) + p["inhouse_stats"].get("loss", 0),
        ) if players_with_games else None

        # 최다 승
        most_wins = max(
            players_with_games,
            key=lambda p: p["inhouse_stats"].get("win", 0),
        ) if players_with_games else None

        # 요약 카드 3열
        sc1, sc2, sc3 = st.columns(3)
        card_style = (
            "background:#F8FAFC; border:1px solid #E2E8F0; border-radius:10px;"
            "padding:1rem 1.2rem; text-align:center;"
        )
        with sc1:
            st.markdown(
                f"<div style='{card_style}'>"
                f"<div style='font-size:0.72rem;color:#64748B;letter-spacing:2px;'>TOTAL MATCHES</div>"
                f"<div style='font-size:2rem;font-weight:700;color:#1E293B;'>{total_games_all}</div>"
                f"<div style='font-size:0.72rem;color:#94A3B8;'>누적 내전 경기 수</div>"
                f"</div>",
                unsafe_allow_html=True,
            )
        with sc2:
            if wr_king:
                wr_val = wr_king["inhouse_stats"]["win"] / (
                    wr_king["inhouse_stats"]["win"] + wr_king["inhouse_stats"]["loss"]
                ) * 100
                sc2.markdown(
                    f"<div style='{card_style}'>"
                    f"<div style='font-size:0.72rem;color:#64748B;letter-spacing:2px;'>WIN RATE KING</div>"
                    f"<div style='font-size:1.5rem;font-weight:700;color:#1E293B;'>{wr_king['name']}</div>"
                    f"<div style='font-size:0.85rem;color:#3B82F6;font-weight:600;'>{wr_val:.1f}% 승률</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            else:
                sc2.markdown(
                    f"<div style='{card_style}'>"
                    f"<div style='font-size:0.72rem;color:#64748B;letter-spacing:2px;'>WIN RATE KING</div>"
                    f"<div style='font-size:1.2rem;color:#94A3B8;'>10판 이상 필요</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
        with sc3:
            if most_played:
                mp_total = most_played["inhouse_stats"].get("win", 0) + most_played["inhouse_stats"].get("loss", 0)
                sc3.markdown(
                    f"<div style='{card_style}'>"
                    f"<div style='font-size:0.72rem;color:#64748B;letter-spacing:2px;'>MOST ACTIVE</div>"
                    f"<div style='font-size:1.5rem;font-weight:700;color:#1E293B;'>{most_played['name']}</div>"
                    f"<div style='font-size:0.85rem;color:#10B981;font-weight:600;'>{mp_total}판 참여</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            else:
                sc3.markdown(
                    f"<div style='{card_style}'>"
                    f"<div style='font-size:0.72rem;color:#64748B;letter-spacing:2px;'>MOST ACTIVE</div>"
                    f"<div style='font-size:1.2rem;color:#94A3B8;'>-</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

        st.markdown("<br>", unsafe_allow_html=True)

        # ── 배지 ─────────────────────────────────────────────────
        def _get_badges(player: dict) -> list[str]:
            badges = []
            stats = player.get("inhouse_stats", {})
            win = stats.get("win", 0)
            loss = stats.get("loss", 0)
            total = win + loss
            if total == 0:
                return badges
            wr = win / total
            if total >= 5 and wr >= 0.70:
                badges.append("🔥 승률왕")
            if total >= 30:
                badges.append("⚔️ 베테랑")
            if total >= 60:
                badges.append("👑 레전드")
            if win >= 20:
                badges.append("🏆 20승 달성")
            # 포지션 장인: 한 포지션에 70% 이상 집중
            positions = stats.get("positions", {})
            if total >= 5:
                for pos, cnt in positions.items():
                    if cnt / total >= 0.70:
                        badges.append(f"🎯 {POSITION_KR.get(pos, pos)} 장인")
            return badges

        # ── 종합 순위표 ───────────────────────────────────────────
        st.caption("※ 기본적으로 10판 이상 플레이한 플레이어만 표시됩니다. 최소 경기 수를 조정해 변경할 수 있습니다.")
        lb_sort_col, lb_min_col, _ = st.columns([2, 2, 3])
        with lb_sort_col:
            lb_sort = st.selectbox(
                "정렬 기준",
                ["승률 높은순", "총 승수 많은순", "총 경기 많은순", "내전 MMR 높은순"],
                key="lb_sort",
            )
        with lb_min_col:
            min_games = st.number_input(
                "최소 경기 수",
                min_value=0, max_value=50, value=10, step=1,
                key="lb_min_games",
                help="이 판 수 이상 플레이한 플레이어만 표시",
            )

        rows = []
        for p in lb_players:
            stats = p.get("inhouse_stats", {})
            win = stats.get("win", 0)
            loss = stats.get("loss", 0)
            total = win + loss
            if total < min_games:
                continue
            wr = win / total if total > 0 else 0.0
            solo_mmr = p.get("solo_mmr", p.get("mmr", 0))
            final_mmr = p.get("mmr", solo_mmr)
            most_pos = get_most_played_position(p)
            badges = _get_badges(p)
            rows.append({
                "_win": win, "_total": total, "_wr": wr, "_mmr": final_mmr,
                "닉네임": f"{p['name']}#{p.get('tag', '')}",
                "티어": f"{tier_emoji(p['solo_tier'])} {tier_label(p['solo_tier'], p.get('solo_rank',''), p.get('solo_lp',0))}",
                "내전 MMR": f"{final_mmr:,}",
                "전적": f"{win}승 {loss}패",
                "승률": f"{wr*100:.1f}%" if total > 0 else "-",
                "모스트 포지션": POSITION_KR.get(most_pos, most_pos) if most_pos else "-",
                "_badges": badges,
                "_player": p,
            })

        if not rows:
            st.info(f"{min_games}판 이상 플레이한 플레이어가 없습니다.")
        else:
            sort_key_map = {
                "승률 높은순": lambda r: -r["_wr"],
                "총 승수 많은순": lambda r: -r["_win"],
                "총 경기 많은순": lambda r: -r["_total"],
                "내전 MMR 높은순": lambda r: -r["_mmr"],
            }
            rows.sort(key=sort_key_map[lb_sort])

            # 닉네임을 클릭 가능한 버튼으로 만들기 위해 HTML 테이블 대신 컬럼 행으로 렌더링
            # 컬럼 비율: 순위 / 닉네임 / 티어 / 내전 MMR / 전적 / 승률 / 포지션 / 배지
            LB_COL_RATIOS = [0.7, 2.4, 2.0, 1.1, 1.1, 0.9, 0.9, 2.9]
            nth_css = "\n".join(
                f".st-key-lb_table [data-testid='stHorizontalBlock'] > div:nth-child({idx + 1})"
                f" {{ flex: {ratio} 1 0 !important; min-width: 0 !important; }}"
                for idx, ratio in enumerate(LB_COL_RATIOS)
            )
            st.markdown(
                f"""
<style>
.st-key-lb_table {{
    overflow-x: auto; gap: 0 !important;
    border: 1px solid #E2E8F0; border-radius: 8px; background: #FFFFFF;
}}
.st-key-lb_table [data-testid="stVerticalBlock"] {{ gap: 0 !important; }}
.st-key-lb_table [data-testid="stVerticalBlockBorderWrapper"] {{
    border: none !important; padding: 0 !important; box-shadow: none !important;
    background: transparent !important; border-radius: 0 !important;
}}
.st-key-lb_table [data-testid="stHorizontalBlock"] {{
    flex-wrap: nowrap !important; min-width: 1000px; gap: 0.5rem !important;
    align-items: center; padding: 0.3rem 0.6rem; border-bottom: 1px solid #F1F5F9;
}}
{nth_css}
.st-key-lb_table [data-testid="stColumn"] {{ align-self: stretch; }}
.st-key-lb_table [data-testid="stColumn"] > [data-testid="stVerticalBlock"] {{
    justify-content: center; height: 100%;
}}
.st-key-lb_table [data-testid="stElementContainer"] {{ margin: 0 !important; }}
.st-key-lb_table [data-testid="stMarkdownContainer"] {{ margin-bottom: 0 !important; }}
[class*="st-key-lb_row_even"] [data-testid="stHorizontalBlock"] {{ background: #FAFBFF; }}
.st-key-lb_table_head [data-testid="stHorizontalBlock"] {{
    background: #F1F5F9; border-bottom: 2px solid #CBD5E1;
}}
/* 닉네임 버튼: 버튼 모양 없이 굵은 글씨만 표시 */
.st-key-lb_table [data-testid="stButton"] button {{
    background: transparent !important; border: none !important; box-shadow: none !important;
    padding: 0 !important; margin: 0 !important; min-height: 0 !important; height: auto !important;
    line-height: 1.4 !important; justify-content: flex-start; text-align: left;
    color: #1E293B !important; cursor: pointer;
}}
.st-key-lb_table [data-testid="stButton"] button p {{
    font-size: 0.81rem !important; font-weight: 700 !important; color: #1E293B !important;
    margin: 0 !important; line-height: 1.4 !important;
}}
.st-key-lb_table [data-testid="stButton"] button:hover p {{ text-decoration: underline; }}
.st-key-lb_table [data-testid="stButton"] button:focus,
.st-key-lb_table [data-testid="stButton"] button:active {{
    background: transparent !important; box-shadow: none !important; outline: none !important;
}}
</style>
""",
                unsafe_allow_html=True,
            )

            def _lb_cell(text: str, extra_style: str = "") -> str:
                return (
                    f"<div style='font-size:0.81rem;white-space:nowrap;overflow:hidden;"
                    f"text-overflow:ellipsis;{extra_style}'>{text}</div>"
                )

            def _md_escape(text: str) -> str:
                """버튼 라벨이 마크다운으로 해석되지 않도록 특수문자 이스케이프"""
                for ch in "\\`*_[]~<>":
                    text = text.replace(ch, "\\" + ch)
                return text

            st.caption("💡 닉네임을 클릭하면 플레이어 상세 정보를 볼 수 있습니다.")
            lb_clicked_player = None
            with st.container(key="lb_table"):
                with st.container(key="lb_table_head"):
                    head_style = "font-size:0.73rem;font-weight:700;color:#475569;"
                    for col, label, align in zip(
                        st.columns(LB_COL_RATIOS),
                        ["순위", "닉네임", "티어", "내전 MMR", "전적", "승률", "포지션", "배지"],
                        ["left", "left", "left", "right", "center", "center", "center", "left"],
                    ):
                        col.markdown(
                            _lb_cell(label, f"{head_style}text-align:{align};"),
                            unsafe_allow_html=True,
                        )

                for i, row in enumerate(rows):
                    medal = ["🥇", "🥈", "🥉"][i] if i < 3 else f"{i+1}위"
                    wr_color = "#10B981" if row["_wr"] >= 0.6 else "#EF4444" if row["_wr"] < 0.4 else "#334155"
                    badge_list = row["_badges"]
                    if badge_list:
                        badge_html = " ".join(
                            f"<span style='display:inline-block;background:#F1F5F9;color:#334155;"
                            f"border:1px solid #E2E8F0;border-radius:4px;padding:1px 6px;"
                            f"font-size:0.7rem;font-weight:600;white-space:nowrap;"
                            f"margin-right:3px;'>{b}</span>"
                            for b in badge_list
                        )
                    else:
                        badge_html = "<span style='color:#CBD5E1;'>-</span>"

                    row_key = f"lb_row_{'even' if i % 2 == 0 else 'odd'}_{i}"
                    with st.container(key=row_key):
                        c_rank, c_name, c_tier, c_mmr, c_rec, c_wr, c_pos, c_badge = st.columns(LB_COL_RATIOS)
                        c_rank.markdown(_lb_cell(medal, "font-weight:700;"), unsafe_allow_html=True)
                        with c_name:
                            if st.button(
                                _md_escape(row["닉네임"]),
                                key=f"lb_open_{row['_player']['puuid']}",
                                type="tertiary",
                            ):
                                lb_clicked_player = row["_player"]
                        c_tier.markdown(_lb_cell(row["티어"]), unsafe_allow_html=True)
                        c_mmr.markdown(
                            _lb_cell(row["내전 MMR"], "text-align:right;font-weight:700;"),
                            unsafe_allow_html=True,
                        )
                        c_rec.markdown(
                            _lb_cell(row["전적"], "text-align:center;color:#475569;"),
                            unsafe_allow_html=True,
                        )
                        c_wr.markdown(
                            _lb_cell(row["승률"], f"text-align:center;font-weight:700;color:{wr_color};"),
                            unsafe_allow_html=True,
                        )
                        c_pos.markdown(
                            _lb_cell(row["모스트 포지션"], "text-align:center;color:#64748B;"),
                            unsafe_allow_html=True,
                        )
                        c_badge.markdown(
                            f"<div style='font-size:0.81rem;white-space:nowrap;'>{badge_html}</div>",
                            unsafe_allow_html=True,
                        )

            if lb_clicked_player is not None:
                show_player_detail_dialog(lb_clicked_player)

        st.markdown("---")

        # ── 챔피언 통계 ──────────────────────────────────────────
        st.markdown("---")
        st.subheader("챔피언 통계")
        lb_all_matches = get_matches_cached()
        lb_url_map_stat = get_champion_url_map()

        # 닉네임 변경 대응: 매치 기록의 이름 대신 PUUID 기준으로 집계하고 현재 닉네임으로 표시
        lb_name_by_puuid = build_name_by_puuid(lb_all_matches, lb_players)

        def _lb_pid(pi: dict) -> str:
            """매치 참가자 식별키 (PUUID 우선, 없으면 이름)"""
            return pi.get("puuid") or pi.get("name", "")

        def _lb_disp(pid: str) -> str:
            """식별키 → 현재 닉네임"""
            return lb_name_by_puuid.get(pid, pid)

        # 집계
        ban_counter: dict[str, int] = {}
        play_counter: dict[str, int] = {}
        for m in lb_all_matches:
            for side in ["blue", "red"]:
                for b in m.get("bans", {}).get(side, []):
                    if b:
                        ban_counter[b] = ban_counter.get(b, 0) + 1
                for pi in m.get(f"{side}_team", []):
                    c = pi.get("champion", "")
                    if c:
                        play_counter[c] = play_counter.get(c, 0) + 1

        top10_ban  = sorted(ban_counter.items(),  key=lambda x: -x[1])[:10]
        top10_play = sorted(play_counter.items(), key=lambda x: -x[1])[:10]

        _MEDALS = ["🥇", "🥈", "🥉", "4위", "5위", "6위", "7위", "8위", "9위", "10위"]

        def _champ_row_html(rank_i: int, champ: str, cnt: int) -> str:
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            img_url = lb_url_map_stat.get(champ, "")
            img_html = (
                f"<img src='{img_url}' width='30' height='30' "
                f"style='border-radius:50%;border:2px solid #E2E8F0;"
                f"vertical-align:middle;margin-right:7px;'>"
                if img_url else
                f"<span style='display:inline-block;width:30px;height:30px;"
                f"border-radius:50%;background:#F1F5F9;border:2px solid #E2E8F0;"
                f"vertical-align:middle;margin-right:7px;text-align:center;"
                f"line-height:30px;font-size:0.7rem;color:#94A3B8;'>?</span>"
            )
            return (
                f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                f"border-bottom:1px solid #F1F5F9;'>"
                f"{img_html}"
                f"<span style='font-weight:700;font-size:0.88rem;color:#1E293B;flex:1;'>"
                f"{medal} {champ}</span>"
                f"<span style='font-size:0.82rem;color:#64748B;'>{cnt}회</span>"
                f"</div>"
            )

        def _champ_rank_html(items: list[tuple[str, int]], label: str) -> None:
            st.markdown(f"**{label}**")
            if not items:
                st.caption("데이터 없음")
                return
            top5 = items[:5]
            rest = items[5:]
            for rank_i, (champ, cnt) in enumerate(top5):
                st.markdown(_champ_row_html(rank_i, champ, cnt), unsafe_allow_html=True)
            if rest:
                with st.expander("6~10위 더 보기"):
                    for rank_i, (champ, cnt) in enumerate(rest, start=5):
                        st.markdown(_champ_row_html(rank_i, champ, cnt), unsafe_allow_html=True)

        stat_col1, stat_col2 = st.columns(2)
        with stat_col1:
            _champ_rank_html(top10_ban,  "🚫 가장 많이 밴된 챔피언 TOP 10")
        with stat_col2:
            _champ_rank_html(top10_play, "⚔️ 가장 많이 플레이한 챔피언 TOP 10")

        # ── 챔피언 승률 통계 ──────────────────────────────────────
        st.markdown("---")

        MIN_CHAMP_GAMES = 3  # 최소 게임 수 미만은 통계에서 제외
        champ_record: dict = {}
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                for pi in m.get(f"{side}_team", []):
                    c = pi.get("champion", "")
                    if not c:
                        continue
                    if c not in champ_record:
                        champ_record[c] = {"win": 0, "loss": 0}
                    if is_win:
                        champ_record[c]["win"] += 1
                    else:
                        champ_record[c]["loss"] += 1

        champ_wr_list = [
            (c, d["win"], d["win"] + d["loss"], d["win"] / (d["win"] + d["loss"]))
            for c, d in champ_record.items()
            if d["win"] + d["loss"] >= MIN_CHAMP_GAMES
        ]
        top10_wr_high = sorted(champ_wr_list, key=lambda x: (-x[3], -x[2]))[:10]
        top10_wr_low  = sorted(champ_wr_list, key=lambda x: ( x[3], -x[2]))[:10]

        def _champ_wr_row_html(rank_i: int, champ: str, wins: int, total: int, wr: float) -> str:
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            img_url = lb_url_map_stat.get(champ, "")
            img_html = (
                f"<img src='{img_url}' width='30' height='30' "
                f"style='border-radius:50%;border:2px solid #E2E8F0;"
                f"vertical-align:middle;margin-right:7px;'>"
                if img_url else
                f"<span style='display:inline-block;width:30px;height:30px;"
                f"border-radius:50%;background:#F1F5F9;border:2px solid #E2E8F0;"
                f"vertical-align:middle;margin-right:7px;text-align:center;"
                f"line-height:30px;font-size:0.7rem;color:#94A3B8;'>?</span>"
            )
            wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
            return (
                f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                f"border-bottom:1px solid #F1F5F9;'>"
                f"{img_html}"
                f"<span style='font-weight:700;font-size:0.88rem;color:#1E293B;flex:1;'>"
                f"{medal} {champ}</span>"
                f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;'>{wins}승/{total-wins}패</span>"
                f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};'>{wr*100:.1f}%</span>"
                f"</div>"
            )

        def _champ_wr_rank_html(items, label: str) -> None:
            st.markdown(f"**{label}**")
            if not items:
                st.caption(f"데이터 없음 (최소 {MIN_CHAMP_GAMES}판 이상 필요)")
                return
            top5 = items[:5]
            rest = items[5:]
            for rank_i, (champ, wins, total, wr) in enumerate(top5):
                st.markdown(_champ_wr_row_html(rank_i, champ, wins, total, wr), unsafe_allow_html=True)
            if rest:
                with st.expander("6~10위 더 보기"):
                    for rank_i, (champ, wins, total, wr) in enumerate(rest, start=5):
                        st.markdown(_champ_wr_row_html(rank_i, champ, wins, total, wr), unsafe_allow_html=True)

        # 바텀 조합 데이터 집계 (원딜/서포터 역할 무관, 많이 나온 순)
        bot_record: dict = {}
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                team = m.get(f"{side}_team", [])
                adc = next((pi["champion"] for pi in team
                            if pi.get("position") == "ADC" and pi.get("champion")), None)
                sup = next((pi["champion"] for pi in team
                            if pi.get("position") == "SUP" and pi.get("champion")), None)
                if not adc or not sup:
                    continue
                pair = tuple(sorted([adc, sup]))
                rec = bot_record.setdefault(pair, {"win": 0, "loss": 0})
                if is_win:
                    rec["win"] += 1
                else:
                    rec["loss"] += 1

        bot_freq_list = sorted(
            [
                (a, b, d["win"], d["win"] + d["loss"])
                for (a, b), d in bot_record.items()
            ],
            key=lambda x: -x[3]
        )[:10]

        def _duo_img(url, name):
            if url:
                return (f"<img src='{url}' width='32' height='32' "
                        f"style='border-radius:50%;border:2px solid #E2E8F0;"
                        f"vertical-align:middle;'>")
            return (f"<span style='display:inline-block;width:32px;height:32px;"
                    f"border-radius:50%;background:#F1F5F9;border:2px solid #E2E8F0;"
                    f"vertical-align:middle;text-align:center;line-height:32px;"
                    f"font-size:0.65rem;color:#94A3B8;'>{name[:2]}</span>")

        wr_col1, wr_col2 = st.columns(2)
        with wr_col1:
            _champ_wr_rank_html(top10_wr_high, "📈 승률 높은 챔피언 TOP 10")
            st.caption(f"※ {MIN_CHAMP_GAMES}판 이상 플레이한 챔피언만 집계")
        with wr_col2:
            st.markdown("**🏹💊 바텀에서 많이 나온 챔피언 조합 TOP 10**")
            st.caption("원딜/서포터 역할 무관")
            if not bot_freq_list:
                st.caption("데이터 없음")
            else:
                def _bot_row(rank_i, a, b, wins, total):
                    medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
                    url_a = lb_url_map_stat.get(a, "")
                    url_b = lb_url_map_stat.get(b, "")
                    wr = wins / total if total else 0
                    wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
                    st.markdown(
                        f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                        f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
                        f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{medal}</span>"
                        f"{_duo_img(url_a, a)}"
                        f"<span style='font-size:0.78rem;color:#64748B;margin:0 2px;'>+</span>"
                        f"{_duo_img(url_b, b)}"
                        f"<div style='flex:1;margin-left:6px;'>"
                        f"<span style='font-weight:700;font-size:0.85rem;'>{a}</span>"
                        f"<span style='font-size:0.78rem;color:#94A3B8;'> + {b}</span>"
                        f"</div>"
                        f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;'>"
                        f"<span style='font-weight:800;color:#334155;'>{total}판</span> {wins}승</span>"
                        f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};'>"
                        f"{wr*100:.1f}%</span>"
                        f"</div>",
                        unsafe_allow_html=True
                    )
                for rank_i, row in enumerate(bot_freq_list[:5]):
                    _bot_row(rank_i, *row)
                if len(bot_freq_list) > 5:
                    with st.expander("6~10위 더 보기"):
                        for rank_i, row in enumerate(bot_freq_list[5:], start=5):
                            _bot_row(rank_i, *row)

        # ── 챔피언 2인조 승률 TOP 10 & 플레이어 2인조 승률 TOP 10 ──
        st.markdown("---")
        MIN_CHAMP_PAIR_GAMES = 3
        MIN_PLAYER_PAIR_GAMES = 7

        from itertools import combinations

        champ_pair_record: dict = {}
        player_pair_record: dict = {}
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                team = m.get(f"{side}_team", [])
                champs  = [pi.get("champion", "") for pi in team if pi.get("champion")]
                players = [_lb_pid(pi) for pi in team if _lb_pid(pi)]
                for a, b in combinations(sorted(champs), 2):
                    key = (a, b)
                    rec = champ_pair_record.setdefault(key, {"win": 0, "loss": 0})
                    if is_win:
                        rec["win"] += 1
                    else:
                        rec["loss"] += 1
                for a, b in combinations(sorted(players), 2):
                    key = (a, b)
                    rec = player_pair_record.setdefault(key, {"win": 0, "loss": 0})
                    if is_win:
                        rec["win"] += 1
                    else:
                        rec["loss"] += 1

        def _pair_wr_list(record, min_games):
            return sorted(
                [
                    (a, b, d["win"], d["win"] + d["loss"],
                     d["win"] / (d["win"] + d["loss"]))
                    for (a, b), d in record.items()
                    if d["win"] + d["loss"] >= min_games
                ],
                key=lambda x: (-x[4], -x[3])
            )[:10]

        top_champ_pairs  = _pair_wr_list(champ_pair_record,  MIN_CHAMP_PAIR_GAMES)
        top_player_pairs = [
            (_lb_disp(a), _lb_disp(b), *rest)
            for a, b, *rest in _pair_wr_list(player_pair_record, MIN_PLAYER_PAIR_GAMES)
        ]

        def _champ_pair_row(rank_i, a, b, wins, total, wr):
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            url_a = lb_url_map_stat.get(a, "")
            url_b = lb_url_map_stat.get(b, "")
            wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
            st.markdown(
                f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
                f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{medal}</span>"
                f"{_duo_img(url_a, a)}"
                f"<span style='font-size:0.78rem;color:#64748B;margin:0 2px;'>+</span>"
                f"{_duo_img(url_b, b)}"
                f"<div style='flex:1;margin-left:6px;'>"
                f"<span style='font-weight:700;font-size:0.85rem;'>{a}</span>"
                f"<span style='font-size:0.78rem;color:#94A3B8;'> + {b}</span>"
                f"</div>"
                f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;'>"
                f"{wins}승 {total-wins}패</span>"
                f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};'>"
                f"{wr*100:.1f}%</span>"
                f"</div>",
                unsafe_allow_html=True
            )

        def _player_pair_row(rank_i, a, b, wins, total, wr):
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
            st.markdown(
                f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
                f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{medal}</span>"
                f"<div style='flex:1;'>"
                f"<span style='font-weight:700;font-size:0.88rem;'>{a}</span>"
                f"<span style='font-size:0.82rem;color:#94A3B8;'> + {b}</span>"
                f"</div>"
                f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;'>"
                f"{wins}승 {total-wins}패</span>"
                f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};'>"
                f"{wr*100:.1f}%</span>"
                f"</div>",
                unsafe_allow_html=True
            )

        pair_col1, pair_col2 = st.columns(2)

        with pair_col1:
            st.markdown("**🤝 함께할 때 승률 높은 챔피언 조합 TOP 10**")
            if not top_champ_pairs:
                st.caption(f"데이터 없음 (최소 {MIN_CHAMP_PAIR_GAMES}판 이상 필요)")
            else:
                for rank_i, row in enumerate(top_champ_pairs[:5]):
                    _champ_pair_row(rank_i, *row)
                if len(top_champ_pairs) > 5:
                    with st.expander("6~10위 더 보기"):
                        for rank_i, row in enumerate(top_champ_pairs[5:], start=5):
                            _champ_pair_row(rank_i, *row)
                st.caption(f"※ {MIN_CHAMP_PAIR_GAMES}판 이상 함께한 조합만 집계")

        with pair_col2:
            st.markdown("**👥 함께할 때 승률 높은 플레이어 조합 TOP 10**")
            if not top_player_pairs:
                st.caption(f"데이터 없음 (최소 {MIN_PLAYER_PAIR_GAMES}판 이상 필요)")
            else:
                for rank_i, row in enumerate(top_player_pairs[:5]):
                    _player_pair_row(rank_i, *row)
                if len(top_player_pairs) > 5:
                    with st.expander("6~10위 더 보기"):
                        for rank_i, row in enumerate(top_player_pairs[5:], start=5):
                            _player_pair_row(rank_i, *row)
                st.caption(f"※ {MIN_PLAYER_PAIR_GAMES}판 이상 함께한 조합만 집계")

        # ── 함께한 판수가 많은 듀오 / 바텀 듀오 TOP 10 ──
        st.markdown("---")

        most_played_player_pairs = sorted(
            [
                (_lb_disp(a), _lb_disp(b), d["win"], d["win"] + d["loss"])
                for (a, b), d in player_pair_record.items()
            ],
            key=lambda x: -x[3]
        )[:10]

        bot_duo_games_record: dict = {}
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                team = m.get(f"{side}_team", [])
                adc_name = next((_lb_pid(pi) for pi in team
                                  if pi.get("position") == "ADC" and _lb_pid(pi)), None)
                sup_name = next((_lb_pid(pi) for pi in team
                                  if pi.get("position") == "SUP" and _lb_pid(pi)), None)
                if not adc_name or not sup_name:
                    continue
                key = tuple(sorted([adc_name, sup_name]))
                rec = bot_duo_games_record.setdefault(key, {"win": 0, "loss": 0})
                if is_win:
                    rec["win"] += 1
                else:
                    rec["loss"] += 1

        most_played_bot_pairs = sorted(
            [
                (_lb_disp(a), _lb_disp(b), d["win"], d["win"] + d["loss"])
                for (a, b), d in bot_duo_games_record.items()
            ],
            key=lambda x: -x[3]
        )[:10]

        def _games_pair_row(rank_i, a, b, wins, total, icon="👥"):
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            wr = wins / total if total else 0
            wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
            st.markdown(
                f"<div style='display:flex;align-items:center;padding:0.3rem 0;"
                f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
                f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{medal}</span>"
                f"<div style='flex:1;'>"
                f"<span style='font-weight:700;font-size:0.88rem;'>{a}</span>"
                f"<span style='font-size:0.78rem;color:#94A3B8;'> {icon} {b}</span>"
                f"</div>"
                f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;'>"
                f"<span style='font-weight:800;color:#334155;'>{total}판</span> {wins}승</span>"
                f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};'>"
                f"{wr*100:.1f}%</span>"
                f"</div>",
                unsafe_allow_html=True
            )

        games_col1, games_col2 = st.columns(2)
        with games_col1:
            st.markdown("**🎮 함께한 판수가 많은 듀오 TOP 10**")
            if not most_played_player_pairs:
                st.caption("데이터 없음")
            else:
                for rank_i, row in enumerate(most_played_player_pairs[:5]):
                    _games_pair_row(rank_i, *row)
                if len(most_played_player_pairs) > 5:
                    with st.expander("6~10위 더 보기"):
                        for rank_i, row in enumerate(most_played_player_pairs[5:], start=5):
                            _games_pair_row(rank_i, *row)

        with games_col2:
            st.markdown("**🏹💊 함께한 판수가 많은 바텀 듀오 TOP 10**")
            st.caption("원딜/서포터 역할 무관")
            if not most_played_bot_pairs:
                st.caption("데이터 없음")
            else:
                for rank_i, row in enumerate(most_played_bot_pairs[:5]):
                    _games_pair_row(rank_i, *row, icon="🏹💊")
                if len(most_played_bot_pairs) > 5:
                    with st.expander("6~10위 더 보기"):
                        for rank_i, row in enumerate(most_played_bot_pairs[5:], start=5):
                            _games_pair_row(rank_i, *row, icon="🏹💊")

        st.markdown("---")
        # ── 미드-정글 챔피언 조합 / 플레이어 조합 승률 TOP 10 (역할 구분) ──
        MIN_MJ_CHAMP_GAMES  = 3
        MIN_MJ_PLAYER_GAMES = 3

        mj_champ_record: dict = {}   # (미드 챔피언, 정글 챔피언) → 승/패
        mj_player_record: dict = {}  # (미드 플레이어 키, 정글 플레이어 키) → 승/패
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                team = m.get(f"{side}_team", [])
                mid = next((pi for pi in team if pi.get("position") == "MID"), None)
                jng = next((pi for pi in team if pi.get("position") == "JNG"), None)
                if not mid or not jng:
                    continue
                pairs = []
                if mid.get("champion") and jng.get("champion"):
                    pairs.append((mj_champ_record, (mid["champion"], jng["champion"])))
                if _lb_pid(mid) and _lb_pid(jng):
                    pairs.append((mj_player_record, (_lb_pid(mid), _lb_pid(jng))))
                for record, key in pairs:
                    rec = record.setdefault(key, {"win": 0, "loss": 0})
                    if is_win:
                        rec["win"] += 1
                    else:
                        rec["loss"] += 1

        top_mj_champ_pairs = _pair_wr_list(mj_champ_record, MIN_MJ_CHAMP_GAMES)
        top_mj_player_pairs = [
            (_lb_disp(a), _lb_disp(b), *rest)
            for a, b, *rest in _pair_wr_list(mj_player_record, MIN_MJ_PLAYER_GAMES)
        ]

        def _mj_role_tag(label: str, color: str, bg: str) -> str:
            return (
                f"<span style='display:inline-block;min-width:34px;text-align:center;"
                f"font-size:0.68rem;font-weight:700;color:{color};background:{bg};"
                f"border-radius:4px;padding:1px 5px;flex-shrink:0;'>{label}</span>"
            )

        _MJ_MID_TAG = _mj_role_tag("미드", "#6D28D9", "#EDE9FE")
        _MJ_JNG_TAG = _mj_role_tag("정글", "#15803D", "#DCFCE7")

        def _mj_champ_img(champ: str) -> str:
            url = lb_url_map_stat.get(champ, "")
            if url:
                return (f"<img src='{url}' width='24' height='24' "
                        f"style='border-radius:50%;border:1px solid #E2E8F0;flex-shrink:0;'>")
            return ("<span style='display:inline-block;width:24px;height:24px;border-radius:50%;"
                    "background:#F1F5F9;border:1px solid #E2E8F0;flex-shrink:0;'></span>")

        def _mj_row(rank_i, mid, jng, wins, total, wr, with_img: bool):
            medal = _MEDALS[rank_i] if rank_i < len(_MEDALS) else f"{rank_i+1}위"
            wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
            mid_img = _mj_champ_img(mid) if with_img else ""
            jng_img = _mj_champ_img(jng) if with_img else ""
            name_style = ("font-weight:700;font-size:0.85rem;color:#1E293B;"
                          "white-space:nowrap;overflow:hidden;text-overflow:ellipsis;")
            st.markdown(
                f"<div style='display:flex;align-items:center;padding:0.35rem 0;"
                f"border-bottom:1px solid #F1F5F9;gap:6px;'>"
                f"<span style='font-size:0.82rem;width:28px;flex-shrink:0;'>{medal}</span>"
                f"<div style='flex:1;min-width:0;display:flex;flex-direction:column;gap:3px;'>"
                f"<div style='display:flex;align-items:center;gap:6px;min-width:0;'>"
                f"{_MJ_MID_TAG}{mid_img}<span style='{name_style}'>{mid}</span></div>"
                f"<div style='display:flex;align-items:center;gap:6px;min-width:0;'>"
                f"{_MJ_JNG_TAG}{jng_img}<span style='{name_style}'>{jng}</span></div>"
                f"</div>"
                f"<span style='font-size:0.75rem;color:#94A3B8;margin-right:8px;white-space:nowrap;'>"
                f"{wins}승 {total-wins}패</span>"
                f"<span style='font-size:0.88rem;font-weight:700;color:{wr_color};white-space:nowrap;'>"
                f"{wr*100:.1f}%</span>"
                f"</div>",
                unsafe_allow_html=True,
            )

        def _mj_rank_block(items, title: str, min_games: int, with_img: bool) -> None:
            st.markdown(f"**{title}**")
            st.caption("미드/정글 역할을 구분해서 집계")
            if not items:
                st.caption(f"데이터 없음 (최소 {min_games}판 이상 필요)")
                return
            for rank_i, row in enumerate(items[:5]):
                _mj_row(rank_i, *row, with_img=with_img)
            if len(items) > 5:
                with st.expander("6~10위 더 보기"):
                    for rank_i, row in enumerate(items[5:], start=5):
                        _mj_row(rank_i, *row, with_img=with_img)
            st.caption(f"※ {min_games}판 이상 함께한 조합만 집계")

        mj_col1, mj_col2 = st.columns(2)
        with mj_col1:
            _mj_rank_block(top_mj_champ_pairs, "⚡🌲 미드-정글 챔피언 조합 승률 TOP 10",
                           MIN_MJ_CHAMP_GAMES, with_img=True)
        with mj_col2:
            _mj_rank_block(top_mj_player_pairs, "⚡🌲 미드-정글 플레이어 조합 승률 TOP 10",
                           MIN_MJ_PLAYER_GAMES, with_img=False)

        st.markdown("---")

        # ── 포지션별 리더보드 ─────────────────────────────────────
        st.subheader("포지션별 TOP 3")

        pos_cols = st.columns(5)
        for col, pos in zip(pos_cols, POSITIONS):
            pos_rows = []
            for p in lb_players:
                stats = p.get("inhouse_stats", {})
                played = stats.get("positions", {}).get(pos, 0)
                if played < 5:
                    continue
                wins = stats.get("position_wins", {}).get(pos, 0)
                wr = wins / played
                champ_counts = stats.get("position_champions", {}).get(pos, {})
                most_champ = max(champ_counts, key=champ_counts.get) if champ_counts else "-"
                pos_rows.append({
                    "name": p["name"],
                    "played": played,
                    "wins": wins,
                    "wr": wr,
                    "most_champ": most_champ,
                })
            pos_rows.sort(key=lambda r: (-r["wr"], -r["played"]))
            top3 = pos_rows[:3]
            lb_url_map = get_champion_url_map()

            with col:
                st.markdown(
                    f"<div style='text-align:center;font-weight:700;font-size:0.85rem;"
                    f"color:#334155;padding:0.4rem 0 0.6rem;border-bottom:2px solid #E2E8F0;"
                    f"margin-bottom:0.6rem;'>{POSITION_KR[pos]}</div>",
                    unsafe_allow_html=True,
                )
                if not top3:
                    st.caption("기록 없음")
                for rank_i, r in enumerate(top3):
                    medal = ["🥇", "🥈", "🥉"][rank_i]
                    champ_name = r["most_champ"] if r["most_champ"] != "-" else ""
                    champ_url = lb_url_map.get(champ_name, "") if champ_name else ""
                    if champ_url:
                        img_html = (
                            f"<img src='{champ_url}' width='36' height='36' "
                            f"style='border-radius:50%;border:2px solid #E2E8F0;"
                            f"vertical-align:middle;margin-right:6px;'>"
                        )
                    else:
                        img_html = (
                            f"<span style='display:inline-block;width:36px;height:36px;"
                            f"border-radius:50%;background:#F1F5F9;border:2px solid #E2E8F0;"
                            f"vertical-align:middle;margin-right:6px;text-align:center;"
                            f"line-height:36px;font-size:0.8rem;'>?</span>"
                        )
                    st.markdown(
                        f"<div style='display:flex;align-items:center;"
                        f"padding:0.4rem 0;border-bottom:1px solid #F1F5F9;'>"
                        f"{img_html}"
                        f"<div>"
                        f"<div style='font-size:0.85rem;font-weight:700;color:#1E293B;'>"
                        f"{medal} {r['name']}</div>"
                        f"<div style='font-size:0.72rem;color:#64748B;'>"
                        f"{r['wr']*100:.1f}% ({r['wins']}승/{r['played']}판)</div>"
                        f"<div style='font-size:0.68rem;color:#94A3B8;'>"
                        f"{champ_name if champ_name else '-'}</div>"
                        f"</div>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

        # ── 포지션별 승률 TOP 3 챔피언 ────────────────────────────
        st.markdown("---")
        st.subheader("포지션별 승률 TOP 3 챔피언")

        MIN_POS_GAMES = 3
        pos_champ_record: dict = {pos: {} for pos in POSITIONS}
        for m in lb_all_matches:
            winner = m.get("winner", "")
            for side in ["blue", "red"]:
                is_win = side == winner
                for pi in m.get(f"{side}_team", []):
                    c   = pi.get("champion", "")
                    pos = pi.get("position", "")
                    if not c or pos not in pos_champ_record:
                        continue
                    rec = pos_champ_record[pos].setdefault(c, {"win": 0, "loss": 0})
                    if is_win:
                        rec["win"] += 1
                    else:
                        rec["loss"] += 1

        POS_KR_ICON = {"TOP": "🛡️ 탑", "JNG": "🌲 정글", "MID": "⚡ 미드",
                       "ADC": "🏹 원딜", "SUP": "💊 서포터"}
        POS_MEDALS  = ["🥇", "🥈", "🥉"]

        def _render_pos_champ_rank(lowest: bool) -> None:
            """포지션별 챔피언 승률 TOP 3 (lowest=True 이면 승률 낮은 BOTTOM 3)"""
            pos_stat_cols = st.columns(5)
            for col, pos in zip(pos_stat_cols, POSITIONS):
                with col:
                    st.markdown(f"**{POS_KR_ICON[pos]}**")
                    candidates = sorted(
                        [
                            (c, d["win"], d["win"] + d["loss"],
                             d["win"] / (d["win"] + d["loss"]))
                            for c, d in pos_champ_record[pos].items()
                            if d["win"] + d["loss"] >= MIN_POS_GAMES
                        ],
                        key=(lambda x: (x[3], -x[2])) if lowest else (lambda x: (-x[3], -x[2]))
                    )[:3]
                    if not candidates:
                        st.caption("데이터 없음")
                        continue
                    _render_pos_champ_rows(candidates)

        def _render_pos_champ_rows(candidates) -> None:
            for rank_i, (champ, wins, total, wr) in enumerate(candidates):
                img_url = lb_url_map_stat.get(champ, "")
                img_html = (
                    f"<img src='{img_url}' width='36' height='36' "
                    f"style='border-radius:50%;border:2px solid #E2E8F0;"
                    f"vertical-align:middle;margin-right:6px;'>"
                    if img_url else
                    f"<span style='display:inline-block;width:36px;height:36px;"
                    f"border-radius:50%;background:#F1F5F9;border:2px solid #E2E8F0;"
                    f"vertical-align:middle;margin-right:6px;'></span>"
                )
                wr_color = "#16A34A" if wr >= 0.5 else "#DC2626"
                medal = POS_MEDALS[rank_i]
                st.markdown(
                    f"<div style='display:flex;align-items:center;"
                    f"padding:0.25rem 0;border-bottom:1px solid #F1F5F9;'>"
                    f"<span style='font-size:0.8rem;width:18px;'>{medal}</span>"
                    f"{img_html}"
                    f"<div style='flex:1;min-width:0;'>"
                    f"<div style='font-weight:700;font-size:0.82rem;"
                    f"white-space:nowrap;overflow:hidden;text-overflow:ellipsis;'>{champ}</div>"
                    f"<div style='font-size:0.72rem;color:#94A3B8;'>{wins}승 {total-wins}패</div>"
                    f"</div>"
                    f"<span style='font-size:0.82rem;font-weight:700;"
                    f"color:{wr_color};margin-left:4px;'>{wr*100:.0f}%</span>"
                    f"</div>",
                    unsafe_allow_html=True
                )

        _render_pos_champ_rank(lowest=False)
        st.caption(f"※ {MIN_POS_GAMES}판 이상 플레이한 챔피언만 집계")

        # ── 포지션별 승률 BOTTOM 3 챔피언 ─────────────────────────
        st.markdown("---")
        st.subheader("포지션별 승률 BOTTOM 3 챔피언")
        _render_pos_champ_rank(lowest=True)
        st.caption(f"※ {MIN_POS_GAMES}판 이상 플레이한 챔피언만 집계")


# ══════════════════════════════════════════════════════════════════
# 하단 고지 (Riot Developer Portal 정책: 제품에 고지문을 잘 보이게 표시)
# ══════════════════════════════════════════════════════════════════
st.markdown("---")
st.caption(f"{THEME['hero']['icon']} 배너 일러스트: {HERO_SKIN[2]} (Riot Games Data Dragon) · {THEME['refresh_note']}")
st.markdown(
    "<div style='font-size:0.7rem;color:#94A3B8;line-height:1.5;'>"
    "LoL 내전 관리 isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games "
    "or anyone officially involved in producing or managing Riot Games properties. "
    "Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc."
    "</div>",
    unsafe_allow_html=True,
)
