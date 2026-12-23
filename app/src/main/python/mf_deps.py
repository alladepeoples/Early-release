"""Android app version: ffmpeg is bundled, nothing to install."""
import shutil


def ensure_pkg(tool, pkg=None):
    return shutil.which(tool) is not None
