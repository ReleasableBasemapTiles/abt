import typer
from typing import Annotated, Optional
from pathlib import Path

from .vundler import resolve_input
from ..pmtiles import convert
from ..schema import ProcessingDirectorySchema
from ..utils.run_reporter import RunReporter, run_stages
from ..utils.fields import (
    working_dir_field,
    pmtiles_input_field,
    pmtiles_output_field,
)


def init_pmtiles(
    working_dir: Path,
    input_path: Optional[Path] = None,
    output_path: Optional[Path] = None,
) -> RunReporter:
    """Converts a bundled mbtiles file into a PMTiles archive via the pmtiles CLI.

    Args:
        working_dir: Root directory for all processing and output files.
        input_path: Source .mbtiles/.btis file. Defaults to the bundler
            output under working_dir/bundled.
        output_path: The archive to write. Defaults to the input's name with
            a .pmtiles extension, in working_dir/bundled.

    Raises:
        FileNotFoundError: If no input was given and working_dir holds no
            bundler output.
    """
    # Before the working directories are created, so a mistyped
    # --working-dir fails here instead of leaving an empty tree behind.
    mbtiles_path = resolve_input(working_dir, input_path)
    processing_directory = ProcessingDirectorySchema.init_working_directories(working_dir=working_dir)
    reporter = RunReporter(run_id=processing_directory.run_id, command="abt pmtiles")
    pmtiles_path = output_path or processing_directory.bundled_dir / f"{mbtiles_path.stem}.pmtiles"

    print(f"--- Converting {mbtiles_path} to {pmtiles_path} ---")
    print(f"--- Log directory: {processing_directory.log_dir} ---")
    try:
        run_stages(
            task=mbtiles_path.name,
            stages=[("pmtiles", lambda: convert(
                mbtiles_path=mbtiles_path,
                output_path=pmtiles_path,
                log_dir=processing_directory.log_dir,
            ))],
            reporter=reporter,
        )
        print("--- PMTiles complete ---")
    finally:
        reporter.write_summary(processing_directory.summary_file)
        print(f"Run summary: {processing_directory.summary_file}")

    return reporter


app = typer.Typer()

@app.command("pmtiles")
def cli_pmtiles(
    working_dir: Annotated[Path, working_dir_field],
    input_path: Annotated[Path, pmtiles_input_field] = None,
    output_path: Annotated[Path, pmtiles_output_field] = None,
):
    """Convert a bundled MBTiles file into a PMTiles archive with the pmtiles CLI.

    Writes <working-dir>/bundled/joined.pmtiles (or --output-path), running
    pmtiles convert with --tmpdir set to the directory the archive is written
    to. That directory needs about twice the archive's size free.
    \f
    Args:
        working_dir: Root directory for all processing and output files.
        input_path: Source .mbtiles/.btis file. Defaults to the bundler output.
        output_path: The archive to write. Defaults to the input's name with
            a .pmtiles extension, in <working-dir>/bundled.
    """
    try:
        reporter = init_pmtiles(
            working_dir=working_dir,
            input_path=input_path,
            output_path=output_path,
        )
    except Exception as e:
        typer.echo(f"Error during pmtiles process: {e}. Check logs for details.", err=True)
        raise typer.Exit(code=1)
    if reporter.overall_status != "SUCCESS":
        typer.echo(f"PMTiles finished with status {reporter.overall_status}. See summary for details.", err=True)
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
