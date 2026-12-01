# AIPC

An experimental AI agent that controls a Windows PC with the keyboard and mouse to complete a goal you type in.

A local LLM served by [Ollama](https://ollama.com) plays two roles:

- **Planner** — breaks your goal into a short, ordered list of steps. Each step carries a *situation* (what the screen should look like before the step starts) and *verification criteria* (what the screen shows once the step is done).
- **Executor** — works through the steps one at a time. Every turn it reads the screen, picks a single action, and runs it until the step's criteria are met.

The agent never looks at screenshots of the UI as pixels. It reads the screen as text through Windows UI Automation, so it needs an app that exposes its accessibility tree. An OCR helper exists as a fallback.

> **Status:** early prototype. It can open apps, fill dialogs and click through straightforward workflows, but it is not safe to leave unattended. See [Limitations](#limitations).

## How it works

```
your goal
    │
    ▼
┌──────────┐   explanation + steps[ situation, what_to_do, verification_criteria ]
│ Planner  │──────────────────────────────────────────────────────────────┐
└──────────┘                                                              │
                                                                          ▼
                                       for each step, until the plan ends
                                                                          │
                     screen text + open windows + history + goal         │
                     + situation + verification criteria                 │
                                                                          ▼
                                                             ┌────────────────────┐
                                                             │  Executor (AIPC)   │
                                                             │  one JSON action   │
                                                             │  per turn          │
                                                             └─────────┬──────────┘
                                                                       │
                                          pyautogui / keyboard  ◄──────┘
```

### Actions the executor can take

| Action | What it does | Fields |
| --- | --- | --- |
| `move_cursor` | Move the pointer | `x`, `y` |
| `left_click` / `right_click` | Click at a point | `x`, `y` |
| `type` | Type text | `text` |
| `keyboard_shortcut` | Press a key combo, e.g. `win+r` | `shortcut` |
| `single_keyboard_key` | Press one key, e.g. `enter` | `key` |
| `message` | Say something to the user | `message` |
| `wait_for_seconds` | Pause | `time_seconds` |
| `goal_complete` | The step's criteria are met; stop | — |
| `step_failed` | Stuck, or the situation is wrong | `message` |

Each turn the model must also return a one-line `explanation` and may only pick one action, which keeps the loop inspectable.

## Requirements

- Windows 10 or 11
- Python 3.10+ (`int | None` and built-in generics are used)
- [Ollama](https://ollama.com/download) running locally with at least one model pulled
- Tesseract OCR — only if you enable the OCR path (the default screen reader does not need it)

## Install

```bat
git clone https://github.com/omkhanjodkar-dev/aipc.git
cd aipc
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
ollama pull gemma4:12b
```

Then set the model IDs in `main.py` (the `Planner(...)` and `AIPC(...)` constructors) to a model you actually have. Any Ollama model that follows a JSON schema reliably will do.

## Usage

```bat
python main.py
```

You are prompted for a goal, for example:

```
Enter a prompt: open Notepad and save a file called notes.txt on the Desktop
```

The planner prints its explanation and steps, then the executor prints one JSON action per turn while it drives the machine. The loop ends at `goal_complete`.

Keep the console visible — it is the only record of what the agent is doing. To abort immediately, throw the mouse into a screen corner; pyautogui's failsafe stops the next mouse action.

`run_in_cmd.bat` just launches `tp.py`, a one-line Ollama smoke test, from a fixed path. It is not the agent entry point.

## Configuration

Everything is in code for now:

| What | Where |
| --- | --- |
| Model names, `think` mode | `main.py` — the constructor calls near the bottom |
| Executor behaviour | `system_prompt.txt` |
| Planning rules | `system_prompt_planner1.txt` |
| Context window | `options={"num_ctx": 81920}` in `AIPC.output()` and `Planner.output()` |

The prompts are plain text and are the easiest thing to tune. Change them and rerun; nothing else needs rebuilding.

## Project structure

```
main.py                    Planner + executor, tool schemas, screen reading
system_prompt.txt          Executor system prompt and rules
system_prompt_planner1.txt Planner system prompt and rules
run_in_cmd.bat             Launcher for tp.py
tp.py                      Minimal Ollama connectivity test
requirements.txt           Python dependencies
```

## Limitations

This is a prototype, and the rough edges are real:

- `step_failed` is declared in the action schema but not handled in `tool_calling()`, so a step that fails does not currently stop the loop.
- Screen reading relies on UI Automation alone. Games and some Electron apps expose nothing, so they appear blank to the agent. `get_screen_text()` can OCR the screen but is not wired into the loop yet.
- There is no verification agent yet; the executor decides on its own that a step is done.
- History is unbounded and is resent in full every turn, so long runs get slow and expensive against the model's context window.
- `AIPC` and `Planner` duplicate the window and screen-reading code.
- It types real keystrokes and clicks real buttons. Run it in a VM or watch it closely; do not point it at accounts or data you care about.
