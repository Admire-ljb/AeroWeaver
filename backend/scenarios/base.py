"""Base schema and prompt builders for declarative tactical Scenario Packs.

Each scenario pack unifies:
  - Merged task + rules-of-engagement (ROE) constraints for the commander (Call 1)
  - Per-role allowed skills, planning rules, and replan recovery hints (Calls 3 & 4)
  - Execution boundaries (e.g., whether movement_budget applies, which skills are
    handled deterministically by behavior-tree loops instead of generic LLM replanning)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import yaml


@dataclass(frozen=True)
class RoleSpec:
    """Per-airframe role contract inside a scenario pack."""

    key: str
    label: str
    allowed_skills: tuple[str, ...]
    default_task: str
    default_plan: tuple[dict, ...]
    planning_rule: str = ""
    replan_rule: str = ""
    target_policy: str = "none"

    @classmethod
    def from_dict(cls, key: str, raw: dict) -> "RoleSpec":
        raw = dict(raw or {})
        default_plan = tuple(
            dict(step) for step in (raw.get("default_plan") or []) if isinstance(step, dict)
        )
        return cls(
            key=str(key),
            label=str(raw.get("label") or key),
            allowed_skills=tuple(str(s) for s in (raw.get("allowed_skills") or [])),
            default_task=str(raw.get("default_task") or "").strip(),
            default_plan=default_plan,
            planning_rule=str(raw.get("planning_rule") or "").strip(),
            replan_rule=str(raw.get("replan_rule") or "").strip(),
            target_policy=str(raw.get("target_policy") or "none").strip(),
        )


@dataclass(frozen=True)
class ScenarioPack:
    """Self-contained scenario configuration: ROE + skills + prompt contracts."""

    scenario_id: str
    name: str
    short_name: str
    summary: str
    coordinate_unit: str = "km"
    coordinate_origin: str = "原点在红方节点簇中心"
    supports_movement_budget: bool = False
    keywords: tuple[str, ...] = ()
    target_header: str = "敌方（红方）地面节点："
    roe_rules: tuple[str, ...] = ()
    decomposition_rules: tuple[str, ...] = ()
    bt_self_healing_skills: frozenset[str] = field(default_factory=frozenset)
    roles: dict[str, RoleSpec] = field(default_factory=dict)
    metrics: tuple[dict, ...] = ()
    termination_conditions: tuple[dict, ...] = ()
    mission_summary: str = ""

    @classmethod
    def from_dict(cls, raw: dict) -> "ScenarioPack":
        raw = dict(raw or {})
        roles = {
            str(role_key): RoleSpec.from_dict(str(role_key), spec)
            for role_key, spec in (raw.get("roles") or {}).items()
            if isinstance(spec, dict)
        }
        return cls(
            scenario_id=str(raw["scenario_id"]).strip().lower(),
            name=str(raw.get("name") or raw["scenario_id"]).strip(),
            short_name=str(raw.get("short_name") or raw["scenario_id"]).strip().upper(),
            summary=str(raw.get("summary") or "").strip(),
            coordinate_unit=str(raw.get("coordinate_unit") or "km").strip(),
            coordinate_origin=str(raw.get("coordinate_origin") or "").strip(),
            supports_movement_budget=bool(raw.get("supports_movement_budget", False)),
            keywords=tuple(str(k).lower() for k in (raw.get("keywords") or [])),
            target_header=str(raw.get("target_header") or "敌方（红方）地面节点：").strip(),
            roe_rules=tuple(str(r).strip() for r in (raw.get("roe_rules") or []) if str(r).strip()),
            decomposition_rules=tuple(
                str(r).strip() for r in (raw.get("decomposition_rules") or []) if str(r).strip()
            ),
            bt_self_healing_skills=frozenset(
                str(s).strip() for s in (raw.get("bt_self_healing_skills") or []) if str(s).strip()
            ),
            roles=roles,
            metrics=tuple(dict(m) for m in (raw.get("metrics") or []) if isinstance(m, dict)),
            termination_conditions=tuple(
                dict(c) for c in (raw.get("termination_conditions") or []) if isinstance(c, dict)
            ),
            mission_summary=str(raw.get("mission_summary") or "").strip(),
        )

    def role_spec(self, role_key: str) -> RoleSpec | None:
        return self.roles.get(str(role_key or "").strip())

    def allowed_skills_for(self, role_key: str) -> list[str]:
        spec = self.role_spec(role_key)
        return list(spec.allowed_skills) if spec else []

    def build_commander_brief(
        self,
        roster_lines: list[str],
        lost_ids: list[str],
        node_lines: list[str],
        *,
        alive_count: int | None = None,
    ) -> str:
        """Render the unified scenario brief + merged ROE (single source of truth)."""
        count = len(roster_lines) if alive_count is None else alive_count
        lost_line = f"已损失（本任务不派任务）：{'、'.join(lost_ids)}\n" if lost_ids else ""
        coord_note = f"位置单位为{self.coordinate_unit}" + (
            f"，{self.coordinate_origin}" if self.coordinate_origin else ""
        )
        roe_lines = "\n".join(f"{idx}. {rule}" for idx, rule in enumerate(self.roe_rules, start=1))
        parts = [
            f"【{self.short_name} 战场想定与交战规则】",
            f"我方（蓝方）{count} 架固定翼无人机在空（编成如下）；{coord_note}。",
            "\n".join(roster_lines),
        ]
        if lost_line:
            parts.append(lost_line.rstrip())
        parts.extend([
            self.target_header,
            "\n".join(node_lines),
            "交战与任务分解规则（严格遵守）：\n" + roe_lines,
        ])
        return "\n".join(parts)

    def build_commander_prompt(self, *, force_mission: bool, brief_text: str) -> str:
        """Build the Call 1 commander system prompt with merged ROE (no dual-rule conflicts)."""
        mode_rule = (
            "操作员已明确选择执行模式：返回 type=mission。"
            if force_mission
            else "请自行判断输入是对话/提问，还是可执行的全局任务。"
        )
        chat_block = (
            ""
            if force_mission
            else '对话场景只返回 JSON：\n{"type":"chat","reply":"简短的中文回答"}\n\n'
        )
        output_rules = "\n".join(f"- {rule}" for rule in self.decomposition_rules)
        return (
            "你是 AI 智能参谋，负责根据【当前想定与交战规则】将指挥官意图分解为各机子任务。\n"
            "你没有物理机体与技能执行器，严禁输出技能名、航路点、坐标、速度或飞行指令。\n"
            f"{mode_rule}\n\n"
            f"{chat_block}"
            f"{self.name}只返回单个合法 JSON 对象（不得包含解释文字或多余字段）：\n"
            "{\n"
            '  "type":"mission",\n'
            '  "description":"面向指挥官的任务描述，简体中文，不超过60字",\n'
            '  "assignments":[\n'
            '    {"robot_id":"UAV_1","task":"简体中文一句话可执行子任务，不超过40字"}\n'
            "  ]\n"
            "}\n\n"
            f"输出格式要求：\n{output_rules}\n\n"
            f"{brief_text}"
        )

    def build_agent_system_prompt(
        self,
        robot_id: str,
        role_key: str,
        skill_summary: str,
        *,
        replan: bool = False,
    ) -> str:
        """Build a clean, contradiction-free JSON-only system prompt for Calls 3 & 4."""
        spec = self.role_spec(role_key)
        callsign = spec.label if spec else "无人机"
        if replan:
            header = (
                f"你是 {robot_id}（{callsign}，{self.name}）。"
                "刚才执行的技能步骤失败，请结合错误原因从可用技能中选择恢复或替代动作。"
            )
            rule_line = spec.replan_rule if (spec and spec.replan_rule) else ""
        else:
            header = (
                f"你是 {robot_id}（{callsign}，{self.name}），独立自主规划，只控制本机。"
                "指挥官已批准当前任务，请直接从可用技能中选择执行计划。"
            )
            rule_line = spec.planning_rule if (spec and spec.planning_rule) else ""

        lines = [
            header,
            "严禁输出解释文字、Markdown 标题、提问或使用列表之外的技能；只输出一个合法 JSON 对象。",
            "",
            "## 可用技能",
            skill_summary or "(无)",
        ]
        if rule_line:
            lines.extend(["", "## 本机约束", rule_line])
        lines.extend([
            "",
            "## 输出格式（严格 JSON，不要附加任何文字）",
            f'{{"plan": [{{"step": 1, "skill": "技能名", "robot": "{robot_id}", "parameters": {{}}}}]}}',
        ])
        return "\n".join(lines)

    def build_agent_user_prompt(
        self,
        *,
        task: str,
        state_summary: str,
        peer_summary: str = "",
        extra_lines: list[str] | None = None,
    ) -> str:
        """Build a concise, high-signal user message for Call 3."""
        blocks = [f"本机状态：{state_summary}"]
        if peer_summary:
            blocks.append(f"友机编成：{peer_summary}")
        blocks.append(f"受领任务：{task}")
        if extra_lines:
            blocks.extend(extra_lines)
        blocks.append("请立即输出 JSON 执行计划。")
        return "\n".join(blocks)

    def build_replan_user_prompt(
        self,
        *,
        task: str,
        state_summary: str,
        peer_summary: str = "",
        history_str: str,
        failed_skill: str,
        failed_error: str,
    ) -> str:
        """Build a concise, unit-explicit user message for Call 4 error recovery."""
        blocks = [f"本机与战场状态：\n{state_summary}"]
        if peer_summary:
            blocks.append(f"友机编成：{peer_summary}")
        blocks.append(f"原任务：{task}")
        blocks.append(f"失败步骤：{failed_skill} -> {failed_error}")
        if history_str:
            blocks.append(f"已执行步骤：\n{history_str}")
        blocks.append("请仅输出下一步恢复的 JSON 计划，不要重复已成功步骤，不要输出分析文字。")
        return "\n".join(blocks)


def load_scenario_pack(path: str | Path) -> ScenarioPack:
    """Load one ScenarioPack from a YAML file."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid scenario pack YAML: {path}")
    return ScenarioPack.from_dict(data)
