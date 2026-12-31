from PIL import Image, ImageOps, ImageStat
from pprint import pp
import uiautomation as auto
from sys import platform
import keyboard
import pygetwindow as gw
import time
import threading
import httpx
from ollama import chat, ResponseError
from pydantic import BaseModel, ValidationError
from typing import Literal
import pyautogui
import pytesseract
import win32con
import win32gui

STOP_HOTKEY = "ctrl+alt+q" # if you change this then also change the keys in listen_for_stop
MAX_TURNS = 10 # max actions per step
ACTION_PAUSE = 0.8 # seconds the screen gets to update after an action
DEFAULT_WAIT = 3 # used when the model gives no time_seconds
MAX_WAIT = 60
MODEL_TRIES = 3

# actions which can't run without these fields
REQUIRED_FIELDS = {
	"move_cursor": ("x", "y"),
	"left_click": ("x", "y"),
	"right_click": ("x", "y"),
	"type": ("text",),
	"keyboard_shortcut": ("shortcut",),
	"single_keyboard_key": ("key",),
}

# TODO
# 1. ocr is preferred. let the agent search a keyword in the screen context and give info about it instead of giving it the whole screen context in one prompt.
# 2. let an agent first check if precondition is met, then another agent does the what_to_do part and then another agent checks the verification_criteria


# input: text recognised on screen and its position
# tools: 	move the cursor
# 		left/right click
# 		type through keyboard

# checker: after goal_complete it checks if the goal is actually completed
# planner: plans the steps required to be taken to complete the goal

# technically speaking we should have get_screen_text and get_windows in a separate class which is used by all the classes like aipc, planner etc.

# uiautomation might not work sometimes if the app doesn't expose its tree so keep ocr as fallback, i haven't done that currently

# for each step made by the planner it should also give a verification criteria as in what to check to confirm if the step is completed
# moreover for each step it should also have a precondition string which tells us in what precondition are you currently, and if you aren't in that precondition then it goes to planner again

class tool_output(BaseModel):
	explanation: str
	action: Literal["move_cursor", "left_click", "right_click", "type", "keyboard_shortcut", "single_keyboard_key", "message", "wait_for_seconds", "goal_complete", "step_failed"]
	x: int | None = None
	y: int | None = None
	text: str | None = None
	message: str | None = None
	shortcut: str | None = None
	key: str | None = None
	time_seconds: int | None = None

class step(BaseModel):
	precondition: str
	what_to_do: str
	verification_criteria: str

class plan_output(BaseModel):
	explanation: str
	steps: list[step]


class EmergencyStop(Exception):
	pass

class ModelError(Exception):
	pass

stop_event = threading.Event()

def request_stop():
	if not stop_event.is_set():
		stop_event.set()
		print("\nStop requested, no more actions will be sent.")

def listen_for_stop():
	# registered with windows because keyboard.add_hotkey misses presses while the agent itself is typing
	try:
		win32gui.RegisterHotKey(None, 1, win32con.MOD_CONTROL | win32con.MOD_ALT, ord("Q"))
	except Exception as e:
		print(f"{STOP_HOTKEY} is not available ({e}), use the mouse corner to stop the agent.")
		return
	while True:
		if win32gui.GetMessage(None, 0, 0)[1][1] == win32con.WM_HOTKEY:
			request_stop()

def check_stop():
	if stop_event.is_set():
		raise EmergencyStop(f"{STOP_HOTKEY} was pressed")
	try:
		pyautogui.failSafeCheck()
	except pyautogui.FailSafeException:
		raise EmergencyStop("the mouse is in a corner of the screen")

def wait(seconds):
	end = time.time() + seconds
	while time.time() < end:
		check_stop()
		time.sleep(0.05)
	check_stop()

def ask_model(model, messages, schema, think):
	error = None
	for i in range(MODEL_TRIES):
		check_stop()
		try:
			# ollama doesn't enforce the json format while thinking, so the retries are done without it
			response = chat(think=think and i == 0, model = model, messages = messages, format=schema.model_json_schema(), options={"num_ctx": 8192})
			return schema.model_validate_json(response.message.content)
		except ValidationError as e:
			error = f"invalid reply: {e.errors()[0]['msg']}"
		except (ResponseError, ConnectionError, httpx.HTTPError) as e:
			error = f"{e}"
			wait(1)
		print(f"\tModel call {i + 1}/{MODEL_TRIES} failed: {error}")
	raise ModelError(error)


