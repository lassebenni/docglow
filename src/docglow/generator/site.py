"""Static site generator — orchestrates artifact loading, transformation, and bundling."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from docglow.artifacts.loader import load_artifacts
from docglow.config import load_config
from docglow.generator.bundle import bundle_site
from docglow.generator.data import build_docglow_data

logger = logging.getLogger(__name__)


def generate_site(
    project_dir: Path,
    target_dir: Path | None = None,
    output_dir: Path | None = None,
    *,
    static: bool = False,
    profiling_enabled: bool = False,
    profiling_adapter: str | None = None,
    profiling_connection: dict[str, Any] | None = None,
    profiling_sample_size: int | None = None,
    profiling_cache: bool = True,
    ai_enabled: bool = False,
    title: str | None = None,
    select: str | None = None,
    exclude: str | None = None,
    column_lineage_enabled: bool = False,
    column_lineage_select: str | None = None,
    column_lineage_depth: int | None = None,
    exclude_packages: bool = True,
    slim: bool = False,
    head_script: str | None = None,
    column_lineage_workers: int | None = None,
    enable_erd: bool = False,
    sample_data_dir: Path | None = None,
    docs_dir: Path | None = None,
    exposure_field_lineage_path: Path | None = None,
    powerbi_model_path: Path | None = None,
    powerbi_exposure: str | None = None,
    term_aliases_path: Path | None = None,
    incidents_path: Path | None = None,
) -> tuple[Path, float]:
    """Generate the docglow static site.

    Args:
        project_dir: Path to the dbt project root.
        target_dir: Path to the dbt target directory.
        output_dir: Where to write the generated site. Defaults to target/docglow.
        static: If True, bundle everything into a single index.html.
        profiling_enabled: Whether column profiling data is included.
        profiling_adapter: Database adapter (duckdb, postgres, snowflake).
        profiling_connection: Connection params for the adapter.
        profiling_sample_size: Max rows to sample per model.
        profiling_cache: Whether to cache profiling results.
        ai_enabled: Whether to enable the AI chat panel.
        title: Custom site title.
        select: Only include models matching this pattern.
        exclude: Exclude models matching this pattern.

    Returns:
        Path to the output directory.
    """
    resolved_output = output_dir or (project_dir / "target" / "docglow")
    resolved_output.mkdir(parents=True, exist_ok=True)

    logger.info("Loading dbt artifacts...")
    artifacts = load_artifacts(project_dir, target_dir)

    # Load project config for layer ordering etc.
    config = load_config(project_dir)

    logger.info("Building data payload...")
    docglow_data = build_docglow_data(
        artifacts,
        profiling_enabled=profiling_enabled,
        ai_enabled=ai_enabled,
        select=select,
        exclude=exclude,
        layer_config=config.lineage_layers,
        ui_config=config.ui,
        column_lineage_enabled=column_lineage_enabled,
        column_lineage_select=column_lineage_select,
        column_lineage_depth=column_lineage_depth,
        column_lineage_cache_dir=resolved_output,
        column_lineage_workers=column_lineage_workers,
        exclude_packages=exclude_packages,
        slim=slim,
        enable_erd=enable_erd,
        exposure_field_lineage_path=exposure_field_lineage_path,
        powerbi_model_path=powerbi_model_path,
        powerbi_exposure=powerbi_exposure,
        term_aliases_path=term_aliases_path,
    )

    # Run column insights if enabled
    if config.insights.enabled:
        from docglow.insights import enrich_columns
        from docglow.lineage.column_parser import detect_dialect

        logger.info("Running column insights...")
        enrich_columns(
            docglow_data,
            description_mode=config.insights.descriptions,
            dialect=detect_dialect(artifacts.manifest.metadata.adapter_type),
        )

    # Run profiling if enabled
    if profiling_enabled and profiling_adapter and profiling_connection:
        _run_profiling(
            docglow_data,
            adapter=profiling_adapter,
            connection_params=profiling_connection,
            sample_size=profiling_sample_size,
            cache_dir=resolved_output if profiling_cache else None,
        )

    if title:
        docglow_data["metadata"]["project_name"] = title

    from docglow.generator.seed_data import attach_seed_data

    # Project CSV wins over --sample-data-dir for seeds (skip_existing below).
    seed_data_enabled = config.seed_data.enabled and not slim
    attach_seed_data(
        docglow_data["seeds"],
        project_dir,
        row_limit=config.seed_data.row_limit,
        enabled=seed_data_enabled,
    )

    if sample_data_dir is not None:
        from docglow.generator.sample_data import attach_sample_data

        attach_sample_data(docglow_data["models"], sample_data_dir)
        attach_sample_data(docglow_data["seeds"], sample_data_dir, skip_existing=True)

    if incidents_path is not None:
        from docglow.generator.incidents import attach_incidents

        attach_incidents(docglow_data["models"], incidents_path)

    from docglow.generator.custom_docs import attach_custom_docs

    resolved_docs_dir = docs_dir
    if resolved_docs_dir is not None and not resolved_docs_dir.is_absolute():
        resolved_docs_dir = project_dir / resolved_docs_dir
    attach_custom_docs(
        docglow_data["models"],
        project_dir=project_dir,
        output_dir=resolved_output,
        docs_dir=resolved_docs_dir,
    )

    from docglow.generator.questions import attach_questions

    attach_questions(docglow_data["models"])

    from docglow.generator.questions import attach_question_verification

    attach_question_verification(
        docglow_data["models"],
        artifacts.manifest,
        artifacts.run_results,
    )
    if artifacts.run_results and artifacts.run_results.metadata.generated_at:
        docglow_data["metadata"]["test_run_at"] = artifacts.run_results.metadata.generated_at

    logger.info("Bundling site...")
    bundle_site(docglow_data, resolved_output, static=static, head_script=head_script)

    file_count = len(list(resolved_output.iterdir()))
    logger.info("Site generated at %s (%d files)", resolved_output, file_count)

    health_score: float = docglow_data["health"]["score"]["overall"]
    return resolved_output, health_score


def _run_profiling(
    docglow_data: dict[str, Any],
    adapter: str,
    connection_params: dict[str, Any],
    sample_size: int | None,
    cache_dir: Path | None,
) -> None:
    """Run profiling and apply results to data payload models in-place."""
    from docglow.profiler.engine import apply_profiles, profile_models

    logger.info("Running column profiling...")
    profiles, model_meta = profile_models(
        docglow_data["models"],
        adapter=adapter,
        connection_params=connection_params,
        sample_size=sample_size,
        cache_dir=cache_dir,
    )

    if profiles:
        docglow_data["models"] = apply_profiles(
            docglow_data["models"],
            profiles,
            model_meta=model_meta,
            sample_size=sample_size,
        )
        docglow_data["metadata"]["profiling_enabled"] = True
