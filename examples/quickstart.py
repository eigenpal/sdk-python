"""Run an automation and print its outcome.

    EIGENPAL_API_KEY=... EIGENPAL_PROJECT=finance-ops python examples/quickstart.py invoice-extract invoice.pdf
"""

import sys
from pathlib import Path

from eigenpal import EigenPalClient


def main() -> None:
    automation, document = sys.argv[1], Path(sys.argv[2])
    with EigenPalClient() as client:
        run = client.run(automation, {"document": document})
        print(run.state)
        print(run.output)


if __name__ == "__main__":
    main()