class AIPC:
	def __init__(self, system_prompt, model, think: bool = False):
		self.system_prompt = system_prompt
		self.model = model
		self.think = think
		self.goal = "No goal"
		self.plan = []
		self.active = False
		self.history = []

	def set_goal(self, goal):
		self.goal = goal

	def clear_goal(self):
		self.goal = "No goal"

	def get_windows(self):
		for i in range(3):
			windows = [w.title for w in gw.getAllWindows() if w.title.strip()]
			try:
				active = gw.getActiveWindow()
			except Exception as e:
				print(e)
				continue

			return {
				"open_windows": windows,
				"active_window": active.title if active else None
			}
		return None


	def get_screen_text(self, scale=2, min_conf=50):
		screenshot = pyautogui.screenshot()

		# Preprocess: grayscale, dark text on light background, stretch contrast, enlarge
		img = screenshot.convert("L")
		if ImageStat.Stat(img).mean[0] < 128:
			img = ImageOps.invert(img)
		img = ImageOps.autocontrast(img, cutoff=1)
		img = img.resize((img.width * scale, img.height * scale), Image.Resampling.LANCZOS)

		data = pytesseract.image_to_data(
			img,
			config="--oem 3 --psm 11",
			output_type=pytesseract.Output.DICT
		)

		groups = []
		last_line = None

		for i, text in enumerate(data["text"]):
			text = text.strip()
			if not text or float(data["conf"][i]) < min_conf:
				continue

			left, top = data["left"][i], data["top"][i]
			right = left + data["width"][i]
			bottom = top + data["height"][i]
			line = (data["block_num"][i], data["par_num"][i], data["line_num"][i])

			# Join words on the same line unless there's a big gap between them
			if groups and line == last_line and left - groups[-1]["box"][2] < (bottom - top):
				box = groups[-1]["box"]
				groups[-1]["words"].append(text)
				groups[-1]["box"] = [box[0], min(box[1], top), max(box[2], right), max(box[3], bottom)]
			else:
				groups.append({"words": [text], "box": [left, top, right, bottom]})

			last_line = line

		# Convert back to real screen coordinates
		result = []
		for g in groups:
			l, t, r, b = [round(v / scale) for v in g["box"]]
			result.append({
				"text": " ".join(g["words"]),
				"position": [l, t, [r - l, b - t]]
			})

		return result

	def get_active_window_text(self, max_depth=5):
		result = []

		with auto.UIAutomationInitializerInThread():
			window = auto.GetForegroundControl()

			if not window:
				return result

			for control, depth in auto.WalkControl(window, maxDepth=max_depth):
				try:
					rect = control.BoundingRectangle

					if rect.width() <= 0 or rect.height() <= 0:
						continue

					if control.IsOffscreen or control.IsPassword:
						continue

				except Exception:
					continue

				texts = []

				# Control name
				try:
					name = control.Name.strip()
					if name:
						texts.append(name)
				except Exception:
					pass

				# Editable text / input values
				try:
					pattern = control.GetValuePattern()
					if pattern and pattern.Value:
						texts.append(pattern.Value.strip())
				except Exception:
					pass

				# Document and rich text content
				try:
					pattern = control.GetTextPattern()
					if pattern:
						text = pattern.DocumentRange.GetText(-1).strip()
						if text:
							texts.append(text)
				except Exception:
					pass

				# Remove duplicate text within the same element
				texts = list(dict.fromkeys(t for t in texts if t))

				if texts:
					result.append({
						"text": "\n".join(texts),
						"position": [
							rect.left,
							rect.top,
							[rect.width(), rect.height()]
						],
						"depth": depth
					})

		return result

	def output(self):
		screen_text = self.get_active_window_text()
		windows_op = self.get_windows()
		messages = [{"role": "system", "content": f"{self.system_prompt}\n\nScreen Context: {screen_text}\n\nOpen Windows: {windows_op['open_windows']}\n\nWindow in focus: {windows_op['active_window']}"}, {"role": "user", "content": f"You already did these things:\n{"\n".join([": ".join([entry[i] for i in entry]) for entry in self.history])}\n\nCriteria: {self.goal.what_to_do}{f"\n\nSituation: {self.goal.precondition}" if self.goal.precondition != None else ""}{f"\n\nVerification Criteria: {self.goal.verification_criteria}" if self.goal.verification_criteria != None else ""}\n\nIf the Verification Criteria has already been met or completed, then please set the 'action' to 'goal_complete'"}]
		# pp(screen_text, indent=4)
		result = ask_model(self.model, messages, tool_output, self.think)
		self.history.append({"role": "assistant", "content": result.model_dump_json()})

		return result

	def get_history(self):
		return self.history

	def tool_calling(self, result):
		act = result.action

		check_stop()

		missing = [f for f in REQUIRED_FIELDS.get(act, ()) if getattr(result, f) is None]
		if missing:
			raise ValueError(f"{act} was not done because these fields were missing: {', '.join(missing)}")

		if act == "move_cursor":
			pyautogui.moveTo(result.x, result.y)

		elif act == "left_click":
			pyautogui.click(result.x, result.y, button="left")

		elif act == "right_click":
			pyautogui.click(result.x, result.y, button="right")

		elif act == "type":
			for char in result.text:
				check_stop()
				pyautogui.write(char, _pause=False)

		elif act == "message":
			print(f"AIPC: {result.message}")

		elif act == "keyboard_shortcut":
			keyboard.press_and_release(result.shortcut)

		elif act == "single_keyboard_key":
			keyboard.press_and_release(result.key)

		elif act == "wait_for_seconds":
			seconds = DEFAULT_WAIT if result.time_seconds is None else result.time_seconds
			wait(min(max(seconds, 0), MAX_WAIT))

		elif act == "goal_complete":
			print("Goal completed!")
			self.stop()

		elif act == "step_failed":
			print("Step Failed!")
			self.stop()

		return act == 'goal_complete'


	def stop(self):
		self.active = False


	def start(self):
		self.active = True
		ctr = 1
		res = False
		while self.active:
			if ctr > MAX_TURNS:
				print(f"Step Failed! Not finished after {MAX_TURNS} turns.")
				self.history.append({"role": "error", "content": f"The step was stopped because it was not finished after {MAX_TURNS} turns"})
				self.stop()
				break

			check_stop()
			try:
				result = self.output()
			except ModelError as e:
				print(f"Step Failed! The model gave no usable reply: {e}")
				self.history.append({"role": "error", "content": f"The model gave no usable reply: {e}"})
				self.stop()
				break

			result_dict = result.model_dump()
			print(f"\tSubstep {ctr}: \n\t\tExplanation: {result_dict["explanation"]}\n\t\tAction: {result_dict["action"]}{"".join(f"\n\t\t{k}: {result_dict[k]}" for k in ("x", "y", "text", "message", "shortcut", "key", "time_seconds") if result_dict.get(k) is not None)}")
			try:
				res = self.tool_calling(result)
				if self.active and result.action not in ("message", "wait_for_seconds"):
					wait(ACTION_PAUSE)
			except (EmergencyStop, pyautogui.FailSafeException):
				raise
			except Exception as e:
				print(f"\t\tError: {e}")
				self.history.append({"role": "error", "content": f"{e}"})

			ctr+=1

		return res

			


