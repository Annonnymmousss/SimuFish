"""Plot exported sweep means and observed ranges (optional matplotlib dependency)."""

import argparse
import json
from pathlib import Path


def plot(source: Path, output: Path, *, preview: Path | None = None) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    payload = json.loads(source.read_text())
    reports = payload["reports"]
    fig, axes = plt.subplots(1, len(reports), figsize=(6 * len(reports), 4.6), squeeze=False)
    for axis, report in zip(axes[0], reports, strict=True):
        metric = report["plan"]["metrics"][0]
        points = report["points"]
        usable = [p for p in points if p["qualified"] and metric in p["summary"]]
        x = [float(p["value"]) for p in usable]
        y = [float(p["summary"][metric]["mean"]) for p in usable]
        lower = [v - float(p["summary"][metric]["minimum"]) for p, v in zip(usable, y, strict=True)]
        upper = [float(p["summary"][metric]["maximum"]) - v for p, v in zip(usable, y, strict=True)]
        # Missing points break the curve; never join across incomplete data.
        style = "o" if len(usable) != len(points) else "o--"
        axis.errorbar(
            x,
            y,
            yerr=[lower, upper],
            fmt=style,
            capsize=5,
            linewidth=1.8,
            color="#2563eb",
            label=f"mean and range, n={report['plan']['repeats']}",
        )
        axis.set_title(report["plan"]["name"], loc="left", fontsize=12, fontweight="bold")
        axis.set_xlabel(
            "Initial price" if report["plan"]["lever"] == "price" else "Relevance multiplier"
        )
        axis.set_ylabel("Terminal seller balance" if metric == "balance:seller:budget" else metric)
        axis.set_xticks([float(p["value"]) for p in points])
        axis.grid(axis="y", alpha=0.2)
        axis.spines[["top", "right"]].set_visible(False)
        axis.legend(frameon=False, fontsize=9)
        for xv, yv in zip(x, y, strict=True):
            axis.annotate(
                f"{yv:g}",
                (xv, yv),
                xytext=(0, 8),
                textcoords="offset points",
                ha="center",
                fontsize=9,
            )
        axis.margins(y=0.25)
    scope = ", ".join(sorted({r["scope"] for r in reports}))
    fig.suptitle(
        f"Sensitivity response curves - {scope}", x=0.06, ha="left", fontsize=15, fontweight="bold"
    )
    fig.text(
        0.06,
        0.035,
        "Simulated mechanisms do not establish real-population validity "
        "or bridge the micro-to-macro gap.\n"
        "Ranges are descriptive, not confidence intervals. "
        "Dashed lines join tested settings; no fitted model.",
        fontsize=9,
        color="#444444",
    )
    fig.tight_layout(rect=(0.03, 0.12, 1, 0.94))
    fig.savefig(output, metadata={"Date": None})
    if output.suffix.lower() == ".svg":
        # Matplotlib leaves spaces at the ends of multiline SVG path attributes.
        # Normalize generated text so the repository hooks leave exports unchanged.
        lines = output.read_text(encoding="utf-8").splitlines()
        output.write_text(
            "\n".join(line.rstrip(" \t") for line in lines).rstrip("\n") + "\n",
            encoding="utf-8",
        )
    if preview is not None:
        fig.savefig(preview, dpi=160)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()
    plot(args.source, args.output or args.source.with_suffix(".svg"), preview=args.preview)


if __name__ == "__main__":
    main()
