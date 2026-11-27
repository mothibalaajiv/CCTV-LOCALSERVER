import os
import sys

def get_ffmpeg_path() -> str:
    """
    Returns the absolute path to ffmpeg.exe.
    If running as a compiled PyInstaller executable, it looks in the same folder as the .exe.
    If running from source, it looks in the root of local_agent.
    """
    if getattr(sys, 'frozen', False):
        # Running as compiled executable
        base_dir = os.path.dirname(sys.executable)
    else:
        # Running from source (local_agent/utils/binary_utils.py)
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        
    ffmpeg_exe = os.path.join(base_dir, "ffmpeg.exe")
    
    # Fallback to system ffmpeg if not bundled
    if not os.path.exists(ffmpeg_exe):
        return "ffmpeg"
        
    return ffmpeg_exe