class Planner:
	def __init__(self, system_prompt, replan_prompt, model, think: bool = False):
		self.system_prompt = system_prompt
		self.replan_prompt = replan_prompt
		self.model = model
		self.think = think
		self.history = []

	def get_windows(self):
		windows = [w.title for w in gw.getAllWindows() if w.title.strip()]
		active = gw.getActiveWindow()

		return {
			"open_windows": windows,
			"active_window": active.title if active else None
		}


	def get_active_window_text(self, max_depth=5):
		result = []

		with auto.UIAutomationInitializerInThread():
			window = auto.GetForegroundControl()

			if not window:
				return result

			for control, depth in auto.WalkControl(window, maxDepth=max_depth):
				try:
					rect = control.BoundingRectangle

					if rect.width() <= 0 or rect.height() <= 0:
						continue

					if control.IsOffscreen or control.IsPassword:
						continue

				except Exception:
					continue

				texts = []

				try:
					name = control.Name.strip()
					if name:
						texts.append(name)
				except Exception:
					pass

				try:
					pattern = control.GetValuePattern()
					if pattern and pattern.Value:
						texts.append(pattern.Value.strip())
				except Exception:
					pass

				try:
					pattern = control.GetTextPattern()
					if pattern:
						text = pattern.DocumentRange.GetText(-1).strip()
						if text:
							texts.append(text)
				except Exception:
					pass

				texts = list(dict.fromkeys(t for t in texts if t))

				if texts:
					result.append({
						"text": "\n".join(texts),
						"position": [
							rect.left,
							rect.top,
							[rect.width(), rect.height()]
						],
						"depth": depth
					})

		return result

	def output(self, user_prompt):
		screen_text = self.get_active_window_text()
		windows_op = self.get_windows()
		messages = [{"role": "system", "content": f"{self.system_prompt}\n\n\nSystem Platform: {platform}\n\n\nOpen Windows: {windows_op}"}, {"role": "user", "content": f"{user_prompt}"}] # removed \n\n\nScreen Context: {screen_text} for the time being
		result = ask_model(self.model, messages, plan_output, self.think)
		self.history.append({"role": "planner", "content": result})

		return result


	def replan(self, context):
		screen_text = self.get_active_window_text()
		windows_op = self.get_windows()
		# the replan prompt only says that the last plan failed, the rules and the json format are in the planner prompt
		messages = [{"role": "system", "content": f"{self.system_prompt}\n\n\n{self.replan_prompt}\n\n\nSystem Platform: {platform}\n\n\nOpen Windows: {windows_op}"}, {"role": "user", "content": f"{context}"}]
		result = ask_model(self.model, messages, plan_output, self.think)
		self.history.append({"role": "replanner", "content": result})

		return result


