"""Colour for black-and-white photographs, in the model host.

DDColor (Kang et al., ICCV 2023; Apache-2.0), the ONNX export FaceFusion
publishes on GitHub, pinned on the AI models page as ``colour``. It sees a
photograph's lightness as a grey square of 512 pixels and answers with the
colour it believes belongs there; that colour is laid under the photograph's
own lightness at full size (:func:`.lab.colour_image`), so the
grain, the edges and the faces stay the original's and only the hue is new.

The server writes the photograph, upright, to a private file and names it;
the host colours it and writes the result beside it as a JPEG. Only paths
cross between the two, never the pixels.

About a gigabyte in memory while it is loaded. Measured on four cores of a
cloud machine: six seconds a photograph. On a Mac with Apple silicon it runs
on Core ML's processor and graphics processor (devices.apple_graphics_device):
169 ms against 556 on the processor of a Mac Studio, after a compile of about
two minutes the first time, kept in the compiled-model cache.
"""
from __future__ import annotations

import importlib.util
import logging
import time
from pathlib import Path
from typing import Any

from ...runtime.host import Capability, Unavailable
from ...words import said

log = logging.getLogger(__name__)

#: Raised when a change here should make colour copies look different.
COLOUR_VERSION = 1
#: The catalogue entry (media/model_catalog.py).
MODEL = "colour"


def model_path() -> Path | None:
    """Where the colouring model is, downloaded or placed by hand."""
    from .files import colorize_model_path                     # noqa: PLC0415
    path = colorize_model_path()
    return path if path is not None and path.is_file() else None


def ready() -> str | None:
    """Why a photograph cannot be coloured on this computer, or None."""
    if importlib.util.find_spec("onnxruntime") is None:
        return said("ONNX Runtime is not installed (Background removal and the other ONNX models, under Extras on the Home & extensions page)")
    if model_path() is None:
        return said("the colouring model is not downloaded (AI models page)")
    return None


def _load(setup: dict[str, Any]) -> dict[str, Any]:
    if why := ready():
        raise Unavailable(why)
    from ...runtime.devices import apple_graphics_device, coreml_cache, image_providers  # noqa: PLC0415
    from ...runtime.ort_session import _session, open_dimensions    # noqa: PLC0415
    from .lab import COLORIZE_INPUT                                  # noqa: PLC0415
    path = model_path()
    started = time.monotonic()
    device = apple_graphics_device(setup.get("image_device"))
    # Core ML takes DDColor only at the one size it is always given.
    fixed = (open_dimensions(path, (1, 3, COLORIZE_INPUT, COLORIZE_INPUT))
             if device.startswith("coreml") else None)
    session = _session(path, int(setup.get("threads") or 2),
                       image_providers(device,
                                       cache=coreml_cache(setup.get("coreml_cache"), path)),
                       fixed=fixed)
    log.warning("colouring model loaded on %s in %.1f s", session.get_providers()[0],
                time.monotonic() - started)
    return {"session": session, "input": session.get_inputs()[0].name}


def colour(kept: dict[str, Any], *, path: str, out: str, quality: int = 92) -> dict[str, Any]:
    """Colour the picture at *path* and write it to *out* as a JPEG."""
    from PIL import Image                                      # noqa: PLC0415

    from .lab import colour_image                              # noqa: PLC0415
    started = time.monotonic()
    session, name = kept["session"], kept["input"]
    with Image.open(path) as image:
        coloured = colour_image(image, lambda grey: session.run(None, {name: grey})[0])
    coloured.save(out, "JPEG", quality=int(quality), optimize=True)
    return {"width": coloured.width, "height": coloured.height,
            "version": COLOUR_VERSION, "took": round(time.monotonic() - started, 2)}


COLOUR = Capability("colour", COLOUR_VERSION, _load, colour)
