"""
lcu_export.py
롤 클라이언트(LCU)에서 사용자 설정 게임(내전) 기록을 가져와
내전 관리 시스템 관리자 페이지에 업로드할 JSON 파일로 저장합니다.

사용법 (롤 클라이언트에 로그인된 PC에서):
    python lcu_export.py            # 최근 내전 목록을 보여주고 선택 (예: 1 / 1-4 / 1,3,5)
    python lcu_export.py --latest   # 가장 최근 내전을 바로 저장

- 외부 패키지가 필요 없습니다 (Python 3.9+ 표준 라이브러리만 사용).
- 롤 클라이언트의 로컬 API를 '읽기'만 하며, 클라이언트 상태를 바꾸지 않습니다.
- 롤 클라이언트 로컬 API는 Riot 공식 지원 API가 아니므로 클라이언트 업데이트로 동작이 바뀔 수 있습니다.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

EXPORT_FORMAT = "lol-civil-war/lcu-custom-game"
EXPORT_VERSION = 2  # v2: 선수별 원본 통계(stats)·팀 원본 기록(teams) 포함
KST = timezone(timedelta(hours=9))

DEFAULT_LOCKFILES = [
    r"C:\Riot Games\League of Legends\lockfile",
    r"D:\Riot Games\League of Legends\lockfile",
    r"C:\Program Files\Riot Games\League of Legends\lockfile",
    r"C:\Program Files (x86)\Riot Games\League of Legends\lockfile",
]


# ─── 접속 정보 찾기 ──────────────────────────────────────────────

def _read_lockfile(path: Path) -> tuple[int, str] | None:
    """lockfile 형식: LeagueClient:<pid>:<port>:<password>:<protocol>"""
    try:
        parts = path.read_text(encoding="utf-8").strip().split(":")
        return int(parts[2]), parts[3]
    except (OSError, IndexError, ValueError):
        return None


def _credentials_from_process() -> tuple[int, str] | None:
    """실행 중인 LeagueClientUx.exe 명령줄에서 포트/토큰을 읽음 (설치 경로가 달라도 동작)"""
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\").CommandLine",
            ],
            capture_output=True, text=True, timeout=20,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    port = re.search(r"--app-port=(\d+)", out)
    token = re.search(r"--remoting-auth-token=([\w-]+)", out)
    if port and token:
        return int(port.group(1)), token.group(1)
    install = re.search(r'--install-directory=([^"]+?)"?\s+--', out)
    if install:
        return _read_lockfile(Path(install.group(1).strip()) / "lockfile")
    return None


def find_credentials(lockfile: str | None = None) -> tuple[int, str]:
    if lockfile:
        cred = _read_lockfile(Path(lockfile))
        if cred:
            return cred
        sys.exit(f"[오류] lockfile을 읽을 수 없습니다: {lockfile}")
    for p in DEFAULT_LOCKFILES:
        path = Path(p)
        if path.exists():
            cred = _read_lockfile(path)
            if cred:
                return cred
    cred = _credentials_from_process()
    if cred:
        return cred
    sys.exit(
        "[오류] 실행 중인 롤 클라이언트를 찾지 못했습니다.\n"
        "       롤 클라이언트에 로그인한 상태에서 다시 실행해주세요.\n"
        "       (설치 경로가 특별하면 --lockfile \"<롤 설치폴더>\\lockfile\" 로 지정)"
    )


# ─── LCU 요청 ────────────────────────────────────────────────────

class LcuClient:
    def __init__(self, port: int, password: str):
        self.base = f"https://127.0.0.1:{port}"
        token = base64.b64encode(f"riot:{password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "Accept": "application/json"}
        # 롤 클라이언트는 자체 서명 인증서를 사용하므로 로컬 접속에 한해 검증 생략
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE

    def get(self, path: str):
        req = urllib.request.Request(self.base + path, headers=self.headers)
        with urllib.request.urlopen(req, context=self.ctx, timeout=15) as res:
            return json.loads(res.read().decode("utf-8"))


def load_champion_names(lcu: LcuClient) -> dict[int, str]:
    """화면 표시용 챔피언 이름 (클라이언트 언어 기준). 실패해도 무시"""
    try:
        data = lcu.get("/lol-game-data/assets/v1/champion-summary.json")
        return {c["id"]: c["name"] for c in data if c.get("id", -1) > 0}
    except Exception:
        return {}


def list_custom_games(lcu: LcuClient, count: int = 50) -> list[dict]:
    data = lcu.get(
        f"/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex={count}"
    )
    games = data.get("games", {}).get("games", [])
    customs = [g for g in games if g.get("gameType") == "CUSTOM_GAME"]
    customs.sort(key=lambda g: g.get("gameCreation", 0), reverse=True)
    return customs


# ─── 변환 ────────────────────────────────────────────────────────

def _kst_str(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=KST).strftime("%Y-%m-%d %H:%M")


def build_export(game: dict) -> dict:
    """LCU 경기 상세 → 업로드용 정규화 JSON"""
    identities = {
        pi.get("participantId"): pi.get("player", {})
        for pi in game.get("participantIdentities", [])
    }
    team_side = {100: "blue", 200: "red"}

    players = []
    for p in sorted(game.get("participants", []), key=lambda x: x.get("participantId", 0)):
        ident = identities.get(p.get("participantId"), {})
        stats = p.get("stats", {})
        timeline = p.get("timeline", {})
        players.append({
            "team":       team_side.get(p.get("teamId"), "unknown"),
            "gameName":   ident.get("gameName") or ident.get("summonerName", ""),
            "tagLine":    ident.get("tagLine", ""),
            "championId": p.get("championId", 0),
            "spell1Id":   p.get("spell1Id", 0),
            "spell2Id":   p.get("spell2Id", 0),
            "lane":       timeline.get("lane", ""),
            "role":       timeline.get("role", ""),
            "kills":      stats.get("kills", 0),
            "deaths":     stats.get("deaths", 0),
            "assists":    stats.get("assists", 0),
            "damage":     stats.get("totalDamageDealtToChampions", 0),
            "cs":         stats.get("totalMinionsKilled", 0) + stats.get("neutralMinionsKilled", 0),
            "win":        bool(stats.get("win", False)),
            # 원본 통계 전체 (CS·골드·시야·멀티킬 등). 앱이 필요한 항목을 골라 사용
            "stats":      stats,
        })

    winner = None
    bans: dict[str, list[int]] = {"blue": [], "red": []}
    teams: dict[str, dict] = {}
    for t in game.get("teams", []):
        side = team_side.get(t.get("teamId"))
        if side is None:
            continue
        # 팀 원본 기록 (포탑·드래곤·바론·공허 유충, 첫 킬/포탑 등)
        teams[side] = {k: v for k, v in t.items() if k != "bans"}
        if t.get("win") == "Win":
            winner = side
        bans[side] = [
            b["championId"]
            for b in sorted(t.get("bans", []), key=lambda b: b.get("pickTurn", 0))
            if b.get("championId", 0) > 0
        ]
    if winner is None:  # teams 정보가 없으면 참가자 승패로 판단
        winner = next((p["team"] for p in players if p["win"]), None)

    return {
        "format":       EXPORT_FORMAT,
        "version":      EXPORT_VERSION,
        "gameId":       game.get("gameId"),
        "gameCreation": game.get("gameCreation"),
        "date":         _kst_str(game.get("gameCreation", 0)),
        "gameDuration": game.get("gameDuration", 0),
        "gameMode":     game.get("gameMode", ""),
        "gameType":     game.get("gameType", ""),
        "winner":       winner,
        "bans":         bans,
        "teams":        teams,
        "players":      players,
    }


# ─── 실행 ────────────────────────────────────────────────────────

def _default_out_dir() -> Path:
    downloads = Path.home() / "Downloads"
    return downloads if downloads.is_dir() else Path.cwd()


def parse_selection(text: str, max_n: int) -> list[int]:
    """'1' / '1,3,5' / '1-4' / '1~4' / '1 3 5' → 0부터 시작하는 인덱스 목록 (오래된 경기부터)"""
    text = re.sub(r"\s*[-~]\s*", "-", text.strip())
    picked: set[int] = set()
    for part in re.split(r"[,\s]+", text):
        if not part:
            continue
        rng = re.fullmatch(r"(\d+)-(\d+)", part)
        if rng:
            lo, hi = sorted((int(rng.group(1)), int(rng.group(2))))
            nums = range(lo, hi + 1)
        elif part.isdigit():
            nums = [int(part)]
        else:
            raise ValueError(part)
        for n in nums:
            if not 1 <= n <= max_n:
                raise ValueError(part)
            picked.add(n - 1)
    # 목록은 최신순이므로, 큰 번호(오래된 경기)부터 저장되도록 뒤집는다
    return sorted(picked, reverse=True)


def save_game(lcu: LcuClient, game_id, out_dir: Path, champ_names: dict, dump_raw: bool) -> Path:
    detail = lcu.get(f"/lol-match-history/v1/games/{game_id}")
    export = build_export(detail)

    out_path = out_dir / f"custom_game_{game_id}.json"
    out_path.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
    if dump_raw:
        (out_dir / f"custom_game_{game_id}_raw.json").write_text(
            json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    win_kr = {"blue": "블루팀", "red": "레드팀"}.get(export["winner"], "알 수 없음")
    print(f"\n저장 완료: {out_path}")
    print(f"  경기 시각: {export['date']}  |  {export['gameDuration'] // 60}분  |  승리: {win_kr}")
    for side, side_kr in (("blue", "블루"), ("red", "레드")):
        names = [
            f"{p['gameName']}({champ_names.get(p['championId'], p['championId'])})"
            for p in export["players"] if p["team"] == side
        ]
        print(f"  {side_kr}: {', '.join(names)}")
    if len(export["players"]) != 10:
        print(f"  [주의] 참가자가 {len(export['players'])}명입니다. 5:5 경기가 아닐 수 있습니다.")
    if any(not p["gameName"] for p in export["players"]):
        print("  [주의] 일부 참가자의 닉네임을 가져오지 못했습니다. 업로드 후 직접 확인해주세요.")
    return out_path


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(description="롤 클라이언트에서 내전 기록을 JSON으로 내보냅니다.")
    ap.add_argument("--latest", action="store_true", help="가장 최근 내전을 바로 저장")
    ap.add_argument("--out", help="저장 폴더 (기본: 다운로드 폴더)")
    ap.add_argument("--lockfile", help="롤 클라이언트 lockfile 경로 (자동으로 못 찾을 때)")
    ap.add_argument("--no-open", action="store_true", help="저장 후 폴더 열지 않기")
    ap.add_argument("--dump-raw", action="store_true", help="(디버그) 클라이언트 원본 응답도 함께 저장")
    args = ap.parse_args()

    lcu = LcuClient(*find_credentials(args.lockfile))
    try:
        customs = list_custom_games(lcu)
    except urllib.error.URLError as e:
        sys.exit(f"[오류] 롤 클라이언트에 연결하지 못했습니다: {e}")

    if not customs:
        sys.exit("[안내] 최근 전적에서 사용자 설정 게임(내전)을 찾지 못했습니다.")

    champ_names = load_champion_names(lcu)

    if args.latest:
        chosen = [customs[0]]
    else:
        shown = customs[:15]
        print("\n최근 내전 목록 (현재 로그인한 계정 기준)")
        print("-" * 56)
        for idx, g in enumerate(shown, start=1):
            me = (g.get("participants") or [{}])[0]
            result = "승" if me.get("stats", {}).get("win") else "패"
            champ = champ_names.get(me.get("championId"), f"#{me.get('championId')}")
            minutes = g.get("gameDuration", 0) // 60
            print(f" [{idx:>2}] {_kst_str(g.get('gameCreation', 0))}  {minutes:>2}분  {result}  {champ}")
        print("-" * 56)
        print("여러 경기를 한 번에 저장할 수 있습니다.  예) 1-4  /  1,3,5  /  2")
        sel = input("저장할 경기 번호를 입력하세요 (엔터 = 1번, 가장 최근): ").strip() or "1"
        try:
            chosen = [shown[i] for i in parse_selection(sel, len(shown))]
        except ValueError:
            sys.exit("[오류] 잘못된 번호입니다. 예) 1-4  /  1,3,5  /  2")

    out_dir = Path(args.out) if args.out else _default_out_dir()
    out_dir.mkdir(parents=True, exist_ok=True)

    saved: list[Path] = []
    for g in chosen:
        try:
            saved.append(save_game(lcu, g.get("gameId"), out_dir, champ_names, args.dump_raw))
        except (urllib.error.URLError, OSError) as e:
            print(f"\n[오류] 게임 ID {g.get('gameId')} 저장 실패: {e}")

    if not saved:
        sys.exit("[오류] 저장된 경기가 없습니다.")

    print("\n" + "=" * 56)
    print(f"총 {len(saved)}경기 저장 완료 ({out_dir})")
    print("관리자 페이지 > 전적 입력 > '롤 클라이언트 경기 파일로 자동 입력'에")
    print("저장된 파일들을 한꺼번에 선택(Ctrl+클릭)하거나 끌어다 놓아 올려주세요.")

    if sys.platform == "win32" and not args.no_open:
        subprocess.run(["explorer", f"/select,{saved[-1]}"])


if __name__ == "__main__":
    main()