class Executor:
	def __init__(self):
		self.history = []
		self.user_prompt = input("Enter a prompt: ")
		self.plan = []
		self.unity = time.time()

		with open("planner_prompt.txt", "r") as f:
			self.planner_prompt = f.read()
		with open("replan_prompt.txt", "r") as f:
			self.replan_prompt = f.read()
		with open("subagent_prompt.txt", "r") as f:
			self.subagent_prompt = f.read()

		self.planner = Planner(system_prompt = self.planner_prompt, replan_prompt = self.replan_prompt, model = "gemma4", think = True)

	def log_entry(self, role, content):
		entry = {"role": role, "content": content, "relative-time": int(time.time() - self.unity)}
		self.history.append(entry)

	def make_plan(self):
		response = self.planner.output(user_prompt = self.user_prompt)
		self.plan = response.steps
		self.log_entry("planner", response)

	def replan(self):
		response = self.planner.replan(f"Goal: {self.user_prompt}\n\nThese are the things done by the execution agents, look at the last entry for replanning.\n{"\n".join([": ".join([str(entry[i]) for i in entry]) for entry in self.history])}") # the self.history parsing should change since for subagent history we need to go one layer deeper
		self.plan = response.steps
		self.log_entry("replanner", response)

	def exec_step(self, step, count):
		subagent = AIPC(system_prompt = self.subagent_prompt, model = "gemma4", think = True)
		subagent.set_goal(step)
		out = subagent.start()
		self.log_entry(f"subagent {count}", subagent.get_history())
		return out

	def flow(self):
		self.make_plan()

		print(f"\nPlan:\n{"\n".join([str(i) for i in self.plan])}")

		for i in range(5): # max 5 replans
			out = False
			for ctr, step in enumerate(self.plan):
				print(f"\nStep {ctr}: ")
				out = self.exec_step(step, ctr)
				if not out:
					self.replan()
					break
			if out:
				break



executor = Executor()
threading.Thread(target=listen_for_stop, daemon=True).start()
print(f"To stop the agent press {STOP_HOTKEY} or move the mouse into a corner of the screen.")
try:
	executor.flow()
except (EmergencyStop, pyautogui.FailSafeException) as e:
	print(f"\nStopped: {e}")
except ModelError as e:
	print(f"\nStopped, the planner gave no usable reply: {e}")



# aipc = AIPC(system_prompt, "gemma4:12b")
# aipc.set_goal("open notepad")
# aipc.start()

# fetching sys prompts for the planner and aipc
# with open("system_prompt_planner1.txt", "r") as f:
# 	system_prompt_planner1 = f.read()
# with open("replan_prompt.txt", "r") as f:
# 	replan_prompt = f.read()
# with open("system_prompt.txt", "r") as f:
# 	system_prompt = f.read()

# planner = Planner(system_prompt = system_prompt_planner1, replan_prompt = replan_prompt, model = "gemma4", think = True)
# response = planner.output(user_prompt = input("Enter a prompt: "))
# plan = response.steps
# print("\nPlan:")
# print(f"{"\n".join([f"\t{step}" for step in response.steps])}")
# ctr = 1
# for step in plan:
# 	aipc = AIPC(system_prompt = system_prompt, model = "gemma4", think = True)
# 	aipc.set_goal(step)

# 	print(f"\nStep {ctr}: ", end="")
# 	print(aipc.goal)
	
# 	aipc.start()

# 	ctr+=1