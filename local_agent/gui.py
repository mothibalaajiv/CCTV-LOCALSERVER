import os
import sys
import threading
import logging
import tkinter as tk
from tkinter import scrolledtext, messagebox

# Ensure the parent directory is in the Python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from local_agent.main import LocalServerAgent
from local_agent.logging.logger import setup_logger

class TextHandler(logging.Handler):
    """This class allows you to log to a Tkinter Text or ScrolledText widget"""
    def __init__(self, text_widget):
        logging.Handler.__init__(self)
        self.text_widget = text_widget
        self.text_widget.configure(state='disabled')

    def emit(self, record):
        msg = self.format(record)
        def append():
            self.text_widget.configure(state='normal')
            self.text_widget.insert(tk.END, msg + '\n')
            self.text_widget.configure(state='disabled')
            # Autoscroll to the bottom
            self.text_widget.yview(tk.END)
        # This is necessary because we can't modify the GUI from a background thread
        self.text_widget.after(0, append)

class AgentGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("AdaCurve Local Agent")
        self.root.geometry("600x450")
        self.root.configure(padx=10, pady=10)
        
        # Handle window close event
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        # Status Frame
        self.status_frame = tk.Frame(root)
        self.status_frame.pack(fill=tk.X, pady=(0, 10))

        self.status_label = tk.Label(self.status_frame, text="Status:", font=("Arial", 12, "bold"))
        self.status_label.pack(side=tk.LEFT)

        self.status_value = tk.Label(self.status_frame, text="Starting...", fg="orange", font=("Arial", 12, "bold"))
        self.status_value.pack(side=tk.LEFT, padx=5)

        # Buttons Frame
        self.btn_frame = tk.Frame(root)
        self.btn_frame.pack(fill=tk.X, pady=(0, 10))

        self.btn_open_rec = tk.Button(self.btn_frame, text="Open Recordings Folder", command=self.open_recordings, width=25)
        self.btn_open_rec.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_stop = tk.Button(self.btn_frame, text="Stop Application", command=self.on_closing, width=20, bg="#ffcccc")
        self.btn_stop.pack(side=tk.LEFT)

        # Logs Frame
        self.logs_label = tk.Label(root, text="Live Logs:", font=("Arial", 10))
        self.logs_label.pack(anchor=tk.W)

        self.text_area = scrolledtext.ScrolledText(root, wrap=tk.WORD, width=70, height=20, font=("Consolas", 9))
        self.text_area.pack(fill=tk.BOTH, expand=True)

        # Setup Logging
        self.setup_logging()

        # Start Agent in Background
        self.agent = None
        self.agent_thread = None
        self.start_agent()

    def setup_logging(self):
        text_handler = TextHandler(self.text_area)
        formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
        text_handler.setFormatter(formatter)
        
        # Add handler to the root logger so it captures everything
        root_logger = logging.getLogger()
        root_logger.addHandler(text_handler)
        root_logger.setLevel(logging.INFO)

    def _on_agent_status(self, authorized: bool, text: str):
        def _apply():
            try:
                self.status_value.config(
                    text=text,
                    fg="green" if authorized else "#D97706"
                )
            except Exception:
                pass
        try:
            self.root.after(0, _apply)
        except Exception:
            pass

    def start_agent(self):
        try:
            self.agent = LocalServerAgent()
            self.agent.status_callback = self._on_agent_status
            self.status_value.config(text="Verifying Edge Hub authorization...", fg="#D97706")
            self.agent_thread = threading.Thread(target=self.agent.start, daemon=True)
            self.agent_thread.start()
        except Exception as e:
            self.status_value.config(text="Failed to Start", fg="red")
            logging.error(f"Failed to start agent: {e}")

    def open_recordings(self):
        recordings_dir = os.path.abspath("recordings")
        os.makedirs(recordings_dir, exist_ok=True)
        try:
            os.startfile(recordings_dir)
        except Exception as e:
            logging.error(f"Failed to open folder: {e}")

    def on_closing(self):
        if messagebox.askokcancel("Quit", "Are you sure you want to stop the agent? This will halt all local recordings and cloud streaming."):
            self.status_value.config(text="Stopping...", fg="orange")
            self.root.update()
            
            if self.agent:
                try:
                    self.agent.stop()
                except Exception as e:
                    logging.error(f"Error stopping agent: {e}")
                self.agent.running = False
                
            self.root.destroy()
            sys.exit(0)

from local_agent.utils.single_instance import SingleInstance

if __name__ == "__main__":
    single_inst = SingleInstance("Global\\CCTV_Local_Agent_Singleton_Mutex")
    if not single_inst.acquire():
        # Hide root window while showing warning
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning(
            "Already Running",
            "CCTV Local Agent is already running on this computer!\n\n"
            "Only one instance can run at a time to prevent cloud stream conflicts."
        )
        root.destroy()
        sys.exit(0)

    try:
        root = tk.Tk()
        app = AgentGUI(root)
        root.mainloop()
    finally:
        single_inst.release()
