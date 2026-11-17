"""Publish verified study comparison tables, failure analysis and severity curves."""

import argparse
import sys
from pathlib import Path

from synthdfbench.errors import SynthDFBenchError
from synthdfbench.study_analysis import analyze_study


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiments", nargs="+", type=Path, help="saved experiment directories")
    parser.add_argument("--results-root", type=Path, default=Path("results"))
    parser.add_argument("--runs-dir", type=Path, action="append", dest="runs_dirs",
                        help="repeat once per experiment, in the same order; overrides results-root")
    parser.add_argument("--output-dir", type=Path, required=True, help="new directory for the complete analysis")
    parser.add_argument("--tool", help="include observations for this exact tool name only (case-insensitive)")
    parser.add_argument("--expected-tool", action="append", dest="expected_tools",
                        help="declare planned tool coverage; repeat for each tool, including tools with no runs")
    parser.add_argument("--no-plots", action="store_true", help="write tables without requiring matplotlib")
    arguments = parser.parse_args()
    try:
        result = analyze_study(arguments.experiments, results_root=arguments.results_root,
                               runs_dirs=arguments.runs_dirs, output_dir=arguments.output_dir,
                               tool=arguments.tool, expected_tools=arguments.expected_tools,
                               plots=not arguments.no_plots)
    except (OSError, ValueError, SynthDFBenchError) as error:
        print(f"analysis failed: {error}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
