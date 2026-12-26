# Documentation contributions

## Build

We use Sphinx to create the documentation from source files and docstrings in code.

    uv sync --group docs
    uv run sphinx-build -b html docs/source docs/build/html

The resulting html files are in `docs/build/html`.

## man pages

Located in `docs/man`
