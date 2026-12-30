
import sys
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QTextEdit
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont


class JarvisGUI(QMainWindow):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("JARVIS AI 4.0")
        self.setMinimumSize(1100, 700)

        central = QWidget()
        self.setCentralWidget(central)

        central.setStyleSheet("""
            QWidget {
                background-color: #050b16;
                color: #00d9ff;
                font-family: Segoe UI;
            }
            QLabel {
                color: #00d9ff;
            }
            QPushButton {
                background-color: #071c32;
                border: 1px solid #00cfff;
                border-radius: 10px;
                padding: 12px;
                color: #00eaff;
                font-size: 14px;
            }
            QPushButton:hover {
                background-color: #103c5c;
            }
            QTextEdit {
                background-color: #081525;
                border: 1px solid #087baf;
                border-radius: 12px;
                color: white;
                padding: 12px;
                font-size: 14px;
            }
        """)

        main = QVBoxLayout(central)

        title = QLabel("J.A.R.V.I.S  AI  4.0")
        title.setAlignment(Qt.AlignCenter)
        title.setFont(QFont("Segoe UI", 28, QFont.Bold))
        main.addWidget(title)

        status = QLabel("● SYSTEM ONLINE")
        status.setAlignment(Qt.AlignCenter)
        main.addWidget(status)

        core = QLabel("◉")
        core.setAlignment(Qt.AlignCenter)
        core.setFont(QFont("Segoe UI", 110))
        main.addWidget(core)

        subtitle = QLabel("PERSONAL ARTIFICIAL INTELLIGENCE")
        subtitle.setAlignment(Qt.AlignCenter)
        main.addWidget(subtitle)

        self.chat = QTextEdit()
        self.chat.setReadOnly(True)
        self.chat.setPlaceholderText("JARVIS communication center...")
        main.addWidget(self.chat)

        self.input = QTextEdit()
        self.input.setMaximumHeight(65)
        self.input.setPlaceholderText("Type your command here...")
        main.addWidget(self.input)

        buttons = QHBoxLayout()

        send = QPushButton("SEND COMMAND")
        send.clicked.connect(self.send_command)

        mic = QPushButton("🎤 ACTIVATE VOICE")
        mic.clicked.connect(
            lambda: self.chat.append("Voice control will be connected next.")
        )

        buttons.addWidget(send)
        buttons.addWidget(mic)
        main.addLayout(buttons)

        self.chat.append("JARVIS: Hello Muhammad Ali. Systems ready.")

    def send_command(self):
        command = self.input.toPlainText().strip()

        if command:
            self.chat.append("YOU: " + command)
            self.chat.append("JARVIS: GUI is ready. AI connection coming next.")
            self.input.clear()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = JarvisGUI()
    window.show()
    sys.exit(app.exec())
