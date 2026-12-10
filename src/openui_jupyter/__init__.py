"""OpenUI Lang for Jupyter."""

from .library import Library, library_spec, prompt

__all__ = ["Library", "library_spec", "prompt"]


def load_ipython_extension(ipython):
    """Register the %%openui cell magic on demand."""
    from .magic import OpenUIMagics

    ipython.register_magics(OpenUIMagics)
