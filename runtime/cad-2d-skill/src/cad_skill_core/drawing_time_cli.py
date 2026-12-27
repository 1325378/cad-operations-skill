"""Optional export properties and read-only planning. Never prompt on stdin."""
from __future__ import annotations

from argparse import Namespace
from pathlib import Path

_OUTPUTS = (
    "generate", "run", "revise", "generate-civil", "generate-sld", "generate-hvac",
    "generate-pavement", "generate-wwtp", "bridge-suite", "reconstruct-tianzheng",
    "project-step", "project-3d", "generate-3d", "enterprise-pack", "fixture-change",
)


def add_time_options(commands) -> None:
    plan = commands.add_parser("plan-time", help="estimate drafting effort without changing the drawing")
    plan.add_argument("source", type=Path, nargs="?", help="DXF or DWG, omit when planning from counts")
    plan.add_argument("--sheet", type=str.upper, choices=("A0", "A1", "A2", "A3", "A4"))
    plan.add_argument("--views", type=int, help="number of views")
    plan.add_argument("--geometry", type=int, help="approximate count of part geometry entities")
    plan.add_argument("--dimensions", type=int, help="number of dimensions")
    plan.add_argument("--details", type=int, help="hatches, tolerances, tables, leaders and complex details")
    plan.add_argument("--json", action="store_true", dest="as_json")
    tool = commands.add_parser("drawing-time", help="check drawing times or prepare a new ASCII DXF copy")
    tool.add_argument("source", type=Path)
    tool.add_argument("--out", type=Path, help="new DXF path; omit for read-only inspection")
    tool.add_argument("--compensate-from", type=Path, metavar="DWG",
                      help="DWG just converted from source, to measure save overhead")
    tool.add_argument("--json", action="store_true", dest="as_json")
    for name in (*_OUTPUTS, "drawing-time"):
        group = commands.choices[name].add_argument_group("Drawing time / 图纸时间")
        group.add_argument("--created-at", help="local YYYY-MM-DD HH:MM[:SS], optional UTC offset")
        group.add_argument("--drawing-duration", help="total H:MM:SS, e.g. 00:07:42 or 7分42秒")
        group.add_argument("--auto-time", action="store_true", help="use automatic time values (default for drafting)")


def _publishes(args: Namespace) -> bool:
    if args.command == "drawing-time":
        return args.out is not None
    if args.command == "revise":
        return not args.dry_run
    if args.command == "enterprise-pack":
        return args.action == "apply"
    if args.command == "project-3d":
        return args.action in {"project-hlr", "project-analytic-hlr"}
    if args.command == "generate-wwtp":
        return args.mode not in {"storm-routing", "lp-inverts", "optimize-storm"}
    if args.command == "bridge-suite":
        return not args.calc_only and not args.lookup_bar
    if args.command == "fixture-change":
        return args.mode == "propagate"
    return args.command in _OUTPUTS


def time_plan(args: Namespace) -> dict:
    from .drawing_effort import plan_from_counts

    supplied = {key: getattr(args, key) for key in ("sheet", "views", "geometry", "dimensions", "details")
                if getattr(args, key) is not None}
    if args.source is None:
        if "sheet" not in supplied:
            raise ValueError("请指定 DXF 或 DWG 文件，或用 --sheet 指定计划图幅")
        return plan_from_counts(**supplied)
    if supplied:
        raise ValueError("请单独使用图纸文件或计划参数，不能混用")
    from .delivery_copy import plan_drawing_file

    return plan_drawing_file(args.source)


def cli_choice(args: Namespace) -> tuple[str | None, str | None]:
    created, duration = args.created_at, args.drawing_duration
    explicit = created is not None or duration is not None
    if explicit and args.auto_time:
        raise ValueError("--auto-time 不能和自定义时间一起使用。")
    if args.command == "drawing-time" and args.compensate_from and not args.out:
        raise ValueError("--compensate-from 需要 --out 指定新 DXF。")
    if explicit and args.command != "drawing-time" and not _publishes(args):
        raise ValueError("该操作不发布图纸，无法指定图纸时间。")
    return created, duration
