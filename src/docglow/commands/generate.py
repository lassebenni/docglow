"""Generate command for docglow CLI."""

from pathlib import Path

import click

from docglow import __version__
from docglow.cloud_hint import maybe_show_hint


@click.command()
@click.option("--project-dir", type=click.Path(exists=True, path_type=Path), default=".")
@click.option("--target-dir", type=click.Path(path_type=Path), default=None)
@click.option("--output-dir", type=click.Path(path_type=Path), default=None)
@click.option("--profile/--no-profile", default=False, help="Enable column profiling")
@click.option(
    "--profile-adapter",
    type=click.Choice(["duckdb", "postgres", "snowflake"]),
    default=None,
)
@click.option("--profile-connection", type=str, default=None, help="Connection string or DB path")
@click.option("--profile-sample-size", type=int, default=None)
@click.option("--profile-no-cache", is_flag=True, help="Skip profile caching")
@click.option("--select", type=str, default=None, help="Only include matching models")
@click.option("--exclude", type=str, default=None, help="Exclude matching models")
@click.option("--static", is_flag=True, help="Bundle everything into single index.html")
@click.option("--ai", is_flag=True, help="Enable AI chat panel")
@click.option(
    "--ai-key",
    type=str,
    default=None,
    help="Anthropic API key (or set ANTHROPIC_API_KEY env var)",
)
@click.option("--title", type=str, default=None, help="Custom site title")
@click.option("--theme", type=click.Choice(["light", "dark", "auto"]), default="auto")
@click.option(
    "--skip-column-lineage",
    is_flag=True,
    default=False,
    help="Skip column-level lineage analysis (enabled by default)",
)
@click.option(
    "--column-lineage-select",
    type=str,
    default=None,
    help="Only analyze column lineage for these models and their dependencies "
    "(e.g. fct_orders, +fct_orders, fct_orders+). Multiple patterns may be "
    "comma- or space-separated. When --exposure-field-lineage or --powerbi-model "
    "models referenced by that sidecar are included automatically.",
)
@click.option(
    "--column-lineage-depth",
    type=int,
    default=None,
    help="Max hops from the selected model (default: unlimited)",
)
@click.option(
    "--include-packages",
    is_flag=True,
    default=False,
    help="Include dbt package models in lineage graph",
)
@click.option(
    "--slim",
    is_flag=True,
    default=False,
    help="Omit raw and compiled SQL from output to reduce file size "
    "(does not affect computation time)",
)
@click.option(
    "--head-script",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Path to an HTML file whose contents are injected into <head> (e.g. analytics snippet)",
)
@click.option(
    "--workers",
    type=int,
    default=None,
    help="Max parallel workers for column lineage (default: auto)",
)
@click.option("--verbose", is_flag=True)
@click.option(
    "--fail-under",
    type=float,
    default=None,
    help="Exit with code 1 if health score is below this threshold (0-100)",
)
@click.option(
    "--enable-erd",
    is_flag=True,
    default=False,
    help="Render the ERD view at /erd. Also settable via enable_erd: true in docglow.yml.",
)
@click.option(
    "--sample-data-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Directory of <resource_name>.json sample-data files. Each matching file is "
    "attached to its model (or seed when no project CSV exists) and rendered as an "
    "interactive 'Data' tab (sortable headers, substring search, horizontal scroll). "
    "Seeds normally embed their CSV automatically; this flag is for warehouse dumps. "
    "See docglow.generator.sample_data for the expected payload shape.",
)
@click.option(
    "--incidents-file",
    type=click.Path(path_type=Path),
    default=None,
    help="JSON file mapping test unique_id to incidents (runs of consecutive failing "
    "days). Adds an 'Incidents' tab to models that have an entry. "
    "See docglow.generator.incidents for the expected shape.",
)
@click.option(
    "--docs-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Directory of per-model HTML concept docs. Convention: "
    "<docs-dir>/<model_name>/<model_name>.html or <docs-dir>/<model_name>.html. "
    "Also settable via docs_dir in docglow.yml. Per-model paths can be declared "
    "in meta.docglow.docs (see docglow.generator.custom_docs).",
)
@click.option(
    "--exposure-field-lineage",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Path to exposure_field_lineage.json mapping exposure fields "
    "(e.g. Power BI measures) to dbt model columns for column-level lineage.",
)
@click.option(
    "--powerbi-model",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Path to a Power BI TMDL semantic model folder (PBIP). Measures and "
    "their column lineage are read from the DAX, no sidecar needed. "
    "Needs --powerbi-exposure and pip install 'docglow[powerbi]'.",
)
@click.option(
    "--powerbi-exposure",
    type=str,
    default=None,
    help="Name of the dbt exposure the --powerbi-model measures belong to.",
)
@click.option(
    "--term-aliases",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Path to bc_term_aliases.yaml for Dutch/English business term search enrichment.",
)
def generate(
    project_dir: Path,
    target_dir: Path | None,
    output_dir: Path | None,
    profile: bool,
    profile_adapter: str | None,
    profile_connection: str | None,
    profile_sample_size: int | None,
    profile_no_cache: bool,
    select: str | None,
    exclude: str | None,
    static: bool,
    ai: bool,
    ai_key: str | None,
    title: str | None,
    theme: str,
    skip_column_lineage: bool,
    column_lineage_select: str | None,
    column_lineage_depth: int | None,
    include_packages: bool,
    slim: bool,
    head_script: Path | None,
    workers: int | None,
    verbose: bool,
    fail_under: float | None,
    enable_erd: bool,
    sample_data_dir: Path | None,
    incidents_file: Path | None,
    docs_dir: Path | None,
    exposure_field_lineage: Path | None,
    powerbi_model: Path | None,
    powerbi_exposure: str | None,
    term_aliases: Path | None,
) -> None:
    """Generate the documentation site."""
    # The two Power BI options are a pair: a model with no exposure has nothing
    # to attach to, an exposure with no model has nothing to attach. Fail here
    # rather than warning halfway through a build that then produces nothing.
    if powerbi_model and not powerbi_exposure:
        raise click.UsageError("--powerbi-model requires --powerbi-exposure")
    if powerbi_exposure and not powerbi_model:
        raise click.UsageError("--powerbi-exposure requires --powerbi-model")

    from docglow.cli import _parse_connection, _setup_logging, console

    _setup_logging(verbose)

    from docglow.artifacts.loader import ArtifactLoadError
    from docglow.config import load_config
    from docglow.generator.site import generate_site

    # Load config file (docglow.yml)
    config = load_config(project_dir)

    # CLI flags override config file values
    if not ai and config.ai.enabled:
        ai = True
    if ai_key:
        ai = True  # --ai-key implies --ai
    if not title and config.title != "docglow":
        title = config.title
    if not slim and config.slim:
        slim = True
    if not enable_erd and config.enable_erd:
        enable_erd = True
    if docs_dir is None and config.docs_dir is not None:
        docs_dir = config.docs_dir
    term_aliases_path = term_aliases or config.search.term_aliases
    if term_aliases_path is not None and not term_aliases_path.is_absolute():
        term_aliases_path = project_dir / term_aliases_path

    # Resolve column lineage: on by default, off via --skip-column-lineage or config
    column_lineage = not skip_column_lineage
    if column_lineage and not config.column_lineage:
        column_lineage = False

    # --column-lineage-select overrides skip (user explicitly scoped it)
    if column_lineage_select:
        column_lineage = True

    # --column-lineage-depth requires --column-lineage-select
    if column_lineage_depth is not None and not column_lineage_select:
        console.print(
            "[bold red]Error:[/bold red] --column-lineage-depth requires --column-lineage-select"
        )
        raise SystemExit(1)

    # AI mode info
    if ai:
        console.print(
            "\n[bold blue]Info:[/bold blue] AI chat enabled. Your API key is "
            "[bold]not[/bold] embedded in the site.\n"
            "  Enter your Anthropic API key in the chat panel (it's stored "
            "in your browser's localStorage).\n",
        )

    # Parse profiling connection params
    profiling_connection = None
    if profile and profile_adapter and profile_connection:
        profiling_connection = _parse_connection(profile_adapter, profile_connection)

    from docglow.commands.telemetry import maybe_prompt_for_consent
    from docglow.telemetry import dispatcher as telemetry

    maybe_prompt_for_consent(console)

    telemetry_features: list[str] = []
    if column_lineage:
        telemetry_features.append("column_lineage")
    if profile:
        telemetry_features.append("profiling")
    if ai:
        telemetry_features.append("ai_chat")
    if static:
        telemetry_features.append("static")
    if slim:
        telemetry_features.append("slim")
    if term_aliases_path is not None:
        telemetry_features.append("term_aliases")
    telemetry_resolved_target = target_dir or (project_dir / "target")

    with telemetry.record(
        config.telemetry,
        command="generate",
        shape_provider=lambda: telemetry.project_shape_from_manifest_path(
            telemetry_resolved_target
        ),
        features_used=tuple(telemetry_features),
    ):
        try:
            output_path, health_score = generate_site(
                project_dir=project_dir,
                target_dir=target_dir,
                output_dir=output_dir,
                static=static,
                profiling_enabled=profile,
                profiling_adapter=profile_adapter,
                profiling_connection=profiling_connection,
                profiling_sample_size=profile_sample_size,
                profiling_cache=not profile_no_cache,
                ai_enabled=ai,
                title=title,
                select=select,
                exclude=exclude,
                column_lineage_enabled=column_lineage,
                column_lineage_select=column_lineage_select,
                column_lineage_depth=column_lineage_depth,
                exclude_packages=not include_packages,
                slim=slim,
                head_script=head_script.read_text(encoding="utf-8") if head_script else None,
                column_lineage_workers=workers,
                enable_erd=enable_erd,
                sample_data_dir=sample_data_dir,
                incidents_path=incidents_file,
                docs_dir=docs_dir,
                exposure_field_lineage_path=exposure_field_lineage,
                powerbi_model_path=powerbi_model,
                powerbi_exposure=powerbi_exposure,
                term_aliases_path=term_aliases_path,
            )
            console.print(f"\n[bold green]Site generated at {output_path}[/bold green]")
            if static:
                console.print("  Single-file mode: open index.html directly in a browser")
            else:
                console.print("  Run [bold]docglow serve[/bold] to view locally")

            if fail_under is not None:
                if health_score < fail_under:
                    console.print(
                        f"\n[bold red]Health score {health_score:.0f} is below "
                        f"threshold {fail_under:.0f}[/bold red]"
                    )
                    raise SystemExit(1)
                else:
                    console.print(
                        f"\n[bold green]Health score: {health_score:.0f} "
                        f"(threshold: {fail_under:.0f})[/bold green]"
                    )

            maybe_show_hint(console, __version__)
        except ArtifactLoadError as e:
            console.print(f"[bold red]Error:[/bold red] {e}")
            raise SystemExit(1) from e
        except FileNotFoundError as e:
            console.print(f"[bold red]Error:[/bold red] {e}")
            raise SystemExit(1) from e
