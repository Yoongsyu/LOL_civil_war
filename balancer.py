"""
balancer.py
팀 밸런싱 알고리즘 모듈
- MMR 기반 랜덤 팀 구성 (Tolerance 로직)
- 포지션 최적화 팀 구성 (5! 순열 탐색)
"""

import random
from itertools import permutations

POSITIONS = ["TOP", "JNG", "MID", "ADC", "SUP"]


# ─── MMR 기반 랜덤 팀 구성 ─────────────────────────────────────

def find_balanced_teams(
    players: list,
    tolerance: int = 100,
    groups: list = None,
) -> dict:
    """
    10명의 플레이어에서 MMR 합 차이가 최소 + tolerance 이내인
    5:5 조합 중 하나를 무작위로 선택하여 반환.

    groups: 같은 팀으로 묶여야 하는 플레이어들의 그룹 목록 (예: [[a, b], [c, d]]).
    그룹에 속한 인원은 항상 같은 팀에 배정되지만, 그 팀이 블루/레드 중
    어느 쪽이 될지는 고정하지 않고 밸런스에 따라 자동으로 정해진다.
    그룹에 속하지 않은 플레이어는 개별적으로 자유롭게 배정된다.

    반환 형태:
    {
        "blue": [player, ...],   # 5명
        "red":  [player, ...],   # 5명
        "blue_mmr": int,
        "red_mmr":  int,
        "diff":     int,
    }
    """
    if len(players) != 10:
        raise ValueError(f"정확히 10명의 플레이어가 필요합니다. (현재 {len(players)}명)")

    if len({p["puuid"] for p in players}) != len(players):
        raise ValueError("중복된 플레이어가 선택되었습니다.")

    groups = groups or []

    grouped_puuids = set()
    units = []
    for g in groups:
        if not g:
            continue
        if len(g) > 5:
            raise ValueError("한 그룹의 인원이 5명을 초과할 수 없습니다.")
        units.append(g)
        grouped_puuids.update(p["puuid"] for p in g)

    for p in players:
        if p["puuid"] not in grouped_puuids:
            units.append([p])

    n = len(units)
    unit_sizes = [len(u) for u in units]

    def _mmr(p):
        try:
            return int(p["mmr"])
        except (TypeError, ValueError, KeyError):
            raise ValueError(f"'{p.get('name', '?')}'의 MMR 데이터가 올바르지 않습니다.")

    best_diff = float("inf")
    candidates = []

    for mask in range(1 << n):
        size = sum(unit_sizes[i] for i in range(n) if mask & (1 << i))
        if size != 5:
            continue

        blue_team, red_team = [], []
        for i in range(n):
            (blue_team if mask & (1 << i) else red_team).extend(units[i])

        blue_mmr = sum(_mmr(p) for p in blue_team)
        red_mmr  = sum(_mmr(p) for p in red_team)
        diff = abs(blue_mmr - red_mmr)

        if diff < best_diff:
            best_diff = diff
            candidates = [(blue_team, red_team, blue_mmr, red_mmr, diff)]
        elif diff <= best_diff + tolerance:
            candidates.append((blue_team, red_team, blue_mmr, red_mmr, diff))

    if not candidates:
        raise ValueError("그룹 구성으로는 5:5 팀을 만들 수 없습니다. 그룹을 다시 확인해주세요.")

    chosen = random.choice(candidates)
    blue, red, blue_mmr, red_mmr, diff = chosen

    return {
        "blue":     blue,
        "red":      red,
        "blue_mmr": blue_mmr,
        "red_mmr":  red_mmr,
        "diff":     diff,
    }


# ─── 포지션 최적화 ──────────────────────────────────────────────

def _best_position_assignment(team: list) -> dict:
    """
    팀 내 5명에게 포지션을 배정할 때, 각 플레이어의 포지션 숙련도(게임 수) 합이
    최대가 되는 순열을 반환.

    반환: {player_name: position, ...}
    """
    best_score = -1
    best_assign = {}

    for perm in permutations(POSITIONS):
        # perm[i] → team[i]에게 배정할 포지션
        score = 0
        for player, pos in zip(team, perm):
            positions_played = player.get("inhouse_stats", {}).get("positions", {})
            score += positions_played.get(pos, 0)

        if score > best_score:
            best_score = score
            best_assign = {
                player["name"]: pos
                for player, pos in zip(team, perm)
            }

    return best_assign


def find_balanced_teams_with_positions(
    players: list,
    tolerance: int = 100,
    groups: list = None,
) -> dict:
    """
    MMR 기반 밸런스 팀 구성 후, 각 팀 내부에서 포지션 최적화까지 적용.

    반환 형태:
    {
        "blue": [player, ...],
        "red":  [player, ...],
        "blue_mmr": int,
        "red_mmr":  int,
        "diff":     int,
        "blue_positions": {name: position, ...},
        "red_positions":  {name: position, ...},
    }
    """
    result = find_balanced_teams(players, tolerance, groups=groups)

    blue_positions = _best_position_assignment(result["blue"])
    red_positions  = _best_position_assignment(result["red"])

    result["blue_positions"] = blue_positions
    result["red_positions"]  = red_positions

    return result


# ─── 포지션별 승률 계산 ─────────────────────────────────────────

def get_position_winrates(player: dict) -> dict:
    """
    플레이어의 포지션별 승률 계산.
    반환: {"TOP": 0.6, "JNG": 0.4, ...}  (게임 없으면 None)
    """
    stats = player.get("inhouse_stats", {})
    positions_played = stats.get("positions", {})
    position_wins    = stats.get("position_wins", {})
    result = {}
    for pos in POSITIONS:
        played = positions_played.get(pos, 0)
        wins   = position_wins.get(pos, 0)
        result[pos] = round(wins / played, 3) if played > 0 else None
    return result


def get_most_played_position(player: dict) -> str:
    """가장 많이 플레이한 포지션 반환 (없으면 '없음')"""
    positions_played = player.get("inhouse_stats", {}).get("positions", {})
    if not any(positions_played.values()):
        return "없음"
    return max(positions_played, key=lambda p: positions_played.get(p, 0))


if __name__ == "__main__":
    # 더미 플레이어 10명으로 테스트
    import random as _r
    _r.seed(42)

    dummy_players = []
    for i in range(10):
        mmr = _r.randint(800, 2400)
        dummy_players.append({
            "name": f"Player{i+1}",
            "mmr": mmr,
            "inhouse_stats": {
                "win": _r.randint(0, 10),
                "loss": _r.randint(0, 10),
                "positions": {p: _r.randint(0, 5) for p in POSITIONS},
                "position_wins": {p: _r.randint(0, 3) for p in POSITIONS},
            }
        })

    print("=== 랜덤 팀 구성 ===")
    res = find_balanced_teams(dummy_players)
    print(f"블루팀 MMR: {res['blue_mmr']}  vs  레드팀 MMR: {res['red_mmr']}  (차이: {res['diff']})")
    print("블루팀:", [p["name"] for p in res["blue"]])
    print("레드팀:", [p["name"] for p in res["red"]])

    print("\n=== 포지션 고정 팀 구성 ===")
    res2 = find_balanced_teams_with_positions(dummy_players)
    print(f"블루팀 MMR: {res2['blue_mmr']}  vs  레드팀 MMR: {res2['red_mmr']}  (차이: {res2['diff']})")
    print("블루팀 포지션:", res2["blue_positions"])
    print("레드팀 포지션:", res2["red_positions"])
