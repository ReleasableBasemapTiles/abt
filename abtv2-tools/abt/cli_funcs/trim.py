import typer
from typing import Annotated, Optional
from pathlib import Path

from ..export.trim import trim_bundle
from ..schema import ProcessingDirectorySchema
from ..utils.run_reporter import RunReporter, run_stages
from ..utils.fields import (
    working_dir_field,
    trim_input_field,
    trim_output_field,
    trim_max_zoom_field,
)


def resolve_trim_input(working_dir: Path, input_path: Optional[Path]) -> Path:
    """The file to cut: `input_path` if given, else the bundler's
    joined.mbtiles. A .btis bundle (3395) has no lite variant, so it isn't
    looked for."""
    if input_path is not None:
        if not input_path.exists():
            raise FileNotFoundError(f"{input_path} does not exist")
        return input_path
    joined = working_dir / "bundled" / "joined.mbtiles"
    if not joined.exists():
        raise FileNotFoundError(f"No joined.mbtiles found in {joined.parent}")
    return joined


def init_trim(
    working_dir: Path,
    output_path: Path,
    max_zoom: int,
    input_path: Optional[Path] = None,
) -> RunReporter:
    """Cuts a bundled mbtiles file at a zoom level, as for an RBT-LITE variant.

    Args:
        working_dir: Root directory for all processing and output files.
        output_path: The cut file to write.
        max_zoom: Keep the tiles at this zoom and below.
        input_path: Source .mbtiles file. Defaults to the bundler output under
            working_dir/bundled.

    Raises:
        FileNotFoundError: If the input isn't there.
    """
    # Before the working directories are created, so a mistyped
    # --working-dir fails here instead of leaving an empty tree behind.
    mbtiles_path = resolve_trim_input(working_dir, input_path)
    processing_directory = ProcessingDirectorySchema.init_working_directories(working_dir=working_dir)
    reporter = RunReporter(run_id=processing_directory.run_id, command="abt trim")

    print(f"--- Cutting {mbtiles_path} at z{max_zoom} into {output_path} ---")
    try:
        run_stages(
            task=output_path.name,
            stages=[("trim", lambda: trim_bundle(mbtiles_path, output_path, max_zoom))],
            reporter=reporter,
        )
        print("--- Trim complete ---")
    finally:
        reporter.write_summary(processing_directory.summary_file)
        print(f"Run summary: {processing_directory.summary_file}")

    return reporter


app = typer.Typer()

@app.command("trim")
def cli_trim(
    working_dir: Annotated[Path, working_dir_field],
    output_path: Annotated[Path, trim_output_field],
    max_zoom: Annotated[int, trim_max_zoom_field],
    input_path: Annotated[Path, trim_input_field] = None,
):
    """Cut a bundled MBTiles file at a zoom level, as for the RBT-LITE variants.

    Copies the tiles at --max-zoom and below, with the metadata, into
    --output-path, and fits the metadata to the cut: maxzoom becomes the cap,
    each layer's maxzoom is lowered to it, and a layer that starts above it
    is dropped. The file is written as <output-path>.partial and renamed when
    it is complete.
    \f
    Args:
        working_dir: Root directory for all processing and output files.
        output_path: The cut file to write.
        max_zoom: Keep the tiles at this zoom and below.
        input_path: Source .mbtiles file. Defaults to the bundler output.
    """
    try:
        reporter = init_trim(
            working_dir=working_dir,
            output_path=output_path,
            max_zoom=max_zoom,
            input_path=input_path,
        )
    except Exception as e:
        typer.echo(f"Error during trim: {e}. Check logs for details.", err=True)
        raise typer.Exit(code=1)
    if reporter.overall_status != "SUCCESS":
        typer.echo(f"Trim finished with status {reporter.overall_status}. See summary for details.", err=True)
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
