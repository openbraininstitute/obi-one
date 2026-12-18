"""Build the NESTML models of the tests into the shared cache, in a process of its own.

Usage: ``python -m tests.obi_one.scientific.library.simulation.nest.prebuild_nestml <cache dir>``

A build is mostly ``make``, which runs outside the interpreter, so building in the background
while the workers run other tests turns most of the build time into idle-core time.
"""

import fcntl
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from obi_one.scientific.library.simulation.nest.simulate_nest import NestSonataNetwork

from tests.obi_one.scientific.library.simulation.nest._circuits import write_nestml_circuit

# In the order the tests need them most: iaf is used by three tests.
NESTML_TEST_MODELS = ("iaf_toy_neuron", "adex_toy_neuron", "threshold_toy_neuron")


@contextmanager
def model_build_lock(cache_dir: Path, model_name: str) -> Generator[None]:
    """Hold the build of *model_name* in *cache_dir* across processes."""
    with (cache_dir / f"{model_name}.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def create_nestml_network(root: Path, model_name: str, cache_dir: Path) -> dict:
    """Create the 1-neuron circuit of *model_name* in *root*, building the model if needed."""
    config_path = write_nestml_circuit(root, model_name)
    with model_build_lock(cache_dir, model_name):
        return NestSonataNetwork(config_path, nestml_cache_dir=cache_dir).Create()


def main(cache_dir: Path) -> None:
    for model_name in NESTML_TEST_MODELS:
        with tempfile.TemporaryDirectory() as root:
            create_nestml_network(Path(root), model_name, cache_dir)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
