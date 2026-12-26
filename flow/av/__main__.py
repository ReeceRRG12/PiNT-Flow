"""Try a single AV fixture in a terminal without starting a GUI or an engine."""

import argparse

from . import SCENARIOS, example_settings, preview, report, simulate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("example", choices=SCENARIOS, default="edge", nargs="?")
    example = parser.parse_args().example
    settings = example_settings(example)
    print(f"Offline only · {SCENARIOS[example]} · no traffic")
    print(preview(settings))
    try:
        consent = input(
            "Confirm an isolated network or maintenance window. Type SIMULATE to continue, Ctrl+C to stop. "
        )
        if consent.strip() != "SIMULATE":
            print("No simulation started.")
            return
        result = simulate(
            settings,
            example,
            approved=True,
            tick=0.07,
            progress=lambda text: print(f"\r{text:<48}", end="", flush=True),
        )
        print("\n" + report(result))
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. No recommendation.")


if __name__ == "__main__":
    main()
