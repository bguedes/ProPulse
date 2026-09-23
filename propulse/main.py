"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else. Nothing is wired yet;
later stories add each dependency as it arrives.
"""


def main() -> None:
    """Build the application graph and start it.

    There is nothing to wire yet, so this is a no-op.
    """


if __name__ == "__main__":
    main()
