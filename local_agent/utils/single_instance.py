import sys
import os
import logging
import platform

logger = logging.getLogger("single_instance")

class SingleInstance:
    """
    Ensures that only a single instance of the application runs at any time.
    Uses a Windows Named Mutex on Windows, or an OS lockfile on Linux/macOS.
    """
    def __init__(self, app_name: str = "CCTV_Local_Agent_Singleton_Mutex"):
        self.app_name = app_name
        self.mutex = None
        self.lock_file = None
        self.is_already_running = False

    def acquire(self) -> bool:
        """
        Attempts to acquire the single-instance lock.
        Returns True if this is the only instance running.
        Returns False if another instance is already running.
        """
        system = platform.system().lower()
        if system == "windows":
            try:
                import ctypes
                from ctypes import wintypes
                
                # ERROR_ALREADY_EXISTS = 183
                ERROR_ALREADY_EXISTS = 183
                self.mutex = ctypes.windll.kernel32.CreateMutexW(None, False, self.app_name)
                last_error = ctypes.windll.kernel32.GetLastError()
                
                if last_error == ERROR_ALREADY_EXISTS:
                    self.is_already_running = True
                    return False
                return True
            except Exception as e:
                logger.warning(f"Could not create Windows Named Mutex: {e}")
                # Fallback to lockfile
                return self._acquire_file_lock()
        else:
            return self._acquire_file_lock()

    def _acquire_file_lock(self) -> bool:
        import tempfile
        lock_path = os.path.join(tempfile.gettempdir(), f"{self.app_name}.lock")
        try:
            if platform.system().lower() == "windows":
                if os.path.exists(lock_path):
                    try:
                        os.remove(lock_path)
                    except OSError:
                        self.is_already_running = True
                        return False
                self.lock_file = open(lock_path, "w")
                self.lock_file.write(str(os.getpid()))
                self.lock_file.flush()
                return True
            else:
                import fcntl
                self.lock_file = open(lock_path, "w")
                fcntl.lockf(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
        except (IOError, OSError):
            self.is_already_running = True
            return False

    def release(self):
        """Releases the acquired lock/mutex upon application shutdown."""
        if self.mutex:
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(self.mutex)
                self.mutex = None
            except Exception:
                pass
        if self.lock_file:
            try:
                self.lock_file.close()
                self.lock_file = None
            except Exception:
                pass
