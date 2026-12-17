"""Explicit native glass preview for our own GTK windows."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess

from theme_engine import CATPPUCCIN_THEMES

_library = None


def session_active():
    """Observe an explicitly enabled renderer without enabling it ourselves."""
    if not os.environ.get('HYPRLAND_INSTANCE_SIGNATURE'):
        return False
    try:
        result = subprocess.run(['hyprctl', 'materialstatus'], check=True, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1)
        state = json.loads(result.stdout)
        return (isinstance(state, dict) and isinstance(state.get('protocol'), int)
                and state['protocol'] >= 2 and state.get('retiring') is False)
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def attach(window, radius=24, lensing=18, diffusion=5, highlights=65, adaptive_ink=False, prepare=False, motion=False, follow_session=False, theme=None):
    global _library
    if theme in CATPPUCCIN_THEMES:
        return False
    selected = os.environ.get('KANSO_NATIVE_GLASS')
    if selected != '1' and (selected is not None or not follow_session or not session_active()):
        return False
    directory = Path(os.environ.get("KANSO_NATIVE_GLASS_BUILD", Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "native-material-build"))
    try:
        path = directory / "libnative-material-client.so"
        receipt = json.loads((directory / "build.json").read_text())
        if not isinstance(receipt, dict) or not isinstance(receipt.get("files"), dict):
            return False
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != receipt["files"][path.name]:
            return False
        if _library is None:
            _library = ctypes.CDLL(str(path.resolve()))
            _library.native_glass_attach.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
            _library.native_glass_attach.restype = ctypes.c_int
        pointer = ctypes.pythonapi.PyCapsule_GetPointer
        pointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
        pointer.restype = ctypes.c_void_p
        native_window = pointer(window.__gpointer__, None)
        attached = bool(_library.native_glass_attach(native_window, radius, lensing, diffusion, highlights))
        if attached and adaptive_ink:
            foreground = getattr(_library, 'native_glass_foreground', None)
            if foreground:
                foreground.argtypes = [ctypes.c_void_p, ctypes.c_int]
                foreground.restype = ctypes.c_int
                foreground(native_window, 1)
        if attached and prepare:
            preparation = getattr(_library, 'native_glass_prepare', None)
            if preparation:
                preparation.argtypes = [ctypes.c_void_p, ctypes.c_int]
                preparation.restype = ctypes.c_int
                preparation(native_window, 1)
        if attached and motion:
            animation = getattr(_library, 'native_glass_motion', None)
            if animation:
                animation.argtypes = [ctypes.c_void_p, ctypes.c_int]
                animation.restype = ctypes.c_int
                animation(native_window, 1)
        return attached
    except (AttributeError, KeyError, TypeError, ValueError, OSError):
        return False
