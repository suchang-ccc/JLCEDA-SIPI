"""Read the task graph and print available work or a single handoff. No remote writes."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = "suchang-ccc/JLCEDA-SIPI"
TASKS = Path(__file__).resolve().parents[1] / "docs" / "TASKS.md"


@dataclass(frozen=True)
class Card:
    key: str
    title: str
    stage: str
    hours: int
    deps: tuple[str, ...]
    body: str


def load_cards():
    text = TASKS.read_text(encoding="utf-8")
    cards = {}
    for block in re.split(r"(?m)^### ", text)[1:]:
        head, content = block.split("\n", 1)
        key, title = head.split(" ", 1)
        body = content.split("\n## ", 1)[0].strip()
        fields = dict(re.findall(r"(?m)^- (\S+?)：(.+)$", body))
        if key in cards or not re.fullmatch(r"[A-Z]\d\d", key):
            raise ValueError(f"无效或重复的任务号：{key}")
        if not all(fields.get(k) for k in ("计划", "依赖", "写入", "实施", "验收")):
            raise ValueError(f"{key} 缺少派工字段")
        stage, _, hours, _ = fields["计划"].split(" / ")
        if stage not in {"M1", "M2", "M3", "M4", "E"} or not re.fullmatch(r"[1-9]\d*h", hours):
            raise ValueError(f"{key} 计划格式错误")
        deps = () if fields["依赖"] == "无" else tuple(fields["依赖"].split())
        # Cards are topologically ordered: this also rules out cycles and self-dependencies.
        for dep in deps:
            if dep not in cards or (stage != "E" and cards[dep].stage == "E"):
                raise ValueError(f"{key} 非法前置项：{dep}")
        cards[key] = Card(key, title, stage, int(hours[:-1]), deps, body)
    if not cards:
        raise ValueError("未解析到任务")
    return cards


def github_state(cards):
    raw = subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"repos/{REPO}/issues?state=all&per_page=100"]
    )
    issues = {}
    for page in json.loads(raw):
        for issue in page:
            if "pull_request" in issue:
                continue
            hit = re.match(r"^\[([A-Z]\d\d)\] ", issue["title"])
            if not hit or hit[1] not in cards:
                continue
            key = hit[1]
            if key in issues:
                raise ValueError(f"存在同号 Issue：{key}，请人工核对")
            issues[key] = issue
    if cards.keys() - issues.keys():
        raise ValueError(f"远端缺少任务：{sorted(cards.keys() - issues.keys())}")
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--github", action="store_true", help="通过 gh 读取完成状态和指派人")
    source.add_argument("--done", nargs="+", default=[], help="离线模拟已完成的卡号")
    parser.add_argument("--task", help="打印单卡交接说明，如 N01")
    parser.add_argument("--extras", action="store_true", help="候选列表包含 E 扩展")
    args = parser.parse_args()
    cards = load_cards()
    issues = github_state(cards) if args.github else {}
    done = set(args.done) | {k for k, v in issues.items()
                             if v["state"] == "closed" and v["state_reason"] == "completed"}
    unknown = (done | ({args.task} if args.task else set())) - cards.keys()
    if unknown:
        parser.error(f"未知任务号：{sorted(unknown)}")
    for key in sorted(done):
        if set(cards[key].deps) - done:
            parser.error(f"{key} 标记已完成但前置卡未全部完成，请核实")
    if not args.task:
        print("仅按依赖筛选。派发前核对留言、未合并 PR、硬件权限和文件冲突。")
    for card in cards.values():
        issue = issues.get(card.key)
        missing = [k for k in card.deps if k not in done]
        status = ("已完成" if card.key in done else
                  "关闭但非已完成" if issue and issue["state"] != "open" else
                  "已有指派" if issue and issue["assignees"] else
                  "前置未完成：" + " ".join(missing) if missing else "前置已满足")
        label = f"{card.key} {card.title}"
        if args.task:
            if args.task != card.key:
                continue
            print(f"项目 {REPO}，仅负责 {label}。状态：{status}。")
            if issue:
                print(issue["html_url"])
            print("先读 AGENTS.md、docs/TDD.md 对应章节和 TARGET_ACCEPTANCE.md。")
            print("核实前置合并、分派及权限；有阻塞先报告，不自行扩权。pkg/ = src/jlceda_sipi/。")
            print(card.body)
            print("限卡内文件，附复现命令、结果、反例、未验证项和下游交接；未经授权不发布或操作硬件。")
        elif status == "前置已满足" and (args.extras or card.stage != "E"):
            print(f"{card.stage:2}  {card.hours:2}h  {label}", issue["html_url"] if issue else "")


if __name__ == "__main__":
    # A pipe to PowerShell/clipboard must preserve Chinese task text on Windows.
    for stream in (sys.stdout, sys.stderr):
        if not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"派工检查失败：{exc}")
