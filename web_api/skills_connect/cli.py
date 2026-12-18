"""Command line for the local Axis Skills ledger."""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys

from . import adoption, evolver, ledger, mcp_server, profile_ops, queries
from .scanner import IncompleteBundle
from .paths import Roots

CONFIG = """[mcp_servers.axis_skills]
command = "axis-skills"
args = ["mcp"]"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def common(parser):
    for flag in ("--db", "--codex-home", "--agents-home", "--project"):
        parser.add_argument(flag, type=Path, default=argparse.SUPPRESS)
    for flag in ("--json", "--archived"):
        parser.add_argument(flag, action="store_true", default=argparse.SUPPRESS)


def parser():
    root = Parser(prog="axis-skills", allow_abbrev=False)
    common(root)
    commands = root.add_subparsers(dest="cmd", required=True)
    for cmd in ("scan", "audit", "inspect", "diff", "profile", "proposal", "evolve", "mode", "codex-config", "mcp"):
        sub = commands.add_parser(cmd, allow_abbrev=False)
        common(sub)
        if cmd in ("audit", "inspect"):
            sub.add_argument("--days", type=int, default=60)
        if cmd in ("inspect", "diff"):
            sub.add_argument("skill")
        if cmd == "diff":
            sub.add_argument("--a")
            sub.add_argument("--b")
        if cmd == "profile":
            actions = sub.add_subparsers(dest="action", required=True)
            actions.add_parser("list")
            actions.add_parser("export").add_argument("name")
            actions.add_parser("plan").add_argument("name")
            apply = actions.add_parser("apply", allow_abbrev=False)
            apply.add_argument("name")
            apply.add_argument("--approve-plan", required=True)
            actions.add_parser("rollback").add_argument("identity")
            save = actions.add_parser("set")
            save.add_argument("name")
            for option in ("--enable", "--disable"):
                save.add_argument(option, action="append", default=[])
        if cmd == "proposal":
            actions = sub.add_subparsers(dest="action", required=True)
            actions.add_parser("list")
            for action in ("approve", "reject"):
                actions.add_parser(action).add_argument("id", type=int)
        if cmd == "evolve":
            actions = sub.add_subparsers(dest="action", required=True)
            execute = actions.add_parser("run", allow_abbrev=False)
            execute.add_argument("--proposal", type=int, required=True)
            execute.add_argument("--suite", type=Path, required=True)
            execute.add_argument("--runner", choices=("mock", "openai", "anthropic", "codex-cli"), default="mock")
            execute.add_argument("--codex-bin", help="Local Codex executable (codex-cli only)")
            execute.add_argument("--candidate-file", type=Path)
            execute.add_argument("--candidates", type=int, choices=(1, 2, 3), default=1)
            execute.add_argument("--proxy", metavar="LOOPBACK_HTTP_URL")
            execute.add_argument("--temperature", type=float, default=0.0)
            execute.add_argument("--dry-run", action="store_true")
            execute.add_argument("--base-url")
            execute.add_argument("--model")
            execute.add_argument("--timeout", type=float, help="Seconds, 120 for Codex CLI, 30 for HTTP (max 300)")
            execute.add_argument("--micros-per-token", type=int)
            execute.add_argument("--max-output", type=int, default=2048)
            status = actions.add_parser("status")
            status.add_argument("identity", nargs="?")
            status.add_argument("--offset", type=int, default=0)
            actions.add_parser("diff").add_argument("identity")
            apply = actions.add_parser("apply", allow_abbrev=False)
            apply.add_argument("identity")
            apply.add_argument("--approve-sha256", required=True)
            actions.add_parser("rollback").add_argument("identity")
        if cmd == "mode":
            actions = sub.add_subparsers(dest="action", required=True)
            actions.add_parser("get")
            change = actions.add_parser("set")
            change.add_argument("mode", choices=ledger.MODES)
            change.add_argument("--max-calls", dest="maxCalls", type=int, default=0)
            change.add_argument("--max-tokens", dest="maxTokens", type=int, default=0)
            change.add_argument("--max-cost-micros", dest="maxCostMicros", type=int, default=0)
    return root


def summary(report):
    s = report["summary"]
    lines = [
        f"Codex · {report['days']} 天 | 目录 {s['total']} · 有效候选 {s['discovered']} · 备份 {s['backups']}",
        f"元数据 {s['metadataTokens']} Token · 正文 {s['bodyTokens']} Token",
        f"活跃自定义 {s['activeCustomTotal']} 份 / {s['activeCustomMetadataTokens']} Token · "
        f"停用 {s['hostDisabledCount']} 份 / {s['hostDisabledMetadataTokens']} Token · "
        f"精选缓存 {s['catalogCuratedCount']} 份 / {s['catalogCuratedMetadataTokens']} Token",
        f"启用范围内重复 {s['activeIdentical']} 组 · 分叉 {s['activeForks']} 组",
        f"重复 {s['identical']} 组 · 分叉 {s['forks']} 组 · 触发重叠 {s['overlaps']} 对",
        f"其中跨根目录重复 {s['crossRootIdentical']} 组 · 分叉 {s['crossRootForks']} 组",
        f"E2 {s['active']} · 未见信号 {s['zero']} · 高占用未见信号 {s['highContextZero']}",
        f"日志 {report['coverage']['logFiles']} · 跳过行 {report['coverage']['skippedLines']}",
        report["notice"], "元数据占用前 15 项"]
    lines += [f"{i['metadataTokens']:>6}  {i['name']} ({i['sourceAlias']})" for i in report["top15"]]
    lines += [f"{g['kind']}  {g['name']}" for g in report["duplicates"]]
    lines += [f"建议 {len(report['suggestions'])} 条 · --json 查看清单、冲突及待复核项"]
    if not s["total"]:
        lines.append("尚无快照。请先运行 axis-skills scan。")
    return "\n".join(lines)


def run(args, db, roots):
    scope = roots.scope_id
    match args.cmd:
        case "scan":
            return ledger.scan(db, roots)
        case "audit":
            result = queries.report(db, scope, args.days)
            return result if getattr(args, "json", False) else summary(result)
        case "inspect":
            versions = queries.versions(db, scope, args.skill)
            return {"versions": versions, "current": [i for i in queries.report(db, scope, args.days)["items"]
                     if args.skill in (i["name"], i["skillKey"])]}
        case "diff":
            return queries.diff(db, scope, args.skill, args.a, args.b)
        case "proposal":
            if args.action == "list":
                return ledger.proposals(db, scope, pending=False)
            return ledger.decide(db, scope, args.id, "APPROVED" if args.action == "approve" else "REJECTED")
        case "evolve":
            if args.action == "run":
                return evolver.run(db, roots, args.proposal, args.suite, args.runner, args.candidate_file,
                                   args.dry_run, base_url=args.base_url, model=args.model, timeout=args.timeout,
                                   micros_per_token=args.micros_per_token, max_output=args.max_output,
                                   candidates=args.candidates, proxy=args.proxy, temperature=args.temperature,
                                   codex_bin=args.codex_bin)
            if args.action == "status":
                return queries.runs(db, scope, args.identity, args.offset)
            if args.action == "diff":
                return adoption.diff(db, scope, args.identity)
            if args.action == "apply":
                return adoption.apply(db, roots, args.identity, args.approve_sha256)
            return adoption.rollback(db, roots, args.identity)
        case "profile":
            if args.action == "plan":
                return profile_ops.plan(db, roots, args.name)
            if args.action == "apply":
                return profile_ops.apply(db, roots, args.name, args.approve_plan)
            if args.action == "rollback":
                return profile_ops.rollback(db, roots, args.identity)
            if args.action == "set":
                return ledger.save_profile(db, scope, args.name, args.enable, args.disable)
            return ledger.profiles(db, scope, getattr(args, "name", None))
        case "mode":
            if args.action == "set":
                return ledger.set_mode(db, scope, {k: vars(args)[k] for k in ("mode", *ledger.CAPS)})
            return ledger.mode(db, scope)
        case "mcp":
            mcp_server.serve(db, scope, sys.stdin.buffer, sys.stdout.buffer, roots=roots)


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        if args.cmd == "codex-config":
            print(CONFIG)
            return 0
        roots = Roots.local(*(getattr(args, k, None) for k in ("codex_home", "agents_home", "project")),
                            archived=getattr(args, "archived", False))
        write = args.cmd in ("scan", "mcp") or getattr(args, "action", None) in {
            "set", "approve", "reject", "run", "apply", "rollback"}
        with ledger.connect(roots, getattr(args, "db", None), readonly=not write, existing=args.cmd == "mcp") as db:
            data = run(args, db, roots)
        if data is not None:
            text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
            sys.stdout.buffer.write((text+"\n").encode("utf8"))
        return 0
    except (ValueError, OSError, sqlite3.Error, IncompleteBundle, re.error):
        print("Axis Skills: invalid arguments, protected path or unavailable ledger. See --help.", file=sys.stderr)
        return 1
