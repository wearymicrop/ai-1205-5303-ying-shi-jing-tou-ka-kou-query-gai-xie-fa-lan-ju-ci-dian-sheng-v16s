"""Dataclass-driven CLI subcommand registry for cinema lens mount query rewriting."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .cine_rewrite_scorer.service import CineRewriteScorerService
from .core.catalog_wal import CatalogWalStore
from .flange_unit_norm.service import FlangeUnitNormService
from .mount_graph_catalog.service import MountGraphCatalogService
from .mount_release_switch.contracts import ReleasePublishRequest
from .mount_release_switch.service import MountReleaseSwitchService
from .optic_token_scanner.service import OpticTokenScannerService
from .optic_trace_ledger.service import OpticTraceLedgerService
from .vignette_ban_fence.service import VignetteBanFenceService


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass
class EngineRuntime:
    """Bundled 7-module runtime wired over a single CatalogWalStore."""

    wal: CatalogWalStore
    scanner: OpticTokenScannerService
    normalizer: FlangeUnitNormService
    release_ctrl: MountReleaseSwitchService
    graph_catalog: MountGraphCatalogService
    ban_fence: VignetteBanFenceService
    scorer: CineRewriteScorerService
    ledger: OpticTraceLedgerService

    @classmethod
    def bootstrap(cls, db_path: str | Path, policy_path: str | Path, seed_path: str | Path) -> "EngineRuntime":
        policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
        seed = json.loads(Path(seed_path).read_text(encoding="utf-8"))
        wal = CatalogWalStore(db_path)
        release_ctrl = MountReleaseSwitchService(wal, policy)
        active = release_ctrl.ensure_seed_edition(seed)
        scanner = OpticTokenScannerService()
        normalizer = FlangeUnitNormService(active.payload.get("mounts", []))
        graph_catalog = MountGraphCatalogService(release_ctrl)
        ban_fence = VignetteBanFenceService(release_ctrl)
        scorer = CineRewriteScorerService(release_ctrl)
        ledger = OpticTraceLedgerService(wal)
        return cls(
            wal=wal,
            scanner=scanner,
            normalizer=normalizer,
            release_ctrl=release_ctrl,
            graph_catalog=graph_catalog,
            ban_fence=ban_fence,
            scorer=scorer,
            ledger=ledger,
        )

    def run_rewrite_pipeline(
        self,
        query_id: str,
        raw_query: str,
        target_body: str | None = None,
        target_sensor: str | None = None,
        lens_image_circle_mm: str | None = None,
        rear_protrusion_mm: str | None = None,
    ) -> dict[str, Any]:
        active = self.release_ctrl.active_edition()
        if active is not None:
            self.normalizer.load_mount_lexicon(active.payload.get("mounts", []))
        scan = self.scanner.scan(raw_query)
        norm = self.normalizer.normalize(
            scan,
            target_body=target_body,
            target_sensor=target_sensor,
            lens_image_circle_mm=lens_image_circle_mm,
            rear_protrusion_mm=rear_protrusion_mm,
        )
        beam = self.graph_catalog.expand(norm)
        fence = self.ban_fence.evaluate(norm, beam)
        verdict = self.scorer.score(norm, beam, fence)
        trace = self.ledger.record(query_id=query_id, raw_query=raw_query, verdict=verdict, fence=fence)
        return {
            "query_id": query_id,
            "scan": scan.to_dict(),
            "normalized": norm.to_dict(),
            "beam": beam.to_dict(),
            "fence": fence.to_dict(),
            "verdict": verdict.to_dict(),
            "trace": trace.to_dict(),
        }


@dataclass(frozen=True)
class SubcommandSpec:
    """Declarative CLI subcommand registration entry."""

    name: str
    help_text: str
    configure_parser: Callable[[argparse.ArgumentParser], None]
    handler: Callable[[argparse.Namespace, EngineRuntime, Path], dict[str, Any]]


def _run_sample_batch(runtime: EngineRuntime, sample_file: Path) -> list[dict[str, Any]]:
    rows = json.loads(sample_file.read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    for row in rows:
        results.append(
            runtime.run_rewrite_pipeline(
                query_id=str(row["query_id"]),
                raw_query=str(row["raw_query"]),
                target_body=row.get("target_body"),
                target_sensor=row.get("target_sensor"),
                lens_image_circle_mm=row.get("lens_image_circle_mm"),
                rear_protrusion_mm=row.get("rear_protrusion_mm"),
            )
        )
    return results


def _handle_demo(_args: argparse.Namespace, runtime: EngineRuntime, root: Path) -> dict[str, Any]:
    outputs = _run_sample_batch(runtime, root / "sample_data" / "cine_queries_normal.json")
    return {
        "mode": "demo",
        "edition": runtime.release_ctrl.active_edition().to_summary(),  # type: ignore[union-attr]
        "processed": len(outputs),
        "results": outputs,
        "ledger_summary": runtime.ledger.summary().to_dict(),
    }


def _handle_degraded(_args: argparse.Namespace, runtime: EngineRuntime, root: Path) -> dict[str, Any]:
    outputs = _run_sample_batch(runtime, root / "sample_data" / "cine_queries_degraded.json")
    return {
        "mode": "degraded",
        "edition": runtime.release_ctrl.active_edition().to_summary(),  # type: ignore[union-attr]
        "processed": len(outputs),
        "results": outputs,
        "ledger_summary": runtime.ledger.summary().to_dict(),
    }


def _handle_rewrite(args: argparse.Namespace, runtime: EngineRuntime, _root: Path) -> dict[str, Any]:
    return runtime.run_rewrite_pipeline(
        query_id=args.query_id,
        raw_query=args.query,
        target_body=args.target_body,
        target_sensor=args.target_sensor,
        lens_image_circle_mm=args.circle_mm,
        rear_protrusion_mm=args.rear_mm,
    )


def _handle_release(args: argparse.Namespace, runtime: EngineRuntime, _root: Path) -> dict[str, Any]:
    active = runtime.release_ctrl.active_edition()
    if active is None:
        raise RuntimeError("No active edition in WAL store")
    if args.rollback_to:
        res = runtime.release_ctrl.rollback(args.rollback_to, expected_edition=args.expected_edition)
    else:
        req = ReleasePublishRequest(
            edition_id=args.edition_id,
            effective_from=args.effective_from,
            effective_until=args.effective_until,
            mounts=list(active.payload.get("mounts", [])),
            adapter_edges=list(active.payload.get("adapter_edges", [])),
            ban_rules=list(active.payload.get("ban_rules", [])),
            policy_overrides={"temperature": args.temperature} if args.temperature else {},
            expected_edition=args.expected_edition or active.edition_id,
        )
        res = runtime.release_ctrl.publish(req)
    sync_state = runtime.graph_catalog.sync_state()
    return {
        "release": res.to_dict(),
        "catalog_sync": sync_state.to_dict(),
    }


def _cfg_empty(_parser: argparse.ArgumentParser) -> None:
    return None


def _cfg_rewrite(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--query", required=True, help="Raw cinema lens mount query")
    parser.add_argument("--query-id", default="CLI-Q1")
    parser.add_argument("--target-body", default=None)
    parser.add_argument("--target-sensor", default=None)
    parser.add_argument("--circle-mm", default=None)
    parser.add_argument("--rear-mm", default=None)


def _cfg_release(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--edition-id", default="ed-2026.12.02")
    parser.add_argument("--effective-from", default="2026-12-15T00:00:00+00:00")
    parser.add_argument("--effective-until", default="2027-02-01T00:00:00+00:00")
    parser.add_argument("--expected-edition", default=None)
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--rollback-to", default=None)


SUBCOMMAND_REGISTRY: tuple[SubcommandSpec, ...] = (
    SubcommandSpec("demo", "Run normal cinema mount query rewrite demo", _cfg_empty, _handle_demo),
    SubcommandSpec("degraded", "Run degraded flange/vignette/OOD queries", _cfg_empty, _handle_degraded),
    SubcommandSpec("rewrite", "Rewrite a single lens mount query", _cfg_rewrite, _handle_rewrite),
    SubcommandSpec("release", "Publish or roll back flange lexicon edition", _cfg_release, _handle_release),
)


def build_parser() -> argparse.ArgumentParser:
    root = _default_project_root()
    parser = argparse.ArgumentParser(prog="lens-mount-query", description="Cinema lens mount query rewriter CLI")
    parser.add_argument("--db-path", default=os.environ.get("LENS_MOUNT_DB_PATH", ""))
    parser.add_argument(
        "--policy-path",
        default=os.environ.get("LENS_MOUNT_POLICY_PATH", str(root / "configs" / "mount_lexicon_policy.json")),
    )
    parser.add_argument(
        "--seed-path",
        default=os.environ.get("LENS_MOUNT_SEED_PATH", str(root / "sample_data" / "mount_lexicon_seed.json")),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for spec in SUBCOMMAND_REGISTRY:
        sub_p = sub.add_parser(spec.name, help=spec.help_text)
        spec.configure_parser(sub_p)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = _default_project_root()
    handlers = {spec.name: spec.handler for spec in SUBCOMMAND_REGISTRY}
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        db_path = args.db_path
        if not db_path:
            tmp_ctx = tempfile.TemporaryDirectory()
            db_path = str(Path(tmp_ctx.name) / "cli_lens_mount.db")
        runtime = EngineRuntime.bootstrap(db_path, args.policy_path, args.seed_path)
        payload = handlers[args.command](args, runtime, root)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
