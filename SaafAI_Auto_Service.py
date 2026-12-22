import tkinter as tk
from agent_ui_core import SaafAIAgentWindow


def main() -> None:
    root = tk.Tk()
    SaafAIAgentWindow(root, mode="autoservice")
    root.mainloop()


if __name__ == "__main__":
    main()
