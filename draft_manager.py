#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
パワプロ2026-2027 オールスタードラフト 進行管理スクリプト (draft_manager.py)
- allstar_2026_improved_database_v3.json を1回だけ読み込み、メモリ上で残存候補を管理
- SHA-256事前固定・照合、secrets.choice等確率抽選、再指名、重複防止、JSON保存・再開に対応
"""

import hashlib
import json
import os
import random
import secrets
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any

TEAMS = ["自分", "巨人", "阪神", "ソフトバンク", "日本ハム", "オリックス"]
AI_TEAMS = ["巨人", "阪神", "ソフトバンク", "日本ハム", "オリックス"]
BATTER_POSITIONS = ["捕手", "一塁", "二塁", "三塁", "遊撃", "左翼", "中堅", "右翼", "DH"]
PITCHER_ROLES = ["先発", "中継ぎ", "抑え"]
ALL_DISPLAY_ROWS = BATTER_POSITIONS + PITCHER_ROLES + ["野手未配置", "投手未配置"]

MAX_BATTERS = 9
MAX_PITCHERS = 12
MAX_ROSTER = 21
MAX_STARTERS = 6



OUTFIELD = ['左翼','中堅','右翼']  # Saved roster keys; one shared outfielder aptitude.
PITCH_LEVELS = ('適性なし','小適性','本適性')

def expanded_slots(version):
    slots=list(version.get('slots',[])) if version else []
    has_outfield='外野手' in slots or any(s in OUTFIELD for s in slots)
    return [s for s in slots if s!='外野手' and s not in OUTFIELD] + (OUTFIELD if has_outfield else [])

def position_rating(version,slot):
    ratings=version.get('評価',{}).get('配置別',{})
    rating=ratings.get(slot)
    # Legacy user edits may have a score for just one outfield location.
    # Reuse it for the shared aptitude without rewriting the user's saved scores.
    if slot in OUTFIELD and slot in expanded_slots(version) and (rating is None or rating.get('適性')=='適性外・未掲載'):
        return next((ratings[s] for s in OUTFIELD if s in ratings and ratings[s].get('適性')!='適性外・未掲載'),None)
    return rating

def pitcher_aptitude(version,slot):
    level=version.get('pitcher_aptitudes',{}).get(slot)
    if level in PITCH_LEVELS:return level
    return '段階未確認' if slot in expanded_slots(version) else '適性なし'

def aptitude_adjustment(version,slot):
    # An explicit AI comparison heuristic, not an asserted in-game stat penalty.
    return -3.0 if slot in PITCHER_ROLES and pitcher_aptitude(version,slot)=='小適性' else 0.0

def declared_eligible(version, slot):
    """Enforce version-specific declared slots; never upgrades their evidence status."""
    if not version or slot not in expanded_slots(version):
        return False
    if slot in PITCHER_ROLES and pitcher_aptitude(version,slot)=='適性なし':return False
    rating = position_rating(version,slot)
    return rating is not None and rating.get('適性') != '適性外・未掲載'

class DraftManager:
    def __init__(
        self,
        db_path: str = "allstar_2026_improved_database_v3.json",
        state_path: str = "draft_state.json",
        commit_path: str = "draft_commit_secret.json",
    ):
        self.db_path = db_path
        self.state_path = state_path
        self.commit_path = commit_path

        with open(self.db_path, "r", encoding="utf-8") as f:
            self.db = json.load(f)

        self.excluded = set(self.db.get("excluded", []))
        self.allowlist = set(self.db.get("named_allowlist", []))
        self.pool_gaps_confirmed = set(self.db.get("pool_gaps", {}).get("人物", []))
        self.players_by_name: Dict[str, dict] = {p["name"]: p for p in self.db["players"]}

        # 選手ごとの基本種別（野手 / 投手）をキャッシュ
        self.player_kind: Dict[str, str] = {}
        for name, p in self.players_by_name.items():
            self.player_kind[name] = p["versions"][0]["評価"]["種別"]

        self.state: Dict[str, Any] = {}
        if os.path.exists(self.state_path):
            self.load_state()
        else:
            self.init_new_draft()

    def init_new_draft(self) -> None:
        """履歴を空にして新規ドラフトを初期化する。"""
        self.state = {
            "db_version": self.db.get("改訂日", "v3"),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "round": 1,
            "attempt": 1,
            "completed": False,
            "acquired": {},  # player_name -> {"team": ..., "version": ..., "slot": ..., "kind": ..., "round": ...}
            "rosters": {
                t: {
                    "野手": {pos: None for pos in BATTER_POSITIONS},
                    "野手未配置": [],
                    "先発": [],
                    "中継ぎ": [],
                    "抑え": [],
                    "投手未配置": [],
                }
                for t in TEAMS
            },
            "history": [],  # 各巡・試行の確定ログ（抽選・事前保存理由を含む）
            "pending_commit_hash": None,
            "pending_teams": [],
        }
        if os.path.exists(self.commit_path):
            os.remove(self.commit_path)
        self.save_state()

    def load_state(self) -> None:
        with open(self.state_path, "r", encoding="utf-8") as f:
            self.state = json.load(f)

    def save_state(self) -> None:
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=2)

    # --- 編成状況ヘルパー ---
    def team_counts(self, team: str) -> Tuple[int, int, int]:
        r = self.state["rosters"][team]
        bat = sum(1 for v in r["野手"].values() if v is not None) + len(r["野手未配置"])
        pit = len(r["先発"]) + len(r["中継ぎ"]) + len(r["抑え"]) + len(r["投手未配置"])
        return bat, pit, bat + pit

    def missing_batter_positions(self, team: str) -> List[str]:
        r = self.state["rosters"][team]["野手"]
        return [pos for pos in BATTER_POSITIONS if r[pos] is None]

    def starter_count(self, team: str) -> int:
        return len(self.state["rosters"][team]["先発"])

    def is_available(self, player_name: str) -> bool:
        return (player_name not in self.state["acquired"]) and (player_name not in self.excluded)

    def validate_pick(self, team: str, player_name: str, kind: Optional[str] = None, slot: Optional[str] = None) -> Tuple[bool, str]:
        if player_name in self.excluded:
            return False, f"{player_name} は除外リスト(excluded)に含まれているため指名不可です。"
        if player_name in self.state["acquired"]:
            owner = self.state["acquired"][player_name]["team"]
            return False, f"{player_name} は既に {owner} が獲得済みのため重複指名できません。"

        bat_cnt, pit_cnt, tot_cnt = self.team_counts(team)
        if tot_cnt >= MAX_ROSTER:
            return False, f"{team} は既に21人に達しています。"

        if player_name in self.players_by_name:
            actual_kind = self.player_kind[player_name]
        else:
            if kind not in ("野手", "投手"):
                return False, f"登録外選手 {player_name} は kind='野手' または '投手' を指定してください。"
            actual_kind = kind

        if actual_kind == "野手" and bat_cnt >= MAX_BATTERS:
            return False, f"{team} は既に野手9人枠が満員です。"
        if actual_kind == "投手" and pit_cnt >= MAX_PITCHERS:
            return False, f"{team} は既に投手12人枠が満員です。"
        if actual_kind == "投手" and slot == "先発" and self.starter_count(team) >= MAX_STARTERS:
            return False, f"{team} は先発登録上限({MAX_STARTERS}人)に達しています。"

        return True, "OK"

    # --- 独立AI GM の指名決定ロジック ---
    def _candidate_score_for_team(self, team: str, p: dict, rng: random.Random) -> Optional[dict]:
        """ある球団の現編成・残存状況から、選手pの最良起用と評価スコアを返す。"""
        name = p["name"]
        kind = self.player_kind[name]
        bat_cnt, pit_cnt, tot_cnt = self.team_counts(team)
        rem_picks = MAX_ROSTER - tot_cnt
        rem_bat = MAX_BATTERS - bat_cnt
        rem_pit = MAX_PITCHERS - pit_cnt

        if kind == "野手" and rem_bat <= 0:
            return None
        if kind == "投手" and rem_pit <= 0:
            return None

        missing_pos = self.missing_batter_positions(team)
        sp_cnt = self.starter_count(team)
        rp_cnt = len(self.state["rosters"][team]["中継ぎ"])
        cl_cnt = len(self.state["rosters"][team]["抑え"])

        usage = {slot: u for slot, u in p["用途別最高版"].items()
                 if declared_eligible(next((v for v in p['versions']
                                            if v['version'] == u['版']), None), slot)}
        best_choice = None

        # 各GMはその場その場で「純粋性能重視」と「希少性(ドラフト価値)重視」のバランスを揺らがせる
        # （固定方針を持たず、巡目や編成に応じて柔軟に変化）
        value_weight = rng.uniform(0.35, 0.75)

        if kind == "野手":
            # 未充足ポジションの中で適性のあるものを評価
            for pos in missing_pos:
                if pos not in usage:
                    continue
                u = usage[pos]
                base_pt = u.get('AI比較点',u['点'])
                dv_diff = u["代替水準差"]
                # 希少ポジション緊急度（残存上位層が薄い捕・遊・二を残り野手枠が少ないときに重視）
                scarcity_bonus = 0.0
                if pos in ("捕手", "遊撃", "二塁"):
                    scarcity_bonus += 2.5 if rem_bat <= 4 else 1.0
                if rem_bat == 1:
                    scarcity_bonus += 8.0  # 最後の野手枠は確実に埋める

                # 多少の非合理性・個性（ノイズ）を許容しつつ、極端に弱い選手の早期指名は抑制
                noise = rng.gauss(0, 1.8)
                score = base_pt * (1.0 - value_weight * 0.3) + (dv_diff + 70.0) * (value_weight * 0.3) + scarcity_bonus + noise
                if best_choice is None or score > best_choice["score"]:
                    best_choice = {
                        "name": name,
                        "kind": "野手",
                        "slot": pos,
                        "version": u["版"],
                        "raw_point": base_pt,
                        "dv_rank": u["ドラフト価値ランク"],
                        "perf_rank": u["性能ランク"],
                        "score": score,
                    }
        else:
            # 投手
            allowed_roles = ["中継ぎ", "抑え"]
            if sp_cnt < MAX_STARTERS:
                allowed_roles.append("先発")
            for role in allowed_roles:
                if role not in usage:
                    continue
                u = usage[role]
                base_pt = u["点"]
                dv_diff = u["代替水準差"]

                role_bonus = 0.0
                # 先発がまだ少ないときは先発をやや優先（ただし強制ではない）
                if role == "先発":
                    if sp_cnt < 4:
                        role_bonus += 2.0
                    elif sp_cnt == 5:
                        role_bonus -= 1.0
                elif role == "抑え":
                    if cl_cnt == 0 and u["適性"] != "適性外・未掲載":
                        role_bonus += 1.5
                    elif cl_cnt >= 1:
                        role_bonus -= 2.5
                elif role == "中継ぎ":
                    if sp_cnt >= 5 and rp_cnt < 5:
                        role_bonus += 1.5

                # DBに記録された版別打撃能力だけを参照（知名度による加点なし）。
                selected_version = next(v for v in p['versions'] if v['version'] == u['版'])
                batting_value = selected_version['評価'].get('二刀流打撃参考評価', {}).get('DH換算点', 0)
                role_bonus += min(4.5, max(0.0, (batting_value - 75.0) * .22))

                # Aptitude-none has already been excluded; small aptitude is reflected
                # separately from the unchanged original ability score.
                base_pt = u.get('AI比較点',u['点'])

                noise = rng.gauss(0, 1.8)
                score = base_pt * (1.0 - value_weight * 0.3) + (dv_diff + 70.0) * (value_weight * 0.3) + role_bonus + noise
                if best_choice is None or score > best_choice["score"]:
                    best_choice = {
                        "name": name,
                        "kind": "投手",
                        "slot": role,
                        "version": u["版"],
                        "raw_point": u['点'],
                        "dv_rank": u["ドラフト価値ランク"],
                        "perf_rank": u["性能ランク"],
                        "score": score,
                    }

        return best_choice

    def decide_ai_picks(self, teams_to_pick: Optional[List[str]] = None) -> Dict[str, dict]:
        """指定されたAI球団（デフォルトは全AI5球団）の指名を独立して決定する。"""
        if teams_to_pick is None:
            teams_to_pick = list(AI_TEAMS)

        available_players = list(self.remaining.values()) if hasattr(self, 'remaining') else [
            p for name, p in self.players_by_name.items() if self.is_available(name)
        ]

        ai_picks: Dict[str, dict] = {}
        for team in teams_to_pick:
            # 各GM独立の乱数生成器（暗号論的シード）
            rng = random.Random(secrets.randbits(64))
            cands = []
            for p in available_players:
                c = self._candidate_score_for_team(team, p, rng)
                if c is not None:
                    cands.append(c)

            if not cands:
                raise RuntimeError(f"{team} に指名可能な候補が見つかりません。")

            cands.sort(key=lambda x: x["score"], reverse=True)
            top = cands[0]
            runner_ups = [f"{c['name']}({c['slot']}/{c['raw_point']}点)" for c in cands[1:4]]

            bat_cnt, pit_cnt, _ = self.team_counts(team)
            reason = (
                f"現編成(野{bat_cnt}/投{pit_cnt})で{top['slot']}の補強価値が高く、"
                f"{top['version']}の{top['slot']}評価{top['raw_point']}点(性能{top['perf_rank']}/価値{top['dv_rank']})を採用。"
                f"残存層による補正{getattr(self, 'pressure', {}).get(top['slot'], 0):.2f}点、候補{len(cands)}人を比較。"
            )
            if top['kind']=='投手':
                v=next(v for v in self.players_by_name[top['name']]['versions'] if v['version']==top['version'])
                reason+=f" 投手適性：{pitcher_aptitude(v,top['slot'])}。AI比較補正{aptitude_adjustment(v,top['slot']):g}点（実機の能力低下率ではありません）。"
            ai_picks[team] = {
                "player": top["name"],
                "version": top["version"],
                "kind": top["kind"],
                "slot": top["slot"],
                "comparisons": runner_ups,
                "reason": reason,
            }
        return ai_picks

    # --- SHA-256 事前固定・照合 ---
    def commit_ai_picks(self, ai_picks: Dict[str, dict], round_num: Optional[int] = None, attempt: Optional[int] = None) -> str:
        """AI指名をnonce付きJSONバイト列として非公開ファイルに保存し、SHA-256ハッシュを返す。"""
        r_num = round_num if round_num is not None else self.state["round"]
        att = attempt if attempt is not None else self.state["attempt"]
        payload = {
            "round": r_num,
            "attempt": att,
            "teams": sorted(ai_picks.keys()),
            "picks": ai_picks,
            "nonce": secrets.token_hex(32),
        }
        raw_bytes = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        digest = hashlib.sha256(raw_bytes).hexdigest()

        with open(self.commit_path, "wb") as f:
            f.write(raw_bytes)

        self.state["pending_commit_hash"] = digest
        self.state["pending_teams"] = sorted(ai_picks.keys())
        self.save_state()
        return digest

    def verify_and_reveal_commit(self, expected_hash: Optional[str] = None) -> Tuple[bool, dict, str]:
        """非公開ファイルのバイト列を読み直してSHA-256を照合し、payloadと生JSON文字列を返す。"""
        target_hash = expected_hash or self.state.get("pending_commit_hash")
        if not target_hash or not os.path.exists(self.commit_path):
            return False, {}, "事前固定ファイルが存在しないか、ハッシュが未設定です。"

        with open(self.commit_path, "rb") as f:
            raw_bytes = f.read()

        actual_hash = hashlib.sha256(raw_bytes).hexdigest()
        if actual_hash != target_hash:
            return False, {}, f"ハッシュ不一致: expected={target_hash}, actual={actual_hash}"

        payload = json.loads(raw_bytes.decode("utf-8"))
        return True, payload, raw_bytes.decode("utf-8")

    # --- 指名確定・競合抽選 ---
    def _assign_player(self, team: str, player_name: str, version: str, kind: str, slot: str, round_num: int) -> str:
        """球団のロスターに選手を登録し、最終配置スロットを返す。"""
        r = self.state["rosters"][team]
        final_slot = slot
        if kind == "野手":
            if slot in BATTER_POSITIONS and r["野手"][slot] is None:
                r["野手"][slot] = player_name
            else:
                r["野手未配置"].append(player_name)
                final_slot = "野手未配置"
        else:
            if slot == "先発" and len(r["先発"]) < MAX_STARTERS:
                r["先発"].append(player_name)
            elif slot in ("中継ぎ", "抑え"):
                r[slot].append(player_name)
            else:
                r["投手未配置"].append(player_name)
                final_slot = "投手未配置"

        self.state["acquired"][player_name] = {
            "team": team,
            "version": version,
            "kind": kind,
            "slot": final_slot,
            "round": round_num,
        }
        return final_slot

    def resolve_attempt(
        self,
        human_pick: Optional[dict] = None,
        expected_hash: Optional[str] = None,
    ) -> dict:
        """
        事前固定AI指名とユーザー指名（参加時）を照合・抽選し、確定と落選球団を返す。
        human_pick例: {"player": "大谷翔平", "version": "2026 WBC 日本代表", "kind": "投手", "slot": "抑え"}
        """
        ok, payload, raw_json = self.verify_and_reveal_commit(expected_hash)
        if not ok:
            raise ValueError(f"事前固定の照合に失敗しました: {raw_json}")

        r_num = payload["round"]
        att = payload["attempt"]
        all_picks: Dict[str, dict] = dict(payload["picks"])

        if human_pick is not None:
            pname = human_pick["player"]
            kind = human_pick.get("kind") or self.player_kind.get(pname)
            slot = human_pick.get("slot")
            ver = human_pick.get("version")
            if pname in self.players_by_name:
                p_obj = self.players_by_name[pname]
                if not slot:
                    slot = p_obj["推奨配置"]
                if not ver:
                    ver = p_obj["用途別最高版"].get(slot, next(iter(p_obj["用途別最高版"].values())))["版"]
            else:
                ver = ver or "製品版（登録外）"
                slot = slot or ("野手未配置" if kind == "野手" else "投手未配置")

            valid, msg = self.validate_pick("自分", pname, kind=kind, slot=slot)
            if not valid:
                raise ValueError(f"ユーザー指名エラー: {msg}")
            all_picks["自分"] = {
                "player": pname,
                "version": ver,
                "kind": kind,
                "slot": slot,
                "comparisons": [],
                "reason": "ユーザー指名",
            }

        # 全AI指名の妥当性も再確認
        for t, pk in all_picks.items():
            if t == "自分":
                continue
            valid, msg = self.validate_pick(t, pk["player"], kind=pk["kind"], slot=pk["slot"])
            if not valid:
                raise ValueError(f"AI指名エラー({t}): {msg}")

        # 選手単位で競合判定
        by_player = defaultdict(list)
        for t, pk in all_picks.items():
            by_player[pk["player"]].append(t)

        winners = {}
        lotteries = []
        losers = []

        for pname, contenders in by_player.items():
            if len(contenders) == 1:
                win_team = contenders[0]
            else:
                win_team = secrets.choice(contenders)
                lotteries.append({
                    "player": pname,
                    "contenders": list(contenders),
                    "winner": win_team,
                })
                for lt in contenders:
                    if lt != win_team:
                        losers.append(lt)

            pk = all_picks[win_team]
            final_slot = self._assign_player(win_team, pname, pk["version"], pk["kind"], pk["slot"], r_num)
            winners[win_team] = {
                "player": pname,
                "version": pk["version"],
                "slot": final_slot,
            }

        log_entry = {
            "round": r_num,
            "attempt": att,
            "commit_hash": self.state["pending_commit_hash"],
            "picks": all_picks,
            "lotteries": lotteries,
            "winners": winners,
            "losers": losers,
        }
        self.state["history"].append(log_entry)
        self.state["pending_commit_hash"] = None
        self.state["pending_teams"] = []

        if os.path.exists(self.commit_path):
            os.remove(self.commit_path)

        # 全員確定したら次巡へ
        if not losers:
            if r_num >= MAX_ROSTER:
                self.state["completed"] = True
            else:
                self.state["round"] = r_num + 1
                self.state["attempt"] = 1
        else:
            self.state["attempt"] = att + 1

        self.save_state()
        return {
            "round": r_num,
            "attempt": att,
            "winners": winners,
            "lotteries": lotteries,
            "losers": losers,
            "raw_commit_json": raw_json,
        }

    def resolve_ai_only_repicks(self, losing_ai_teams: List[str]) -> List[dict]:
        """ユーザーが含まれない外れ指名を自動で繰り返し解決する。"""
        results = []
        current_losers = list(losing_ai_teams)
        while current_losers:
            if "自分" in current_losers:
                raise ValueError("ユーザーが落選に含まれているため自動解決できません。")
            ai_picks = self.decide_ai_picks(current_losers)
            h = self.commit_ai_picks(ai_picks)
            res = self.resolve_attempt(human_pick=None, expected_hash=h)
            results.append(res)
            current_losers = res["losers"]
        return results

    def get_pick_reason(self, team: str, player_name: Optional[str] = None, round_num: Optional[int] = None) -> List[dict]:
        """事前保存された指名理由と比較候補を照会する（後付け禁止）。"""
        found = []
        for h in self.state["history"]:
            if round_num is not None and h["round"] != round_num:
                continue
            pk = h["picks"].get(team)
            if not pk:
                continue
            if player_name is not None and pk["player"] != player_name:
                continue
            found.append({
                "round": h["round"],
                "attempt": h["attempt"],
                "team": team,
                "player": pk["player"],
                "version": pk["version"],
                "slot": pk["slot"],
                "comparisons": pk.get("comparisons", []),
                "reason": pk.get("reason", ""),
                "won": team in h["winners"],
            })
        return found

    # --- 本番表示フォーマッタ ---
    def format_roster_table(self, newly_acquired: Optional[set] = None) -> str:
        """行＝ポジション、列＝球団のMarkdown編成表を生成。今回獲得は太字、空きは「―」。"""
        newly = newly_acquired or set()

        def fmt(name: Optional[str]) -> str:
            if not name:
                return "―"
            return f"**{name}**" if name in newly else name

        def fmt_list(names: List[str]) -> str:
            if not names:
                return "―"
            return "、".join(fmt(n) for n in names)

        header = "| ポジション | " + " | ".join(TEAMS) + " |"
        sep = "|---|" + "|".join(["---"] * len(TEAMS)) + "|"
        lines = [header, sep]

        for pos in BATTER_POSITIONS:
            row = [fmt(self.state["rosters"][t]["野手"][pos]) for t in TEAMS]
            lines.append(f"| {pos} | " + " | ".join(row) + " |")

        for role in PITCHER_ROLES:
            row = [fmt_list(self.state["rosters"][t][role]) for t in TEAMS]
            lines.append(f"| {role} | " + " | ".join(row) + " |")

        # 未配置行（該当があるときのみ表示、または常時1行）
        unassigned_row = []
        for t in TEAMS:
            u = self.state["rosters"][t]["野手未配置"] + self.state["rosters"][t]["投手未配置"]
            unassigned_row.append(fmt_list(u))
        lines.append("| 未配置 | " + " | ".join(unassigned_row) + " |")

        return "\n".join(lines)

    def format_progress_line(self) -> str:
        parts = []
        for t in TEAMS:
            b, p, tot = self.team_counts(t)
            parts.append(f"{t}: 野{b}/9・投{p}/12(計{tot}/21)")
        return " / ".join(parts)

    def format_round_display(
        self,
        round_num: int,
        round_winners: Dict[str, dict],
        lotteries: List[dict],
        next_hash: Optional[str] = None,
        is_repick_for_human: bool = False,
    ) -> str:
        newly = {v["player"] for v in round_winners.values()}
        out = [f"### 第{round_num}巡 結果"]
        out.append("\n**① 今回の獲得選手**")
        for t in TEAMS:
            if t in round_winners:
                w = round_winners[t]
                out.append(f"- {t}：**{w['player']}**（{w['version']}／{w['slot']}）")
        if lotteries:
            out.append("- 競合抽選：" + " ／ ".join(
                f"{l['player']}（{'・'.join(l['contenders'])} → 当選：{l['winner']}）" for l in lotteries
            ))

        out.append("\n**② 全球団ポジション別編成表**\n")
        out.append(self.format_roster_table(newly))

        out.append("\n**③ 獲得人数の進捗**")
        out.append(self.format_progress_line())

        out.append("\n**④ 次巡のAI固定ハッシュと指名要求**")
        if self.state["completed"]:
            out.append("全21巡（126人）のドラフトが完了しました。")
        else:
            missing = "・".join(self.missing_batter_positions("自分")) or "なし"
            if is_repick_for_human:
                out.append(f"- 第{self.state['round']}巡 外れ指名（試行{self.state['attempt']}）")
            else:
                out.append(f"- 第{self.state['round']}巡 指名")
            out.append(f"- あなたの未充足野手枠：{missing}（先発登録 {self.starter_count('自分')}/{MAX_STARTERS}）")
            out.append(f"- AI事前固定ハッシュ（SHA-256）：`{next_hash}`")
            out.append("- あなたの指名選手（必要に応じて版・ポジション）を入力してください。")

        return "\n".join(out)


if __name__ == "__main__":
    dm = DraftManager()
    print("DraftManager 初期化完了:", dm.format_progress_line())
