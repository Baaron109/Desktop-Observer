# Desktop-Observer (Alpha)

![Status](https://img.shields.io/badge/Status-Alpha-orange)
![Platform](https://img.shields.io/badge/Platform-Windows-blue)
![Python](https://img.shields.io/badge/Python-3.x-blue)
![AutoHotkey](https://img.shields.io/badge/AutoHotkey-v2-green)

A personal Windows desktop assistant featuring an interactive AutoHotkey creature overlay and a local Python backend.

Desktop-Observer combines desktop automation, conversational interactions, persistent memory, and an interactive creature companion.

> **Development Status: Alpha** — This project is actively being developed. Features may be incomplete, bugs are expected, and compatibility has not been fully tested.

---

## Features
- **Window Management:** Minimize, maximize, and list open desktop windows.
- **App & File Launcher:** Open installed applications, files, and folders.
- **Desktop Tools:** Search files, summarize directories, and calculate mathematical expressions.
- **Information & Entertainment:** Retrieve weather forecasts, news headlines, Wikipedia information, and riddles.
- **Memory & Identity:** Remember names, preferences, locations, and interests.
- **Personality:** Contextual dialogue, moods, reactions, and idle behaviour.

## Planned Improvements
- Resolution-independent interface positioning and scaling.
- Improved multi-monitor support.
- Expanded personality and conversational interactions.
- Enhanced memory and contextual awareness.
- Additional desktop automation capabilities.
- Performance optimisation and stability improvements.

*Planned features are subject to change.*

## Requirements

- Windows 10 or Windows 11.
- Python 3.
- AutoHotkey v2.
- Internet connection for online information features.

## Installation & Usage
**1. Install the dependencies:**
pip install requests rivescript rapidfuzz

**2. Launch the application:**
Run the main AutoHotkey (`.ahk`) creature script. The frontend handles communication with the local Python backend.

## Known Limitations
- Compatibility across different screen resolutions is not fully verified.
- Multi-monitor support requires further testing.
- Windows display scaling may affect interface positioning.
- Some features may behave unexpectedly during Alpha development.

## Safety & Privacy
- Memory and preferences are stored locally in JSON files.
- Locally stored information is currently not encrypted.
- Filesystem and desktop automation operations should be used carefully.
- Avoid storing sensitive personal information in the application.

## AI Development Acknowledgement
AI tools were used as development aids for code generation, debugging, problem-solving, and implementation. Project direction, feature planning, integration, and development decisions are managed by the project maintainer.

## Feedback & Bug Reports
Feedback, suggestions, and bug reports are welcome through GitHub Issues.
When reporting bugs, include your Windows version, screen resolution, display scaling, and relevant error messages where possible.

## License
See the repository's LICENSE file for usage, modification, and distribution terms.
