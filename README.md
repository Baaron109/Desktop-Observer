# Desktop Creature Assistant

A personal Windows desktop assistant with an AutoHotkey overlay frontend and a Python local backend.

## Features
- **Window Management:** Minimize, maximize, and list open desktop windows individually or all at once.
- **App & File Launcher:** Open installed applications, files, and folders by name or path.
- **Desktop Tools:** Search files/folders, summarize directories, and calculate math expressions.
- **Information & Fun:** Check local weather forecasts, fetch news headlines, look up Wikipedia topics, and play riddles.
- **Memory & Identity:** Remembers your name, preferred form of address, location, and interests.

## Setup & Usage
1. **Install Python dependencies:**
   pip install requests rivescript rapidfuzz
2. **Start the backend server:**
   python backend.py
3. **Run the frontend:**
   Launch your AutoHotkey (.ahk) creature script to interact with the assistant.