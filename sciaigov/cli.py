"""Developer CLI for GitHub-savvy users: local asset validation & scoped promotion branch helper."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sciaigov.models import AssetEnvelope, MaturityState
from sciaigov.validators import ValidationContext, run_validations


def cmd_validate(asset_dir: Path, target: MaturityState) -> int:
    if not asset_dir.is_dir():
        print(f"Error: directory '{asset_dir}' does not exist", file=sys.stderr)
        return 1
    env_path = asset_dir / "asset.yaml"
    if not env_path.is_file():
        print(f"Error: '{env_path}' not found", file=sys.stderr)
        return 1
    env = AssetEnvelope.from_yaml(env_path.read_text(encoding="utf-8"))
    files: dict[str, bytes] = {}
    for p in asset_dir.rglob("*"):
        if p.is_file():
            rel = p.relative_to(asset_dir).as_posix()
            files[f"assets/{env.kind}/{env.id}/{rel}"] = p.read_bytes()

    report = run_validations(
        ValidationContext(
            community_slug=env.community,
            asset_kind=env.kind,
            asset_id=env.id,
            target_maturity=target,
            files=files,
            changed_paths=list(files.keys()),
        )
    )
    for c in report.checks:
        mark = "PASS" if c.passed else "FAIL"
        print(f"[{mark}] {c.name}: {c.message}")
    print(f"\nSummary: {report.summary}")
    return 0 if report.passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sciaigov", description="SciAIGov developer CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Run platform guardrails locally on an asset directory")
    p_val.add_argument("asset_dir", type=Path, help="Path to assets/<kind>/<asset_id> directory")
    p_val.add_argument(
        "--target",
        default="PUBLIC",
        choices=[m.value for m in MaturityState],
        help="Target maturity level to validate against",
    )

    args = parser.parse_args(argv)
    if args.command == "validate":
        return cmd_validate(args.asset_dir, MaturityState(args.target))
    return 1


if __name__ == "__main__":
    sys.exit(main())
